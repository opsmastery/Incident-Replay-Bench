"""Telemetry layout for incident packs (pack spec v0, IRB-101).

A pack's ``telemetry/`` folder holds four files:

- ``metrics.parquet``: one row per sample, Prometheus-shaped (histograms as ``_bucket``
  series with an ``le`` label, plus ``_sum`` and ``_count``)
- ``logs.parquet``: one row per log record
- ``traces.parquet``: one row per span
- ``events.json``: discrete events (Kubernetes events, alarms, traps)

Column definitions here are plain Python so the core install can read them. Reading and
writing Parquet needs the ``telemetry`` extra (pyarrow). Every row carries a UTC timestamp
column (``CLOCK_COLUMN``) that the simulated clock filters on.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .schema import schema_problems

METRIC_TYPES = ("gauge", "counter")
SPAN_KINDS = ("internal", "server", "client", "producer", "consumer")
SPAN_STATUSES = ("unset", "ok", "error")
EVENT_SOURCES = ("kubernetes", "alarm", "trap", "other")


@dataclass(frozen=True)
class Column:
    name: str
    type: str  # timestamp | string | double | map
    nullable: bool
    doc: str


TABLES: dict[str, tuple[Column, ...]] = {
    "metrics": (
        Column("timestamp", "timestamp", False, "Sample time, UTC"),
        Column("metric", "string", False, "Metric name, e.g. http_server_duration_seconds_bucket"),
        Column("type", "string", False, f"One of {METRIC_TYPES}"),
        Column("value", "double", False, "Sample value"),
        Column("service", "string", True, "Emitting service (OTel service.name)"),
        Column("labels", "map", False, "All labels, including service and le"),
    ),
    "logs": (
        Column("timestamp", "timestamp", False, "Log record time, UTC"),
        Column("service", "string", True, "Emitting service"),
        Column("severity", "string", True, "Severity text, e.g. ERROR"),
        Column("body", "string", False, "Log line"),
        Column("labels", "map", False, "Stream labels and attributes"),
        Column("trace_id", "string", True, "Trace id, if the record is correlated"),
        Column("span_id", "string", True, "Span id, if the record is correlated"),
    ),
    "traces": (
        Column("trace_id", "string", False, "Trace id (hex)"),
        Column("span_id", "string", False, "Span id (hex)"),
        Column("parent_span_id", "string", True, "Parent span id; null for a root span"),
        Column("service", "string", False, "Service that emitted the span"),
        Column("name", "string", False, "Operation name"),
        Column("kind", "string", False, f"One of {SPAN_KINDS}"),
        Column("start_time", "timestamp", False, "Span start, UTC"),
        Column("end_time", "timestamp", False, "Span end, UTC; the clock gates on this"),
        Column("duration_ms", "double", False, "end_time - start_time in milliseconds"),
        Column("status_code", "string", False, f"One of {SPAN_STATUSES}"),
        Column("status_message", "string", True, "Error message, if any"),
        Column("attributes", "map", False, "Span attributes"),
    ),
}

# The column the simulated clock filters on, per table. A span is visible once it has
# ended, as in a real tracing backend that only shows completed spans.
CLOCK_COLUMN = {"metrics": "timestamp", "logs": "timestamp", "traces": "end_time"}

ENUM_COLUMNS = {
    ("metrics", "type"): METRIC_TYPES,
    ("traces", "kind"): SPAN_KINDS,
    ("traces", "status_code"): SPAN_STATUSES,
}


def _require_pyarrow():
    try:
        import pyarrow as pa
        import pyarrow.parquet as pq
    except ImportError as e:  # pragma: no cover - exercised only without the extra
        raise ImportError(
            "reading or writing pack telemetry needs the telemetry extra: "
            'pip install "incident-replay-bench[telemetry]"'
        ) from e
    return pa, pq


def parquet_checks_available() -> bool:
    """True when pyarrow is installed, so Parquet telemetry can be validated."""
    try:
        import pyarrow  # noqa: F401
    except ImportError:
        return False
    return True


def arrow_schema(table: str):
    """Return the pyarrow schema for a telemetry table."""
    pa, _ = _require_pyarrow()
    types = {
        "timestamp": pa.timestamp("us", tz="UTC"),
        "string": pa.string(),
        "double": pa.float64(),
        "map": pa.map_(pa.string(), pa.string()),
    }
    return pa.schema([pa.field(c.name, types[c.type], nullable=c.nullable) for c in TABLES[table]])


def write_table(table: str, rows: list[dict[str, Any]], path: str | Path) -> Path:
    """Write rows to Parquet with the canonical schema, sorted by the clock column.

    Sorting makes output byte-stable for the same input (invariant 4). Maps may be given as
    dicts; keys are sorted.
    """
    pa, pq = _require_pyarrow()
    clock = CLOCK_COLUMN[table]
    map_cols = [c.name for c in TABLES[table] if c.type == "map"]
    tie_break = [c.name for c in TABLES[table] if c.type in ("string", "double")]

    def norm(row: dict[str, Any]) -> dict[str, Any]:
        out = dict(row)
        for col in map_cols:
            out[col] = sorted((out.get(col) or {}).items())
        return out

    def key(row: dict[str, Any]) -> tuple:
        return (row[clock], *[str(row.get(c) or "") for c in tie_break], str(row.get(map_cols[0])))

    ordered = sorted((norm(r) for r in rows), key=key)
    data = pa.Table.from_pylist(ordered, schema=arrow_schema(table))
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(data, out, compression="zstd")
    return out


def telemetry_window(manifest: dict[str, Any]) -> tuple[datetime, datetime] | None:
    from .pack import parse_aware_ts

    try:
        t0 = parse_aware_ts(manifest["t0"])
        before = int(manifest.get("telemetry_window_before_minutes", 360))
        after = int(manifest["duration_minutes"])
    except (KeyError, TypeError, ValueError):
        return None
    return t0 - timedelta(minutes=before), t0 + timedelta(minutes=after)


def repeated_metric_samples(pack: str | Path) -> int | None:
    """How many metric rows repeat a series (metric, service, labels) at a timestamp already
    seen. None when there is no metrics table or DuckDB is not installed."""
    path = Path(pack) / "telemetry" / "metrics.parquet"
    if not path.is_file():
        return None
    try:
        import duckdb
    except ImportError:
        return None
    con = duckdb.connect()
    try:
        total, distinct = con.execute(
            "SELECT (SELECT count(*) FROM read_parquet(?)), (SELECT count(*) FROM (SELECT 1 "
            "FROM read_parquet(?) GROUP BY metric, service, labels, timestamp))",
            [str(path), str(path)],
        ).fetchone()
    finally:
        con.close()
    return int(total) - int(distinct)


def validate_telemetry(pack: str | Path, manifest: dict[str, Any]) -> list[str]:
    """Check a pack's telemetry folder against the layout. Missing files are allowed in v0."""
    folder = Path(pack) / "telemetry"
    problems: list[str] = []
    if not folder.is_dir():
        return problems
    window = telemetry_window(manifest)

    events_path = folder / "events.json"
    if events_path.is_file():
        import json

        from .pack import parse_aware_ts

        try:
            events = json.loads(events_path.read_text())
        except json.JSONDecodeError as e:
            problems.append(f"telemetry/events.json: not valid JSON ({e.msg}, line {e.lineno})")
            events = None
        event_problems = (
            schema_problems("telemetry/events.json", "events", events) if events is not None else []
        )
        problems += event_problems
        if events is not None and not event_problems:
            for i, ev in enumerate(events):
                try:
                    ts = parse_aware_ts(ev["timestamp"])
                except (TypeError, ValueError):
                    problems.append(
                        f"telemetry/events.json[{i}].timestamp must be ISO 8601 with a timezone"
                    )
                    continue
                if window and not window[0] <= ts <= window[1]:
                    problems.append(
                        f"telemetry/events.json[{i}] falls outside the telemetry window"
                    )

    parquet_files = [folder / f"{t}.parquet" for t in TABLES if (folder / f"{t}.parquet").is_file()]
    if not parquet_files:
        return problems
    if not parquet_checks_available():
        return problems  # core install: the CLI prints a notice that Parquet was not checked
    _, pq = _require_pyarrow()

    for path in parquet_files:
        table = path.stem
        where = f"telemetry/{path.name}"
        expected = arrow_schema(table)
        actual = pq.read_schema(path)
        for field in expected:
            if field.name not in actual.names:
                problems.append(f"{where}: missing column '{field.name}'")
            elif not actual.field(field.name).type.equals(field.type):
                problems.append(
                    f"{where}: column '{field.name}' is {actual.field(field.name).type}, "
                    f"expected {field.type}"
                )
        extra = sorted(set(actual.names) - set(expected.names))
        if extra:
            problems.append(f"{where}: unknown columns {extra}")
        if any(p.startswith(where) for p in problems):
            continue

        data = pq.read_table(path)
        for (tbl, col), allowed in ENUM_COLUMNS.items():
            if tbl == table:
                bad = sorted(set(data.column(col).to_pylist()) - set(allowed))
                if bad:
                    problems.append(f"{where}: {col} has values {bad}; allowed {allowed}")
        for field in expected:
            if not field.nullable and data.column(field.name).null_count:
                problems.append(f"{where}: column '{field.name}' has nulls")
        clock_values = [v for v in data.column(CLOCK_COLUMN[table]).to_pylist() if v is not None]
        if clock_values and window:
            lo, hi = window
            outside = sum(1 for v in clock_values if not lo <= v <= hi)
            if outside:
                problems.append(
                    f"{where}: {outside} rows fall outside the telemetry window "
                    f"{lo.isoformat()} – {hi.isoformat()}"
                )
    return problems


def utc(value: str) -> datetime:
    """Parse an ISO 8601 string to an aware UTC datetime (helper for writers and tests)."""
    from .pack import parse_ts

    return parse_ts(value).astimezone(timezone.utc)

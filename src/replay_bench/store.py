"""Clock-gated telemetry store over a pack's Parquet files (IRB-103).

Every read goes through :meth:`TelemetryStore._where` (used by ``_select`` and
``_distinct``), which always adds two bounds on the
table's clock column (``telemetry_layout.CLOCK_COLUMN``):

- upper: ``min(clock.now, t0 + duration_minutes)``, so nothing after the simulated present
  is ever returned (invariant 2);
- lower: ``t0 - telemetry_window_before_minutes``, the start of the revealed window.

Callers can narrow the range but never widen it. Filters are always bound as parameters,
never formatted into SQL, so agent-supplied strings cannot change the query. Results are
ordered deterministically and timestamps come back as UTC datetimes (invariant 4).

Needs the ``telemetry`` extra (duckdb, pyarrow).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .clock import SimulatedClock
from .pack import Pack, parse_ts
from .telemetry_layout import CLOCK_COLUMN, TABLES

MAX_ROWS = 10_000  # cap on rows returned to a caller
MAX_SAMPLES = 1_000_000  # cap on raw samples a PromQL evaluation may read (IRB-104)
_ORDERS = {
    "timestamp DESC",
    "duration_ms DESC",
    "end_time DESC",
    "metric",
}  # the only custom orders allowed


@dataclass(frozen=True)
class Filter:
    """One parameterized condition: ``sql`` uses ``?`` placeholders bound to ``params``."""

    sql: str
    params: tuple = ()


def label_equals(column: str, key: str, value: str) -> Filter:
    """``<column>[key] = value`` for a map column (labels or attributes)."""
    _check_column(column)
    return Filter(f"{column}[?] = ?", (key, value))


def label_regex(column: str, key: str, pattern: str, negate: bool = False) -> Filter:
    """Full-match regex on a map value, as PromQL and LogQL ``=~`` / ``!~`` do."""
    _check_column(column)
    op = "NOT " if negate else ""
    return Filter(f"{op}regexp_full_match(coalesce({column}[?], ''), ?)", (key, pattern))


def label_compare(column: str, key: str, value: str, negate: bool = False) -> Filter:
    """Equality on a map value where a missing label counts as ``""``, as in PromQL."""
    _check_column(column)
    op = "<>" if negate else "="
    return Filter(f"coalesce({column}[?], '') {op} ?", (key, value))


def regex_match(column: str, pattern: str, negate: bool = False) -> Filter:
    """Unanchored RE2 match, as LogQL ``|~`` / ``!~`` line filters do."""
    _check_column(column)
    op = "NOT " if negate else ""
    return Filter(f"{op}regexp_matches({column}, ?)", (pattern,))


def column_in(column: str, values: list[Any] | tuple[Any, ...]) -> Filter:
    """``column IN (...)``, one bound parameter per value; empty matches nothing."""
    _check_column(column)
    if not values:
        return Filter("FALSE")
    return Filter(f"{column} IN ({', '.join('?' for _ in values)})", tuple(values))


def column_at_least(column: str, value: float) -> Filter:
    _check_column(column)
    return Filter(f"{column} >= ?", (value,))


def column_equals(column: str, value: Any, negate: bool = False) -> Filter:
    _check_column(column)
    return Filter(f"{column} {'<>' if negate else '='} ?", (value,))


def column_full_match(column: str, pattern: str, negate: bool = False) -> Filter:
    """Full-match regex on a column, as PromQL ``__name__=~`` / ``!~`` do."""
    _check_column(column)
    op = "NOT " if negate else ""
    return Filter(f"{op}regexp_full_match({column}, ?)", (pattern,))


def contains(column: str, text: str, negate: bool = False) -> Filter:
    """Substring match, as LogQL ``|=`` / ``!=`` line filters do."""
    _check_column(column)
    op = "NOT " if negate else ""
    return Filter(f"{op}contains({column}, ?)", (text,))


_ALL_COLUMNS = {c.name for cols in TABLES.values() for c in cols}


def _check_column(column: str) -> None:
    if column not in _ALL_COLUMNS:
        raise ValueError(f"unknown telemetry column {column!r}")


def _naive_utc(dt: datetime) -> datetime:
    """Bind times as naive UTC, so comparisons and results stay naive UTC. Older DuckDB
    (1.1.3) needs pytz to return tz-aware values, on any Python. DuckDB 2.0.1 does not."""
    return dt.astimezone(UTC).replace(tzinfo=None) if dt.tzinfo else dt


class TelemetryStore:
    """Read a pack's telemetry as the agent may see it at ``clock.now``."""

    def __init__(self, pack: Pack, clock: SimulatedClock) -> None:
        import duckdb

        self.pack = pack
        self.clock = clock
        self._con = duckdb.connect(":memory:")
        self._con.execute("SET TimeZone = 'UTC'")
        self._con.execute("SET threads = 1")  # deterministic execution order
        folder = Path(pack.path) / "telemetry"
        self._files = {t: folder / f"{t}.parquet" for t in TABLES}
        self._events_file = folder / "events.json"
        m = pack.manifest
        self.window_start: datetime = pack.t0 - timedelta(
            minutes=int(m.get("telemetry_window_before_minutes", 360))
        )
        self.window_end: datetime = pack.t0 + timedelta(minutes=int(m["duration_minutes"]))

    # -- bounds -----------------------------------------------------------------------

    def upper_bound(self) -> datetime:
        return min(self.clock.now, self.window_end)

    def _bounds(self, start: datetime | None, end: datetime | None) -> tuple[datetime, datetime]:
        lo = max(self.window_start, start) if start else self.window_start
        hi = min(self.upper_bound(), end) if end else self.upper_bound()
        return lo, hi

    # -- core select ------------------------------------------------------------------

    def _select(
        self,
        table: str,
        filters: list[Filter] | tuple[Filter, ...] = (),
        start: datetime | None = None,
        end: datetime | None = None,
        order: str | None = None,
        limit: int = MAX_ROWS,
        cap: int = MAX_ROWS,
    ) -> list[dict[str, Any]]:
        if table not in TABLES:
            raise ValueError(f"unknown telemetry table {table!r}")
        if order is not None and order not in _ORDERS:
            raise ValueError(f"unsupported order {order!r}")
        bounded = self._where(table, filters, start, end)
        if bounded is None:
            return []
        path, where, params = bounded
        clock_col = CLOCK_COLUMN[table]
        cols = [c.name for c in TABLES[table]]
        tie_break = ", ".join(c.name for c in TABLES[table] if c.type != "map")
        order_sql = f"{order}, {tie_break}" if order else f"{clock_col}, {tie_break}"
        select = ", ".join(
            f"timezone('UTC', {c.name}) AS {c.name}" if c.type == "timestamp" else c.name
            for c in TABLES[table]
        )
        sql = f"SELECT {select} FROM read_parquet(?) WHERE {where} ORDER BY {order_sql} LIMIT ?"
        rows = self._con.execute(sql, [str(path), *params, min(limit, cap)]).fetchall()
        return [self._row(table, cols, r) for r in rows]

    def _where(
        self,
        table: str,
        filters: list[Filter] | tuple[Filter, ...],
        start: datetime | None,
        end: datetime | None,
    ) -> tuple[Path, str, list[Any]] | None:
        """Clock bounds plus caller filters; ``None`` when nothing can be visible."""
        path = self._files[table]
        if not path.is_file():
            return None
        lo, hi = self._bounds(start, end)
        if lo > hi:
            return None
        clock_col = CLOCK_COLUMN[table]
        where = [f"{clock_col} >= ?", f"{clock_col} <= ?"]
        params: list[Any] = [_naive_utc(lo), _naive_utc(hi)]
        for f in filters:
            where.append(f"({f.sql})")
            params.extend(f.params)
        return path, " AND ".join(where), params

    def _distinct(self, table: str, column: str) -> list[Any]:
        """Distinct values of one column among the rows visible now (same bounds as _select)."""
        _check_column(column)
        bounded = self._where(table, (), None, None)
        if bounded is None:
            return []
        path, where, params = bounded
        sql = f"SELECT DISTINCT {column} FROM read_parquet(?) WHERE {where} ORDER BY {column}"
        return [r[0] for r in self._con.execute(sql, [str(path), *params]).fetchall()]

    @staticmethod
    def _row(table: str, cols: list[str], values: tuple) -> dict[str, Any]:
        out = dict(zip(cols, values))
        for c in TABLES[table]:
            v = out.get(c.name)
            if c.type == "map" and v is not None:
                out[c.name] = dict(sorted(v.items()))
            elif c.type == "timestamp" and v is not None:
                out[c.name] = v.replace(tzinfo=UTC)
        return out

    # -- public reads -----------------------------------------------------------------

    def metrics(
        self,
        metric: str | None = None,
        filters: list[Filter] | tuple[Filter, ...] = (),
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int = MAX_ROWS,
    ) -> list[dict[str, Any]]:
        fs = [column_equals("metric", metric), *filters] if metric else list(filters)
        return self._select("metrics", fs, start, end, limit=limit)

    def samples(
        self,
        metric: str | None,
        filters: list[Filter] | tuple[Filter, ...] = (),
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Raw samples for the PromQL evaluator; may return up to ``MAX_SAMPLES`` rows.

        ``metric=None`` reads every metric the filters allow (a selector without a metric
        name); the cap still applies. Raises ``ValueError`` rather than silently truncating.
        """
        fs = [column_equals("metric", metric), *filters] if metric is not None else [*filters]
        rows = self._select("metrics", fs, start, end, limit=MAX_SAMPLES + 1, cap=MAX_SAMPLES + 1)
        if len(rows) > MAX_SAMPLES:
            raise ValueError(
                f"query reads more than {MAX_SAMPLES} samples; narrow the selector or time range"
            )
        return rows

    def log_records(
        self,
        filters: list[Filter] | tuple[Filter, ...] = (),
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """All matching log records for LogQL metric queries, up to ``MAX_SAMPLES``.

        Raises ``ValueError`` rather than silently truncating.
        """
        rows = self._select("logs", filters, start, end, limit=MAX_SAMPLES + 1, cap=MAX_SAMPLES + 1)
        if len(rows) > MAX_SAMPLES:
            raise ValueError(
                f"query reads more than {MAX_SAMPLES} log records; narrow the selector or range"
            )
        return rows

    def metric_names(self) -> list[str]:
        return self._distinct("metrics", "metric")

    def logs(
        self,
        filters: list[Filter] | tuple[Filter, ...] = (),
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int = 500,
        newest_first: bool = False,
    ) -> list[dict[str, Any]]:
        order = "timestamp DESC" if newest_first else None
        return self._select("logs", filters, start, end, order=order, limit=limit)

    def spans(
        self,
        filters: list[Filter] | tuple[Filter, ...] = (),
        start: datetime | None = None,
        end: datetime | None = None,
        limit: int = 500,
        slowest_first: bool = False,
        newest_first: bool = False,
    ) -> list[dict[str, Any]]:
        if slowest_first and newest_first:
            raise ValueError("choose slowest_first or newest_first, not both")
        order = "duration_ms DESC" if slowest_first else "end_time DESC" if newest_first else None
        return self._select("traces", filters, start, end, order=order, limit=limit)

    def events(self, start: datetime | None = None, end: datetime | None = None) -> list[dict]:
        if not self._events_file.is_file():
            return []
        lo, hi = self._bounds(start, end)
        events = json.loads(self._events_file.read_text())
        visible = [e for e in events if lo <= parse_ts(e["timestamp"]) <= hi]
        return sorted(
            visible, key=lambda e: (parse_ts(e["timestamp"]), json.dumps(e, sort_keys=True))
        )

    def close(self) -> None:
        self._con.close()

    def __enter__(self) -> TelemetryStore:  # noqa: PYI034
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

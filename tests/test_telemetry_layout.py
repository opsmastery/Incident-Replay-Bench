import json
import shutil
from pathlib import Path

import pytest

from replay_bench.pack import validate_pack
from replay_bench.telemetry_layout import CLOCK_COLUMN, TABLES, utc, write_table

pa = pytest.importorskip("pyarrow")
pq = pytest.importorskip("pyarrow.parquet")

EXAMPLE = Path(__file__).parent.parent / "packs" / "example-checkout-latency"


def _metric(ts, value, **labels):
    labels.setdefault("service", "checkout-api")
    return {
        "timestamp": utc(ts),
        "metric": "db_pool_wait_seconds",
        "type": "gauge",
        "value": value,
        "service": labels["service"],
        "labels": labels,
    }


def _span(start, end, status="ok"):
    return {
        "trace_id": "a" * 32,
        "span_id": "b" * 16,
        "parent_span_id": None,
        "service": "checkout-api",
        "name": "POST /checkout",
        "kind": "server",
        "start_time": utc(start),
        "end_time": utc(end),
        "duration_ms": (utc(end) - utc(start)).total_seconds() * 1000,
        "status_code": status,
        "status_message": None,
        "attributes": {"http.status_code": "200"},
    }


@pytest.fixture
def pack(tmp_path):
    dst = tmp_path / EXAMPLE.name
    shutil.copytree(EXAMPLE, dst)
    tel = dst / "telemetry"
    write_table(
        "metrics",
        [_metric("2025-07-14T15:40:00Z", 0.4), _metric("2025-07-14T15:30:00Z", 0.01)],
        tel / "metrics.parquet",
    )
    write_table(
        "logs",
        [
            {
                "timestamp": utc("2025-07-14T15:41:00Z"),
                "service": "checkout-api",
                "severity": "WARN",
                "body": "timed out waiting for connection from pool",
                "labels": {"service": "checkout-api"},
                "trace_id": None,
                "span_id": None,
            }
        ],
        tel / "logs.parquet",
    )
    write_table(
        "traces", [_span("2025-07-14T15:41:00Z", "2025-07-14T15:41:04Z")], tel / "traces.parquet"
    )
    (tel / "events.json").write_text(
        json.dumps(
            [
                {
                    "timestamp": "2025-07-14T15:21:00Z",
                    "source": "kubernetes",
                    "type": "Normal",
                    "object": "deployment/checkout-api",
                    "message": "Scaled up replica set",
                }
            ]
        )
    )
    return dst


def test_valid_telemetry_passes(pack):
    assert validate_pack(pack) == []


def test_write_table_sorts_by_clock_column(pack):
    table = pq.read_table(pack / "telemetry" / "metrics.parquet")
    stamps = table.column("timestamp").to_pylist()
    assert stamps == sorted(stamps)


def test_write_table_is_byte_stable(tmp_path):
    rows = [
        _metric("2025-07-14T15:40:00Z", 0.4, pool="b"),
        _metric("2025-07-14T15:40:00Z", 0.4, pool="a"),
    ]
    a = write_table("metrics", rows, tmp_path / "a.parquet").read_bytes()
    b = write_table("metrics", list(reversed(rows)), tmp_path / "b.parquet").read_bytes()
    assert a == b


def test_traces_are_gated_on_end_time():
    assert CLOCK_COLUMN["traces"] == "end_time"
    assert {c.name for c in TABLES["traces"]} >= {"start_time", "end_time", "duration_ms"}


def test_wrong_column_type_is_reported(pack):
    path = pack / "telemetry" / "metrics.parquet"
    table = pq.read_table(path)
    table = table.set_column(
        3, "value", pa.array([str(v) for v in table.column("value").to_pylist()])
    )
    pq.write_table(table, path)
    assert any("column 'value' is string" in p for p in validate_pack(pack))


def test_unknown_column_is_reported(pack):
    path = pack / "telemetry" / "logs.parquet"
    table = pq.read_table(path).append_column("host", pa.array(["web-1"]))
    pq.write_table(table, path)
    assert any("unknown columns ['host']" in p for p in validate_pack(pack))


def test_bad_enum_is_reported(pack):
    write_table(
        "traces",
        [_span("2025-07-14T15:41:00Z", "2025-07-14T15:41:04Z", status="broken")],
        pack / "telemetry" / "traces.parquet",
    )
    assert any("status_code has values ['broken']" in p for p in validate_pack(pack))


def test_rows_outside_window_are_reported(pack):
    write_table(
        "metrics",
        [_metric("2025-07-14T15:40:00Z", 0.4), _metric("2025-07-15T15:40:00Z", 9.9)],
        pack / "telemetry" / "metrics.parquet",
    )
    assert any("1 rows fall outside the telemetry window" in p for p in validate_pack(pack))


def test_bad_event_is_reported(pack):
    (pack / "telemetry" / "events.json").write_text(
        json.dumps([{"timestamp": "x", "source": "pager"}])
    )
    problems = validate_pack(pack)
    assert any(p.startswith("telemetry/events.json") for p in problems)


def test_event_outside_window_is_reported(pack):
    events = [{"timestamp": "2025-07-13T00:00:00Z", "source": "alarm", "message": "disk full"}]
    (pack / "telemetry" / "events.json").write_text(json.dumps(events))
    assert any("outside the telemetry window" in p for p in validate_pack(pack))


def test_duckdb_reads_map_labels(pack):
    duckdb = pytest.importorskip("duckdb")
    path = str(pack / "telemetry" / "metrics.parquet")
    rows = duckdb.sql(
        f"SELECT value FROM read_parquet('{path}') WHERE labels['service'] = 'checkout-api' "
        "ORDER BY timestamp"
    ).fetchall()
    assert [r[0] for r in rows] == [0.01, 0.4]


def test_event_without_timezone_is_reported_not_raised(pack):
    events = [{"timestamp": "2025-07-14T15:40:00", "source": "alarm", "message": "disk full"}]
    (pack / "telemetry" / "events.json").write_text(json.dumps(events))
    assert any("events.json[0].timestamp" in p and "timezone" in p for p in validate_pack(pack))


def test_events_file_that_is_not_json_is_reported(pack):
    (pack / "telemetry" / "events.json").write_text("[{not json")
    assert any("events.json: not valid JSON" in p for p in validate_pack(pack))


def test_repeated_metric_samples_counts_repeats(tmp_path):
    pytest.importorskip("duckdb")
    from datetime import datetime, timezone

    from replay_bench.telemetry_layout import repeated_metric_samples, write_table

    t = datetime(2025, 1, 1, tzinfo=timezone.utc)
    row = {
        "timestamp": t,
        "metric": "m",
        "type": "gauge",
        "value": 1.0,
        "service": "a",
        "labels": {"k": "v"},
    }
    assert repeated_metric_samples(tmp_path) is None  # no metrics table
    write_table(
        "metrics",
        [row, row, row, {**row, "service": "b"}],
        tmp_path / "telemetry" / "metrics.parquet",
    )
    assert repeated_metric_samples(tmp_path) == 2

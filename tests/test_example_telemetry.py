"""IRB-102: the example pack's generated telemetry is deterministic and tells its story."""

import importlib.util
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

duckdb = pytest.importorskip("duckdb")
pytest.importorskip("pyarrow")

ROOT = Path(__file__).parent.parent
PACK = ROOT / "packs" / "example-checkout-latency"
TEL = PACK / "telemetry"


def _generator():
    spec = importlib.util.spec_from_file_location(
        "gen", ROOT / "scripts" / "make_example_telemetry.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _q(sql: str):
    return duckdb.sql(sql).fetchall()


def _metric_at(name: str, ts: str) -> float:
    rows = _q(
        f"SELECT value FROM '{TEL}/metrics.parquet' "
        f"WHERE metric = '{name}' AND timestamp = TIMESTAMPTZ '{ts}'"
    )
    assert rows, f"no {name} sample at {ts}"
    return rows[0][0]


def test_generator_is_deterministic(tmp_path):
    gen = _generator()
    gen.generate(tmp_path / "a", seed=7)
    gen.generate(tmp_path / "b", seed=7)
    for name in ("metrics.parquet", "logs.parquet", "traces.parquet", "events.json"):
        a = (tmp_path / "a" / "telemetry" / name).read_bytes()
        b = (tmp_path / "b" / "telemetry" / name).read_bytes()
        assert a == b, f"{name} differs between runs with the same seed"


def test_different_seed_changes_noise(tmp_path):
    gen = _generator()
    gen.generate(tmp_path / "a", seed=7)
    gen.generate(tmp_path / "b", seed=8)
    a = (tmp_path / "a" / "telemetry" / "metrics.parquet").read_bytes()
    b = (tmp_path / "b" / "telemetry" / "metrics.parquet").read_bytes()
    assert a != b


def test_all_four_files_present():
    for name in ("metrics.parquet", "logs.parquet", "traces.parquet", "events.json"):
        assert (TEL / name).is_file()


def test_pool_wait_spikes_after_the_change_and_recovers():
    before = _metric_at("db_pool_wait_seconds", "2025-07-14 15:00:00+00")
    during = _metric_at("db_pool_wait_seconds", "2025-07-14 16:00:00+00")
    after = _metric_at("db_pool_wait_seconds", "2025-07-14 16:30:00+00")
    assert during > 50 * before
    assert after < 0.1


def test_pool_max_drops_to_10_only_between_change_and_revert():
    assert _metric_at("db_pool_max_connections", "2025-07-14 15:19:00+00") == 50
    assert _metric_at("db_pool_max_connections", "2025-07-14 15:20:00+00") == 10
    assert _metric_at("db_pool_max_connections", "2025-07-14 16:10:00+00") == 50


def test_database_stays_healthy():
    hi = _q(
        f"SELECT min(value), max(value) FROM '{TEL}/metrics.parquet' "
        "WHERE metric = 'db_query_duration_seconds'"
    )[0][1]
    assert hi < 0.02, "orders-db must look healthy to rule it out"


def test_red_herrings_leave_traces_in_logs():
    bodies = [r[0] for r in _q(f"SELECT body FROM '{TEL}/logs.parquet'")]
    assert any("search-api v2.31.0" in b for b in bodies)
    assert any("new-cart-banner" in b for b in bodies)


def test_checkout_errors_cluster_in_the_incident():
    rows = _q(
        # naive UTC out of DuckDB: older DuckDB (1.1.3) needs pytz to return tz-aware values
        "SELECT timezone('UTC', min(timestamp)), timezone('UTC', max(timestamp)), count(*) "
        f"FROM '{TEL}/logs.parquet' "
        "WHERE body LIKE 'timed out waiting for connection%'"
    )[0]
    first, last, count = rows
    assert count > 20
    assert first.replace(tzinfo=UTC) >= datetime(2025, 7, 14, 15, 20, tzinfo=UTC)
    assert last.replace(tzinfo=UTC) <= datetime(2025, 7, 14, 16, 15, tzinfo=UTC)


def test_slow_spans_are_pool_acquire():
    top = _q(
        f"SELECT name FROM '{TEL}/traces.parquet' WHERE service = 'checkout-api' "
        "ORDER BY duration_ms DESC LIMIT 20"
    )
    assert {r[0] for r in top} <= {"PlaceOrder", "db.pool.acquire"}


def test_telemetry_never_names_the_cause_outright():
    """Agent-visible telemetry carries evidence, never a verdict."""
    text = " ".join(r[0] for r in _q(f"SELECT body FROM '{TEL}/logs.parquet'")).lower()
    text += json.dumps(json.loads((TEL / "events.json").read_text())).lower()
    for phrase in ("root cause", "caused by", "pool exhaustion", "red herring"):
        assert phrase not in text

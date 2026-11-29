"""IRB-103: every read from the telemetry store is gated by the simulated clock."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("pyarrow")

from replay_bench.clock import SimulatedClock
from replay_bench.pack import load_pack
from replay_bench.store import (
    Filter,
    TelemetryStore,
    column_equals,
    contains,
    label_equals,
    label_regex,
)

PACK = load_pack(Path(__file__).parent.parent / "packs" / "example-checkout-latency")
UTC = timezone.utc


def _store(offset_minutes: float = 0) -> TelemetryStore:
    return TelemetryStore(PACK, SimulatedClock.starting_at(PACK.t0, offset_minutes))


def _latest(rows, key="timestamp"):
    return max(r[key] for r in rows)


def test_nothing_after_now_in_any_table():
    with _store() as store:
        now = store.clock.now
        assert _latest(store.metrics()) <= now
        assert _latest(store.logs(limit=5000)) <= now
        assert _latest(store.spans(limit=5000), "end_time") <= now
        assert all(
            datetime.fromisoformat(e["timestamp"].replace("Z", "+00:00")) <= now
            for e in store.events()
        )


def test_advancing_the_clock_reveals_more():
    with _store() as store:
        before = len(store.metrics("db_pool_wait_seconds"))
        store.clock.advance(30 * 60)
        after = len(store.metrics("db_pool_wait_seconds"))
        assert after == before + 30


def test_revert_is_invisible_until_it_happens():
    with _store() as store:
        assert not store.logs([contains("body", "db.pool.max=50 (was 10)")])
        store.clock.advance(28 * 60)  # 16:10
        assert store.logs([contains("body", "db.pool.max=50 (was 10)")])


def test_explicit_end_beyond_now_is_clipped():
    with _store() as store:
        far = store.clock.now + timedelta(hours=5)
        assert _latest(store.metrics("db_pool_wait_seconds", end=far)) <= store.clock.now


def test_start_after_now_returns_nothing():
    with _store() as store:
        assert store.metrics(start=store.clock.now + timedelta(minutes=1)) == []


def test_window_lower_bound_is_enforced():
    with _store() as store:
        early = store.window_start - timedelta(days=1)
        rows = store.metrics("db_pool_wait_seconds", start=early)
        assert min(r["timestamp"] for r in rows) >= store.window_start


def test_window_end_caps_even_a_late_clock():
    with _store(offset_minutes=600) as store:
        assert _latest(store.metrics()) <= store.window_end


def test_spans_gate_on_end_time_not_start_time():
    with _store(offset_minutes=1000) as late:
        long_spans = [
            sp
            for sp in late.spans(limit=10000)
            if sp["start_time"] > PACK.t0 and sp["duration_ms"] > 1000
        ]
    assert long_spans, "fixture should contain long spans after t0"
    span = long_spans[0]
    midway = span["start_time"] + timedelta(milliseconds=span["duration_ms"] / 2)
    offset = (midway - PACK.t0).total_seconds() / 60
    with _store(offset_minutes=offset) as store:
        ids = {sp["span_id"] for sp in store.spans(limit=10000)}
        assert span["span_id"] not in ids, "an unfinished span must not be visible"
        store.clock.advance(span["duration_ms"] / 1000)
        ids = {sp["span_id"] for sp in store.spans(limit=10000)}
        assert span["span_id"] in ids


def test_timestamps_come_back_in_utc():
    with _store() as store:
        ts = store.metrics("db_pool_wait_seconds", limit=1)[0]["timestamp"]
        assert ts.utcoffset() == timedelta(0)


def test_results_are_deterministic():
    with _store() as a, _store() as b:
        assert a.logs(limit=2000) == b.logs(limit=2000)
        assert a.spans(limit=2000, slowest_first=True) == b.spans(limit=2000, slowest_first=True)


def test_label_filters():
    with _store() as store:
        rows = store.metrics(
            "http_server_requests_total",
            [
                label_equals("labels", "service", "checkout-api"),
                label_equals("labels", "code", "5xx"),
            ],
        )
        assert rows and {r["labels"]["code"] for r in rows} == {"5xx"}
        regex = store.metrics(
            "http_server_requests_total", [label_regex("labels", "service", "checkout-.*")]
        )
        assert {r["service"] for r in regex} == {"checkout-api"}


def test_slowest_spans_first():
    with _store() as store:
        top = store.spans([column_equals("service", "checkout-api")], limit=5, slowest_first=True)
        durations = [s["duration_ms"] for s in top]
        assert durations == sorted(durations, reverse=True)


def test_filter_values_are_parameters_not_sql():
    with _store() as store:
        hostile = "x' OR 1=1 --"
        assert store.logs([contains("body", hostile)]) == []
        assert store.metrics(hostile) == []


def test_unknown_columns_and_orders_are_rejected():
    with pytest.raises(ValueError):
        label_equals("labels; DROP TABLE x", "a", "b")
    with _store() as store:
        with pytest.raises(ValueError):
            store._select("logs", order="body; SELECT 1")
        with pytest.raises(ValueError):
            store._select("truth")


def test_custom_filter_still_gated():
    with _store() as store:
        rows = store.logs([Filter("1 = 1")], limit=5000)
        assert _latest(rows) <= store.clock.now


def test_metric_names_only_include_visible_series():
    with _store() as store:
        names = store.metric_names()
        assert "db_pool_wait_seconds" in names
        assert names == sorted(names)


def test_metric_names_are_not_truncated_by_the_row_cap():
    # the example pack has ~30k metric rows, well over MAX_ROWS
    with _store() as store:
        assert len(store.metric_names()) == 12
        assert "process_cpu_utilization" in store.metric_names()


def test_samples_reads_past_the_row_cap():
    with _store() as store:
        rows = store.samples("http_server_request_duration_seconds_bucket")
        assert len(rows) > 10_000
        assert max(r["timestamp"] for r in rows) <= store.clock.now

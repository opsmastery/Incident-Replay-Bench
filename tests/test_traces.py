"""IRB-106: trace queries, gated on span end time."""

import shutil
from datetime import timedelta
from pathlib import Path

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("pyarrow")

from replay_bench.clock import SimulatedClock
from replay_bench.pack import load_pack
from replay_bench.store import TelemetryStore
from replay_bench.telemetry_layout import utc, write_table
from replay_bench.traces import (
    TraceQueryError,
    get_trace,
    search_traces,
    slowest_spans,
)

EXAMPLE = Path(__file__).parent.parent / "packs" / "example-checkout-latency"
T0 = utc("2025-07-14T15:42:00Z")
A, B, C = "a" * 32, "b" * 32, "c" * 32


def _span(trace, span, parent, service, name, start_s, end_s, status="ok", **attrs):
    start, end = T0 + timedelta(seconds=start_s), T0 + timedelta(seconds=end_s)
    return {
        "trace_id": trace,
        "span_id": span,
        "parent_span_id": parent,
        "service": service,
        "name": name,
        "kind": "server" if parent is None else "internal",
        "start_time": start,
        "end_time": end,
        "duration_ms": (end - start).total_seconds() * 1000,
        "status_code": status,
        "status_message": None,
        "attributes": attrs,
    }


@pytest.fixture
def synthetic(tmp_path):
    dst = tmp_path / EXAMPLE.name
    shutil.copytree(EXAMPLE, dst)
    rows = [
        # trace A: root still running at t0, two children already finished
        _span(A, "a1" * 8, None, "web-frontend", "POST /checkout", -10, 5),
        _span(
            A,
            "a2" * 8,
            "a1" * 8,
            "checkout-api",
            "db.pool.acquire",
            -9,
            -1,
            "error",
            **{"db.pool.name": "orders"},
        ),
        _span(A, "a3" * 8, "a1" * 8, "payments-gateway", "Charge", -8, -7.5),
        # trace B: fast, finished two minutes before t0
        _span(B, "b1" * 8, None, "search-api", "GET /search", -120, -119.9),
        # trace C: slow, finished before t0
        _span(C, "c1" * 8, None, "checkout-api", "PlaceOrder", -60, -55),
        _span(C, "c2" * 8, "c1" * 8, "checkout-api", "db.pool.acquire", -59.5, -55.5),
    ]
    write_table("traces", rows, dst / "telemetry" / "traces.parquet")
    pack = load_pack(dst)
    with TelemetryStore(pack, SimulatedClock.starting_at(pack.t0)) as store:
        yield store


def _example(offset_minutes=0.0):
    pack = load_pack(EXAMPLE)
    return TelemetryStore(pack, SimulatedClock.starting_at(pack.t0, offset_minutes))


# -- get_trace ---------------------------------------------------------------------------


def test_get_trace_hides_spans_that_have_not_finished(synthetic):
    res = get_trace(synthetic, A)
    assert [s["name"] for s in res["spans"]] == ["db.pool.acquire", "Charge"]
    assert all(s["end_time"] <= T0 for s in res["spans"])


def test_get_trace_reveals_root_once_it_ends(synthetic):
    synthetic.clock.advance(5)
    names = [s["name"] for s in get_trace(synthetic, A)["spans"]]
    assert names == ["POST /checkout", "db.pool.acquire", "Charge"]  # ordered by start


def test_unknown_and_unfinished_traces_look_the_same(synthetic):
    assert get_trace(synthetic, "d" * 32)["spans"] == []
    synthetic.clock.elapsed = timedelta(seconds=-20)  # before any span of A ended
    assert get_trace(synthetic, A)["spans"] == []


@pytest.mark.parametrize("bad", ["xyz", "a" * 31, "' OR 1=1 --", "g" * 32])
def test_bad_trace_ids_are_rejected(synthetic, bad):
    with pytest.raises(TraceQueryError, match="32 hex"):
        get_trace(synthetic, bad)


def test_trace_id_is_normalised(synthetic):
    assert get_trace(synthetic, f" {C.upper()} ")["span_count"] == 2


# -- search_traces -----------------------------------------------------------------------


def test_search_is_newest_first(synthetic):
    assert [t["trace_id"] for t in search_traces(synthetic)["traces"]] == [A, C, B]


def test_search_by_service_and_operation(synthetic):
    res = search_traces(synthetic, service="checkout-api", operation="db.pool.acquire")
    assert [t["trace_id"] for t in res["traces"]] == [A, C]


def test_search_by_status_duration_and_attributes(synthetic):
    assert [t["trace_id"] for t in search_traces(synthetic, status="error")["traces"]] == [A]
    assert [
        t["trace_id"] for t in search_traces(synthetic, status="ok", min_duration_ms=4500)["traces"]
    ] == [C]
    res = search_traces(synthetic, attributes={"db.pool.name": "orders"})
    assert [t["trace_id"] for t in res["traces"]] == [A]
    assert search_traces(synthetic, attributes={"db.pool.name": "x' OR '1'='1"})["traces"] == []


def test_summary_of_partly_visible_trace(synthetic):
    a = search_traces(synthetic, status="error")["traces"][0]
    assert a["root_visible"] is False
    assert a["root_service"] == "checkout-api"  # earliest finished span stands in for the root
    assert a["span_count"] == 2
    assert a["error_count"] == 1
    assert a["services"] == ["checkout-api", "payments-gateway"]
    assert a["duration_ms"] == pytest.approx(8000)


def test_summary_of_complete_trace(synthetic):
    c = search_traces(synthetic, operation="PlaceOrder")["traces"][0]
    assert (c["root_name"], c["root_visible"], c["span_count"]) == ("PlaceOrder", True, 2)
    assert c["duration_ms"] == pytest.approx(5000)


def test_search_window_and_limit(synthetic):
    res = search_traces(synthetic, end=T0 - timedelta(seconds=30))
    assert [t["trace_id"] for t in res["traces"]] == [C, B]
    assert [t["trace_id"] for t in search_traces(synthetic, limit=1)["traces"]] == [A]
    with pytest.raises(TraceQueryError, match="limit"):
        search_traces(synthetic, limit=0)


def test_a_limit_above_the_cap_is_capped_not_refused(synthetic, monkeypatch):
    from replay_bench import traces

    full = search_traces(synthetic, limit=100)
    assert "capped_at" not in full
    big = search_traces(synthetic, limit=200)
    assert big["traces"] == full["traces"] and big["capped_at"] == traces.MAX_TRACES
    monkeypatch.setattr(traces, "MAX_TRACES", 1)
    assert search_traces(synthetic, limit=5)["count"] == 1
    assert slowest_spans(synthetic, limit=5000)["capped_at"] == traces.MAX_SPANS
    for bad in (0, -1, True, 2.5):
        with pytest.raises(TraceQueryError, match="positive integer"):
            search_traces(synthetic, limit=bad)
    with pytest.raises(TraceQueryError, match="status"):
        search_traces(synthetic, status="broken")
    with pytest.raises(TraceQueryError, match="negative"):
        search_traces(synthetic, min_duration_ms=-1)


# -- slowest_spans -----------------------------------------------------------------------


def test_slowest_spans(synthetic):
    res = slowest_spans(synthetic, limit=3)
    assert [s["name"] for s in res["spans"]] == ["db.pool.acquire", "PlaceOrder", "db.pool.acquire"]
    assert [s["duration_ms"] for s in res["spans"]] == [8000, 5000, 4000]
    assert slowest_spans(synthetic, service="search-api")["spans"][0]["name"] == "GET /search"


def test_slowest_spans_respect_the_clock(synthetic):
    synthetic.clock.advance(5)
    assert slowest_spans(synthetic, limit=1)["spans"][0]["name"] == "POST /checkout"


# -- example pack ------------------------------------------------------------------------


def test_example_pack_slowest_checkout_spans_are_pool_waits():
    with _example() as store:
        res = slowest_spans(store, service="checkout-api", start=T0 - timedelta(minutes=20))
    assert {s["name"] for s in res["spans"]} == {"db.pool.acquire", "PlaceOrder"}
    assert res["spans"][0]["duration_ms"] > 1000


def test_example_pack_error_traces_cross_services():
    with _example(30) as store:
        traces = search_traces(store, status="error", limit=5)["traces"]
        assert traces
        assert all(t["start_time"] <= store.clock.now for t in traces)
        full = get_trace(store, traces[0]["trace_id"])
    assert {"web-frontend", "checkout-api"} <= {s["service"] for s in full["spans"]}


def test_example_pack_is_deterministic():
    with _example(10) as a, _example(10) as b:
        assert search_traces(a, limit=50) == search_traces(b, limit=50)
        assert slowest_spans(a, limit=50) == slowest_spans(b, limit=50)

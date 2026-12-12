"""IRB-105: LogQL subset, evaluated over clock-gated log records."""

import shutil
from datetime import timedelta
from pathlib import Path

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("pyarrow")

from replay_bench.clock import SimulatedClock
from replay_bench.logql import (
    LogQLError,
    instant_query,
    log_query,
    parse,
    range_query,
)
from replay_bench.pack import load_pack
from replay_bench.store import TelemetryStore
from replay_bench.telemetry_layout import utc, write_table

EXAMPLE = Path(__file__).parent.parent / "packs" / "example-checkout-latency"
T0 = utc("2025-07-14T15:42:00Z")


def _log(minutes_before_t0, body, service="checkout-api", level="error"):
    return {
        "timestamp": T0 - timedelta(minutes=minutes_before_t0),
        "service": service,
        "severity": level.upper(),
        "body": body,
        "labels": {"service": service, "level": level},
        "trace_id": None,
        "span_id": None,
    }


@pytest.fixture
def synthetic(tmp_path):
    dst = tmp_path / EXAMPLE.name
    shutil.copytree(EXAMPLE, dst)
    rows = [
        _log(4, "timeout acquiring connection"),
        _log(3, "timeout acquiring connection"),
        _log(2, "payment declined code=51"),
        _log(1, "timeout acquiring connection"),
        _log(0, "timeout acquiring connection"),
        _log(-0.5, "timeout acquiring connection"),  # 30s after t0: never visible at t0
        _log(2, "GET /search 200", service="search-api", level="info"),
        _log(1, "GET /search 500", service="search-api", level="error"),
        _log(90, "old line", service="search-api", level="info"),
    ]
    write_table("logs", rows, dst / "telemetry" / "logs.parquet")
    pack = load_pack(dst)
    with TelemetryStore(pack, SimulatedClock.starting_at(pack.t0)) as store:
        yield store


def _example(offset_minutes=0.0):
    pack = load_pack(EXAMPLE)
    return TelemetryStore(pack, SimulatedClock.starting_at(pack.t0, offset_minutes))


def _lines(result):
    return [line for s in result["result"] for _, line in s["values"]]


# -- parser ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "message"),
    [
        ('{service="a"} | json', r"pipeline stage '\| json' is not supported"),
        ('{service="a"} | logfmt | level="error"', "pipeline stage"),
        ('{service=~".*"}', "does not match the empty string"),
        ('{service!="a"}', "does not match the empty string"),
        ("{}", "does not match the empty string"),
        ('sum_over_time({service="a"}[5m])', "function 'sum_over_time' is not supported"),
        ('count_over_time({service="a"}[5m]) > 1', "binary operator"),
        ('count_over_time({service="a"}[5m] offset 1h)', "'offset' is not supported"),
        ('sum({service="a"})', "needs a metric query"),
        ('count_over_time({service="a"})', r"expected '\['"),
        ('{service=~"("}', "bad regex"),
        ('{service="a"} |~ "("', "bad regex"),
        ("service", "unknown function"),
    ],
)
def test_unsupported_or_invalid_queries_fail_clearly(query, message):
    with pytest.raises(LogQLError, match=message):
        parse(query)


def test_backtick_strings_are_raw():
    q = parse(r'{service="a"} |~ `\d+ms`')
    assert q.filters[0].text == r"\d+ms"


def test_log_and_metric_entry_points_are_not_mixed(synthetic):
    with pytest.raises(LogQLError, match="metric query"):
        log_query(synthetic, 'count_over_time({service="a"}[5m])')
    with pytest.raises(LogQLError, match="log query"):
        instant_query(synthetic, '{service="a"}')


# -- log queries -------------------------------------------------------------------------


def test_log_query_never_returns_lines_after_now(synthetic):
    res = log_query(synthetic, '{service="checkout-api"}')
    stamps = [t for s in res["result"] for t, _ in s["values"]]
    assert max(stamps) == T0
    assert len(stamps) == 5


def test_end_after_now_is_clamped(synthetic):
    res = log_query(synthetic, '{service="checkout-api"}', end=T0 + timedelta(hours=1))
    assert max(t for s in res["result"] for t, _ in s["values"]) == T0


def test_default_range_is_one_hour(synthetic):
    assert "old line" not in _lines(log_query(synthetic, '{service="search-api"}'))
    res = log_query(synthetic, '{service="search-api"}', start=T0 - timedelta(hours=2))
    assert "old line" in _lines(res)


def test_direction_and_limit(synthetic):
    newest = log_query(synthetic, '{service="checkout-api"}', limit=2)
    assert [t for t, _ in newest["result"][0]["values"]] == [T0, T0 - timedelta(minutes=1)]
    oldest = log_query(synthetic, '{service="checkout-api"}', limit=2, direction="forward")
    assert [t for t, _ in oldest["result"][0]["values"]] == [
        T0 - timedelta(minutes=4),
        T0 - timedelta(minutes=3),
    ]
    with pytest.raises(LogQLError, match="limit"):
        log_query(synthetic, '{service="checkout-api"}', limit=0)


def test_a_limit_above_the_cap_is_capped_not_refused(synthetic, monkeypatch):
    from replay_bench import logql

    q = '{service="checkout-api"}'
    full = log_query(synthetic, q, limit=logql.MAX_LINES)
    assert "capped_at" not in full
    big = log_query(synthetic, q, limit=logql.MAX_LINES + 1)
    assert big["result"] == full["result"] and big["capped_at"] == logql.MAX_LINES
    monkeypatch.setattr(logql, "MAX_LINES", 2)
    capped = log_query(synthetic, q, limit=10)
    assert sum(len(s["values"]) for s in capped["result"]) == 2 and capped["capped_at"] == 2
    for bad in (-1, True, 2.5):
        with pytest.raises(LogQLError, match="positive integer"):
            log_query(synthetic, q, limit=bad)


def test_line_filters(synthetic):
    q = '{service="checkout-api"}'
    assert set(_lines(log_query(synthetic, q + ' |= "payment"'))) == {"payment declined code=51"}
    assert "payment declined code=51" not in _lines(log_query(synthetic, q + ' != "payment"'))
    # regex filters are unanchored, as in Loki
    assert _lines(log_query(synthetic, q + ' |~ "code=\\\\d+"')) == ["payment declined code=51"]
    assert len(_lines(log_query(synthetic, q + ' !~ "code=\\\\d+"'))) == 4
    chained = log_query(synthetic, q + ' |= "timeout" != "acquiring"')
    assert chained["result"] == []


def test_streams_are_grouped_by_labels(synthetic):
    res = log_query(synthetic, '{service="search-api"}')
    assert [s["stream"] for s in res["result"]] == [
        {"level": "error", "service": "search-api"},
        {"level": "info", "service": "search-api"},
    ]


def test_label_matchers(synthetic):
    res = log_query(synthetic, '{level="error", service=~"search.*"}')
    assert _lines(res) == ["GET /search 500"]
    assert log_query(synthetic, '{service=~"search"}')["result"] == []  # anchored


def test_filter_text_is_bound_not_formatted(synthetic):
    assert log_query(synthetic, '{service="checkout-api"} |= "\') OR 1=1 --"')["result"] == []


# -- metric queries ----------------------------------------------------------------------


def test_count_over_time(synthetic):
    res = instant_query(synthetic, 'count_over_time({service="checkout-api"} |= "timeout" [5m])')
    assert res["result"][0]["value"][1] == 4  # the line 30s after t0 is not counted


def test_rate(synthetic):
    res = instant_query(synthetic, 'rate({service="checkout-api"}[5m])')
    assert res["result"][0]["value"][1] == pytest.approx(5 / 300)


def test_sum_by(synthetic):
    q = 'sum by (service) (count_over_time({level="error"}[10m]))'
    res = instant_query(synthetic, q)
    assert {r["metric"]["service"]: r["value"][1] for r in res["result"]} == {
        "checkout-api": 5,
        "search-api": 1,
    }
    assert (
        instant_query(synthetic, 'sum(count_over_time({level="error"}[10m]))')["result"][0][
            "value"
        ][1]
        == 6
    )


def test_topk(synthetic):
    q = 'topk(1, count_over_time({service=~"checkout-api|search-api"}[10m]))'
    res = instant_query(synthetic, q)
    assert [r["metric"]["service"] for r in res["result"]] == ["checkout-api"]


def test_range_query_counts_per_step(synthetic):
    q = 'count_over_time({service="checkout-api"} |= "timeout" [1m])'
    res = range_query(synthetic, q, T0 - timedelta(minutes=4), T0 + timedelta(hours=1))
    values = res["result"][0]["values"]
    assert [v for _, v in values] == [1, 1, 1, 1]  # t-4, t-3, t-1, t0; t-2 has no timeout line
    assert max(t for t, _ in values) == T0


# -- example pack ------------------------------------------------------------------------


def test_example_pack_pool_timeouts_appear_before_the_page():
    q = 'sum(count_over_time({service="checkout-api"} |= "timed out waiting for connection" [10m]))'
    with _example() as store:
        before = instant_query(store, q, time=T0 - timedelta(hours=2))["result"]
        at_page = instant_query(store, q)["result"]
    assert before == []
    assert at_page[0]["value"][1] > 5


def test_example_pack_is_deterministic():
    q = 'sum by (service) (rate({level="error"}[5m]))'
    with _example(20) as a, _example(20) as b:
        start = a.clock.now - timedelta(hours=1)
        assert range_query(a, q, start) == range_query(b, q, start)
        assert log_query(a, '{level="error"}', limit=50) == log_query(
            b, '{level="error"}', limit=50
        )

"""IRB-104: PromQL subset, evaluated over clock-gated samples."""

import math
import shutil
from datetime import timedelta
from pathlib import Path

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("pyarrow")

from replay_bench.clock import SimulatedClock
from replay_bench.pack import load_pack
from replay_bench.promql import (
    MAX_POINTS,
    PromQLError,
    instant_query,
    parse,
    parse_duration,
    range_query,
)
from replay_bench.store import TelemetryStore
from replay_bench.telemetry_layout import utc, write_table

EXAMPLE = Path(__file__).parent.parent / "packs" / "example-checkout-latency"
T0 = utc("2025-07-14T15:42:00Z")


def _row(minutes_before_t0, metric, value, mtype="gauge", **labels):
    labels.setdefault("service", "checkout-api")
    return {
        "timestamp": T0 - timedelta(minutes=minutes_before_t0),
        "metric": metric,
        "type": mtype,
        "value": float(value),
        "service": labels["service"],
        "labels": labels,
    }


@pytest.fixture
def synthetic(tmp_path):
    """The example pack with a tiny, hand-checkable metrics table."""
    dst = tmp_path / EXAMPLE.name
    shutil.copytree(EXAMPLE, dst)
    rows = []
    # counter rising 60/min from 1000, one sample a minute, t0-4m .. t0 (+ one after t0)
    for i, m in enumerate([4, 3, 2, 1, 0, -1]):
        rows.append(_row(m, "reqs_total", 1000 + 60 * i, "counter", code="200"))
        rows.append(_row(m, "reqs_total", 6 * i, "counter", code="500"))
    # counter with a reset
    for m, v in zip([4, 3, 2, 1, 0], [0, 60, 120, 10, 70]):
        rows.append(_row(m, "resets_total", v, "counter"))
    # cumulative histogram buckets at t0
    for le, c in [("0.1", 10), ("0.5", 60), ("1.0", 90), ("+Inf", 100)]:
        rows.append(_row(0, "lat_bucket", c, "counter", le=le))
    # gauges on two services; one sample is older than the 5m lookback
    rows.append(_row(0, "pool_wait", 0.4, service="checkout-api"))
    rows.append(_row(0, "pool_wait", 0.1, service="search-api"))
    rows.append(_row(6, "pool_wait", 9.9, service="old-svc"))
    rows.append(_row(-0.5, "pool_wait", 99.0, service="checkout-api"))  # 30s after t0
    write_table("metrics", rows, dst / "telemetry" / "metrics.parquet")
    pack = load_pack(dst)
    with TelemetryStore(pack, SimulatedClock.starting_at(pack.t0)) as store:
        yield store


def _example(offset_minutes=0.0):
    pack = load_pack(EXAMPLE)
    return TelemetryStore(pack, SimulatedClock.starting_at(pack.t0, offset_minutes))


def _values(result):
    return {tuple(sorted(r["metric"].items())): r["value"][1] for r in result["result"]}


def _by(result, label):
    return {r["metric"].get(label): r["value"][1] for r in result["result"]}


# -- parser ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("query", "message"),
    [
        ("up offset 5m", "'offset' is not supported"),
        ("up @ 100", "'@' modifiers"),
        ("rate(up[5m])[30m:1m]", "subqueries"),
        ("up and on(job) group_left other", "no group_left or group_right allowed for 'and'"),
        ("up / on(job) group_left(job) other", "label 'job' is in both on"),
        ("time(1)", "time\\(\\) takes 0 argument"),
        ("vector()", "vector\\(\\) takes 1 argument"),
        ("up / ignoring(job) group_right(x other", "expected"),
        ("up + bool other", "'bool' applies only to comparisons"),
        ("up and on(job other", "expected"),
        ("predict_linear(up[5m], 60)", "function 'predict_linear' is not supported"),
        ("up[5m]", "must be wrapped in a function"),
        ("sum(up[5m])", "must be wrapped in a function"),
        ("rate(up)", "needs a range selector"),
        ("{}", "at least one matcher that does not match the empty string"),
        ('{job=""}', "at least one matcher"),
        ('{job=~".*", env!="prod"}', "at least one matcher"),
        ('up{__name__="x"}', "metric name set twice"),
        ('{__name__=~"("}', "bad regex"),
        ('up{job=~"("}', "bad regex"),
        ("histogram_quantile(up, x)", "needs a number"),
        ("sum(", "end of query"),
        ("up $", "unexpected character"),
    ],
)
def test_unsupported_or_invalid_queries_fail_clearly(query, message):
    with pytest.raises(PromQLError, match=message):
        parse(query)


def test_metric_names_starting_with_inf_are_not_numbers():
    assert parse("info_metric").metric == "info_metric"


def test_durations():
    assert parse_duration("1h30m") == timedelta(minutes=90)
    assert parse_duration("90s") == timedelta(seconds=90)
    with pytest.raises(PromQLError):
        parse_duration("5x")


def test_grouping_before_or_after_arguments_is_the_same():
    assert parse("sum by (service) (up)") == parse("sum(up) by (service)")


# -- clock -------------------------------------------------------------------------------


def test_instant_query_never_sees_samples_after_now(synthetic):
    res = instant_query(synthetic, "pool_wait")
    assert _by(res, "service")["checkout-api"] == 0.4  # not the 99.0 stamped 30s later


def test_query_time_after_now_is_clamped(synthetic):
    res = instant_query(synthetic, "pool_wait", time=T0 + timedelta(hours=1))
    assert all(r["value"][0] == T0 for r in res["result"])
    assert _by(res, "service")["checkout-api"] == 0.4


def test_range_query_end_is_clamped_to_now():
    with _example(10) as store:
        now = store.clock.now
        res = range_query(
            store, "db_pool_wait_seconds", now - timedelta(minutes=30), now + timedelta(hours=2)
        )
        stamps = [t for r in res["result"] for t, _ in r["values"]]
        assert max(stamps) <= now
        assert len(stamps) == 31


def test_later_clock_reveals_more():
    q = "max_over_time(db_pool_wait_seconds[10m])"
    with _example(-30) as early, _example(0) as late:
        assert not math.isclose(
            instant_query(early, q)["result"][0]["value"][1],
            instant_query(late, q)["result"][0]["value"][1],
        )


# -- selectors ---------------------------------------------------------------------------


def test_lookback_drops_stale_series(synthetic):
    assert "old-svc" not in _by(instant_query(synthetic, "pool_wait"), "service")


def test_label_matchers(synthetic):
    assert set(_by(instant_query(synthetic, 'pool_wait{service="search-api"}'), "service")) == {
        "search-api"
    }
    assert set(_by(instant_query(synthetic, 'pool_wait{service!="search-api"}'), "service")) == {
        "checkout-api"
    }
    assert set(_by(instant_query(synthetic, 'pool_wait{service=~"check.*"}'), "service")) == {
        "checkout-api"
    }
    assert set(_by(instant_query(synthetic, 'pool_wait{service!~"check.*"}'), "service")) == {
        "search-api"
    }
    # regexes are fully anchored, as in Prometheus
    assert instant_query(synthetic, 'pool_wait{service=~"check"}')["result"] == []


def test_missing_label_equals_empty_string(synthetic):
    assert len(instant_query(synthetic, 'pool_wait{pool=""}')["result"]) == 2
    assert instant_query(synthetic, 'pool_wait{pool!=""}')["result"] == []


def test_label_values_are_bound_not_formatted(synthetic):
    res = instant_query(synthetic, 'pool_wait{service="x\') OR 1=1 --"}')
    assert res["result"] == []


def test_instant_vector_keeps_metric_name(synthetic):
    res = instant_query(synthetic, 'pool_wait{service="search-api"}')
    assert res["result"][0]["metric"] == {"__name__": "pool_wait", "service": "search-api"}


# -- functions ---------------------------------------------------------------------------


def test_rate_matches_prometheus_extrapolation(synthetic):
    res = instant_query(synthetic, "rate(reqs_total[5m])")
    got = _by(res, "code")
    assert got["200"] == pytest.approx(1.0)
    assert got["500"] == pytest.approx(0.08)  # 6/min starting at 0: no extrapolation to start
    assert all("__name__" not in r["metric"] for r in res["result"])


def test_increase_handles_counter_resets(synthetic):
    res = instant_query(synthetic, "increase(resets_total[5m])")
    assert res["result"][0]["value"][1] == pytest.approx(190.0)


def test_rate_needs_two_samples(synthetic):
    assert instant_query(synthetic, "rate(reqs_total[1m])")["result"] == []


def test_over_time_functions(synthetic):
    q = 'reqs_total{code="200"}[5m]'
    assert instant_query(synthetic, f"max_over_time({q})")["result"][0]["value"][1] == 1240
    assert instant_query(synthetic, f"min_over_time({q})")["result"][0]["value"][1] == 1000
    assert instant_query(synthetic, f"count_over_time({q})")["result"][0]["value"][1] == 5
    assert instant_query(synthetic, f"avg_over_time({q})")["result"][0]["value"][1] == 1120
    assert instant_query(synthetic, f"sum_over_time({q})")["result"][0]["value"][1] == 5600


def test_histogram_quantile(synthetic):
    assert instant_query(synthetic, "histogram_quantile(0.5, lat_bucket)")["result"][0]["value"][
        1
    ] == pytest.approx(0.42)
    # rank falls in the +Inf bucket: answer is the highest finite bound
    assert instant_query(synthetic, "histogram_quantile(0.99, lat_bucket)")["result"][0]["value"][
        1
    ] == pytest.approx(1.0)
    assert instant_query(synthetic, "histogram_quantile(0.05, lat_bucket)")["result"][0]["value"][
        1
    ] == pytest.approx(0.05)


def test_abs_and_negation(synthetic):
    res = instant_query(synthetic, 'abs(-pool_wait{service="checkout-api"})')
    assert res["result"][0]["value"][1] == 0.4


# -- aggregation and arithmetic ----------------------------------------------------------


def test_aggregations(synthetic):
    assert instant_query(synthetic, "sum(pool_wait)")["result"][0]["value"][1] == pytest.approx(0.5)
    assert instant_query(synthetic, "count(pool_wait)")["result"][0]["value"][1] == 2
    assert instant_query(synthetic, "max(pool_wait)")["result"][0]["value"][1] == 0.4
    assert instant_query(synthetic, "min(pool_wait)")["result"][0]["value"][1] == 0.1
    by = instant_query(synthetic, "sum by (code) (rate(reqs_total[5m]))")
    assert [r["metric"] for r in by["result"]] == [{"code": "200"}, {"code": "500"}]
    without = instant_query(synthetic, "sum without (code) (rate(reqs_total[5m]))")
    assert without["result"][0]["metric"] == {"service": "checkout-api"}


def test_topk_keeps_labels(synthetic):
    res = instant_query(synthetic, "topk(1, pool_wait)")
    assert [r["metric"]["service"] for r in res["result"]] == ["checkout-api"]
    res = instant_query(synthetic, "bottomk(1, pool_wait)")
    assert [r["metric"]["service"] for r in res["result"]] == ["search-api"]


def test_error_ratio(synthetic):
    q = 'sum(rate(reqs_total{code="500"}[5m])) / sum(rate(reqs_total[5m]))'
    assert instant_query(synthetic, q)["result"][0]["value"][1] == pytest.approx(0.08 / 1.08)


def test_scalar_arithmetic_and_precedence(synthetic):
    res = instant_query(synthetic, "1 + 2 * 3")
    assert res["resultType"] == "scalar"
    assert res["result"][1] == 7
    assert instant_query(synthetic, "(1 + 2) * 3")["result"][1] == 9
    assert instant_query(synthetic, "1 / 0")["result"][1] == math.inf


def test_vector_matching_is_one_to_one(synthetic):
    res = instant_query(synthetic, "pool_wait * 100")
    assert _by(res, "service") == pytest.approx({"checkout-api": 40.0, "search-api": 10.0})
    assert "__name__" not in res["result"][0]["metric"]
    same = instant_query(synthetic, "pool_wait / sum by (service) (pool_wait)")
    assert _by(same, "service") == {"checkout-api": 1.0, "search-api": 1.0}
    # label sets differ ({service} vs {}), so nothing matches
    assert instant_query(synthetic, "pool_wait / sum(pool_wait)")["result"] == []


# -- range queries -----------------------------------------------------------------------


def test_range_query_steps(synthetic):
    res = range_query(
        synthetic,
        'pool_wait{service="checkout-api"}',
        T0 - timedelta(minutes=2),
        step=timedelta(minutes=1),
    )
    assert res["resultType"] == "matrix"
    # t0-2m and t0-1m have no checkout sample within the 5m lookback; the 99.0 after t0 is hidden
    assert res["result"][0]["values"] == [(T0, 0.4)]


def test_range_query_limits(synthetic):
    with pytest.raises(PromQLError, match="exceeds"):
        range_query(synthetic, "pool_wait", T0 - timedelta(hours=6), step=timedelta(seconds=1))
    assert MAX_POINTS == 11_000
    with pytest.raises(PromQLError, match="step must be positive"):
        range_query(synthetic, "pool_wait", T0, step=timedelta(0))


def test_range_query_on_scalar(synthetic):
    res = range_query(synthetic, "2", T0 - timedelta(minutes=2))
    assert res["result"] == [
        {
            "metric": {},
            "values": [
                (T0 - timedelta(minutes=2), 2.0),
                (T0 - timedelta(minutes=1), 2.0),
                (T0, 2.0),
            ],
        }
    ]


# -- example pack ------------------------------------------------------------------------


P99 = (
    "histogram_quantile(0.99, sum by (le, service) "
    "(rate(http_server_request_duration_seconds_bucket[5m])))"
)


def test_example_pack_checkout_p99_rises_before_the_page():
    with _example() as store:
        before = _by(instant_query(store, P99, time=T0 - timedelta(hours=2)), "service")
        at_page = _by(instant_query(store, P99), "service")
    assert at_page["checkout-api"] > 2 * before["checkout-api"]
    assert set(at_page) >= {"checkout-api", "search-api"}


def test_example_pack_results_are_deterministic():
    with _example(15) as a, _example(15) as b:
        start = a.clock.now - timedelta(hours=1)
        assert range_query(a, P99, start) == range_query(b, P99, start)


# -- time(), vector() and comparisons ---------------------------------------------------


def test_time_is_the_evaluation_time(synthetic):
    r = instant_query(synthetic, "time()")
    assert r["resultType"] == "scalar" and r["result"][1] == T0.timestamp()


def test_time_in_a_range_query_follows_each_step(synthetic):
    r = range_query(synthetic, "time()", T0 - timedelta(minutes=2), T0, timedelta(minutes=1))
    values = [v for _, v in r["result"][0]["values"]]
    assert values == [T0.timestamp() - 120, T0.timestamp() - 60, T0.timestamp()]


def test_vector_turns_a_scalar_into_a_labelless_sample(synthetic):
    r = instant_query(synthetic, "vector(time() - 60)")
    assert r["resultType"] == "vector"
    assert r["result"] == [{"metric": {}, "value": (T0, T0.timestamp() - 60)}]


def test_vector_needs_a_scalar(synthetic):
    with pytest.raises(PromQLError, match="needs a scalar"):
        instant_query(synthetic, "vector(pool_wait)")


def test_comparison_filters_and_keeps_labels(synthetic):
    r = instant_query(synthetic, "pool_wait > 0.2")
    assert [x["metric"] for x in r["result"]] == [
        {"__name__": "pool_wait", "service": "checkout-api"}
    ]
    assert r["result"][0]["value"][1] == 0.4


def test_comparison_with_scalar_on_the_left(synthetic):
    r = instant_query(synthetic, "0.2 > pool_wait")
    assert _by(r, "service") == {"search-api": 0.1}


def test_bool_comparison_returns_one_or_zero(synthetic):
    r = instant_query(synthetic, "pool_wait > bool 0.2")
    assert _by(r, "service") == {"checkout-api": 1.0, "search-api": 0.0}
    assert all("__name__" not in x["metric"] for x in r["result"])
    assert instant_query(synthetic, "2 >= bool 2")["result"][1] == 1.0


def test_vector_to_vector_comparison_matches_one_to_one(synthetic):
    r = instant_query(synthetic, "pool_wait >= pool_wait * 2")
    assert r["result"] == []
    r = instant_query(synthetic, "pool_wait != bool pool_wait")
    assert set(_by(r, "service").values()) == {0.0}


def test_comparison_binds_looser_than_arithmetic(synthetic):
    # staleness-alert shape: (time() - x) > 600, not time() - (x > 600)
    ages = instant_query(synthetic, "time() - (pool_wait * 0 + time() - 900) > 600")
    assert _by(ages, "service") == {"checkout-api": 900.0, "search-api": 900.0}
    assert (
        instant_query(synthetic, "time() - (pool_wait * 0 + time() - 900) > 1000")["result"] == []
    )


def test_or_keeps_the_left_side_and_adds_unmatched_right(synthetic):
    r = instant_query(synthetic, 'pool_wait{service="search-api"} * 10 or pool_wait')
    assert _values(r) == {
        (("service", "search-api"),): 1.0,  # from the left: arithmetic dropped the name
        (("__name__", "pool_wait"), ("service", "checkout-api")): 0.4,
    }
    # the name is not part of the match, so the right side adds nothing here
    assert _by(instant_query(synthetic, "pool_wait * 10 or pool_wait"), "service") == {
        "checkout-api": 4.0,
        "search-api": 1.0,
    }


def test_and_and_unless_filter_the_left_side(synthetic):
    r = instant_query(synthetic, "pool_wait and pool_wait > 0.2")
    assert [x["metric"] for x in r["result"]] == [
        {"__name__": "pool_wait", "service": "checkout-api"}
    ]
    assert _by(instant_query(synthetic, "pool_wait unless pool_wait > 0.2"), "service") == {
        "search-api": 0.1
    }
    r = instant_query(synthetic, 'pool_wait and on(service) reqs_total{code="500"}')
    assert _by(r, "service") == {"checkout-api": 0.4}


def test_set_operator_precedence(synthetic):
    # or binds loosest, then and/unless, then comparisons
    r = instant_query(synthetic, "pool_wait > 0.2 or pool_wait < 0.2")
    assert _by(r, "service") == {"checkout-api": 0.4, "search-api": 0.1}
    r = instant_query(synthetic, "pool_wait and pool_wait > 0.2 or pool_wait < 0.2")
    assert _by(r, "service") == {"checkout-api": 0.4, "search-api": 0.1}
    r = instant_query(synthetic, "pool_wait unless pool_wait > 0.2 or pool_wait > 0.2")
    assert _by(r, "service") == {"checkout-api": 0.4, "search-api": 0.1}


def test_ignoring_and_on_match_vectors_with_different_labels(synthetic):
    errors, ok = 'reqs_total{code="500"}', 'reqs_total{code="200"}'
    assert instant_query(synthetic, f"{errors} / {ok}")["result"] == []  # code differs
    r = instant_query(synthetic, f"{errors} / ignoring(code) {ok}")
    assert _values(r) == {(("service", "checkout-api"),): 24 / 1240}
    r = instant_query(synthetic, f"{errors} / on(service) {ok}")
    assert _values(r) == {(("service", "checkout-api"),): 24 / 1240}
    # a filtering comparison with on() keeps only the on() labels, as Prometheus
    r = instant_query(synthetic, f"{errors} > on(service) pool_wait")
    assert _values(r) == {(("service", "checkout-api"),): 24.0}


def test_group_left_matches_many_to_one(synthetic):
    r = instant_query(synthetic, "reqs_total / on(service) group_left pool_wait")
    assert _values(r) == {
        (("code", "200"), ("service", "checkout-api")): 1240 / 0.4,
        (("code", "500"), ("service", "checkout-api")): 24 / 0.4,
    }
    # a filtering comparison keeps the many side's labels, metric name included
    r = instant_query(synthetic, "reqs_total > on(service) group_left pool_wait")
    assert {x["metric"]["__name__"] for x in r["result"]} == {"reqs_total"}
    assert _by(r, "code") == {"200": 1240.0, "500": 24.0}


def test_group_left_copies_labels_from_the_one_side(synthetic):
    r = instant_query(synthetic, 'pool_wait * on(service) group_left(code) reqs_total{code="500"}')
    assert _values(r) == {(("code", "500"), ("service", "checkout-api")): 0.4 * 24}


def test_group_right_keeps_the_operand_order(synthetic):
    r = instant_query(synthetic, "pool_wait / on(service) group_right reqs_total")
    assert _by(r, "code") == {"200": 0.4 / 1240, "500": 0.4 / 24}


def test_group_errors(synthetic):
    with pytest.raises(PromQLError, match="right-hand side has more than one sample"):
        instant_query(synthetic, "pool_wait / on(service) group_left reqs_total")
    # copying a label the one side lacks removes it, so the two results collide
    with pytest.raises(PromQLError, match="grouping labels must make each result unique"):
        instant_query(synthetic, "pool_wait * on(service) group_right(code) reqs_total")


def test_matching_errors(synthetic):
    with pytest.raises(PromQLError, match="many-to-many matching on the left-hand side"):
        instant_query(synthetic, "reqs_total / on(service) pool_wait")
    with pytest.raises(PromQLError, match="needs a vector on both sides"):
        instant_query(synthetic, "1 or pool_wait")
    with pytest.raises(PromQLError, match="only allowed between two vectors"):
        instant_query(synthetic, "pool_wait + on(service) 1")


def test_scalar_comparison_needs_bool(synthetic):
    with pytest.raises(PromQLError, match="must use bool"):
        instant_query(synthetic, "time() > 1")


def test_duplicate_samples_in_a_series_count_once(tmp_path):
    """Imported packs can repeat a row (same series, timestamp and value). Prometheus keeps
    the first sample per timestamp; rate() must not divide by a zero time span."""
    dst = tmp_path / EXAMPLE.name
    shutil.copytree(EXAMPLE, dst)
    rows = []
    for i, m in enumerate([4, 3, 2, 1, 0]):
        rows += [_row(m, "reqs_total", 60 * i, "counter")] * 2  # every sample twice
        rows.append(_row(m, "single_total", 60 * i, "counter"))  # the same series, once
    rows += [_row(1, "once_total", 5, "counter")] * 3  # one instant, three copies
    write_table("metrics", rows, dst / "telemetry" / "metrics.parquet")
    pack = load_pack(dst)
    with TelemetryStore(pack, SimulatedClock.starting_at(pack.t0)) as store:
        for fn in ("rate", "increase"):
            doubled = _values(instant_query(store, f"{fn}(reqs_total[5m])"))
            single = _values(instant_query(store, f"{fn}(single_total[5m])"))
            assert len(doubled) == 1 and list(doubled.values()) == list(single.values())
        assert instant_query(store, "rate(once_total[5m])")["result"] == []
        assert instant_query(store, "sum(rate(once_total[5m]))")["result"] == []
        res = range_query(
            store, "sum(rate(once_total[5m]))", T0 - timedelta(minutes=3), T0, timedelta(minutes=1)
        )
        assert res["result"] == []


# -- selectors without a metric name (IRB-514) -------------------------------------------


def _names(result):
    return sorted({r["metric"].get("__name__", "") for r in result["result"]})


def test_name_matcher_equals_the_metric_name(synthetic):
    assert _values(instant_query(synthetic, '{__name__="pool_wait"}')) == _values(
        instant_query(synthetic, "pool_wait")
    )


def test_label_only_selector_reads_every_metric_with_that_label(synthetic):
    res = instant_query(synthetic, '{service="search-api"}')
    assert res["result"][0]["metric"] == {"__name__": "pool_wait", "service": "search-api"}
    assert _names(instant_query(synthetic, '{service="checkout-api"}')) == [
        "lat_bucket",
        "pool_wait",
        "reqs_total",
        "resets_total",
    ]


def test_name_regex_matchers_are_anchored_and_can_negate(synthetic):
    assert _names(instant_query(synthetic, '{__name__=~"reqs_.*"}')) == ["reqs_total"]
    assert _names(instant_query(synthetic, '{__name__=~"reqs"}')) == []  # fully anchored
    assert _names(
        instant_query(synthetic, '{__name__!~"reqs_.*|lat_.*", service="checkout-api"}')
    ) == [
        "pool_wait",
        "resets_total",
    ]
    assert _names(instant_query(synthetic, '{__name__!="pool_wait", service="checkout-api"}')) == [
        "lat_bucket",
        "reqs_total",
        "resets_total",
    ]


def test_metric_discovery_by_name(synthetic):
    res = instant_query(synthetic, 'count by (__name__) ({service="checkout-api"})')
    counts = {r["metric"]["__name__"]: r["value"][1] for r in res["result"]}
    assert counts == {"lat_bucket": 4, "pool_wait": 1, "reqs_total": 2, "resets_total": 1}


def test_name_less_range_selector_in_rate(synthetic):
    assert _values(instant_query(synthetic, 'rate({__name__="reqs_total"}[5m])')) == _values(
        instant_query(synthetic, "rate(reqs_total[5m])")
    )


def test_name_less_selector_is_clock_gated(synthetic):
    res = instant_query(synthetic, '{service="checkout-api", __name__="pool_wait"}')
    assert [r["value"][1] for r in res["result"]] == [0.4]  # not the 99.0 stamped after t0


def test_name_less_selector_still_hits_the_sample_cap(synthetic, monkeypatch):
    import replay_bench.store as store_module

    monkeypatch.setattr(store_module, "MAX_SAMPLES", 3)
    with pytest.raises(ValueError, match="more than 3 samples"):
        instant_query(synthetic, '{service="checkout-api"}')

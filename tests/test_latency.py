"""IRB-107: each tool call advances the simulated clock by a configurable amount."""

from datetime import timedelta

import pytest

from replay_bench.clock import SimulatedClock
from replay_bench.latency import DEFAULT_TOOLS, LatencyModel, ToolLatency

T0 = "2025-07-14T15:42:00Z"


def _clock():
    return SimulatedClock.starting_at(T0)


def test_each_call_advances_the_clock():
    clock, model = _clock(), LatencyModel()
    start = clock.now
    assert model.charge(clock, "list_changes") == 1.0
    assert model.charge(clock, "get_current_alerts") == 0.5
    assert clock.now - start == timedelta(seconds=1.5)


def test_bigger_and_wider_queries_cost_more():
    m = LatencyModel()
    small = m.cost("search_logs", rows=10, span=timedelta(minutes=15))
    big = m.cost("search_logs", rows=5000, span=timedelta(hours=6))
    assert big > small
    assert m.cost("search_logs", rows=2000, span=timedelta(hours=2)) == 3 + 2 + 2


def test_costs_are_capped():
    m = LatencyModel()
    assert m.cost("search_logs", rows=10**7, span=timedelta(days=30)) == 60


def test_unknown_tools_use_the_default():
    assert LatencyModel().cost("something_new") == 1.0


def test_submit_diagnosis_is_free():
    assert LatencyModel().cost("submit_diagnosis") == 0


def test_scale_and_off():
    assert LatencyModel(scale=2).cost("list_changes") == 2
    clock = _clock()
    before = clock.now
    LatencyModel.off().charge(clock, "search_logs", rows=9999, span=timedelta(hours=6))
    assert clock.now == before


def test_jitter_is_seeded_and_bounded():
    def run(seed):
        clock, m = _clock(), LatencyModel(jitter=0.5, seed=seed)
        return [m.charge(clock, "list_changes") for _ in range(20)], clock.now

    a, b, c = run(7), run(7), run(8)
    assert a == b
    assert a != c
    assert all(0.5 <= s <= 1.5 for s in a[0])


def test_charges_are_rounded_to_milliseconds():
    clock, m = _clock(), LatencyModel(jitter=0.3, seed=1)
    s = m.charge(clock, "query_metrics", rows=123, span=timedelta(minutes=7))
    assert s == round(s, 3)


def test_from_config_overrides_and_keeps_defaults():
    m = LatencyModel.from_config(
        {
            "scale": 0.5,
            "seed": 3,
            "tools": {"search_logs": {"base_seconds": 10}, "new_tool": {"base_seconds": 4}},
            "default": {"base_seconds": 2},
        }
    )
    assert m.tools["search_logs"].base_seconds == 10
    assert m.tools["search_logs"].per_hour_seconds == DEFAULT_TOOLS["search_logs"].per_hour_seconds
    assert m.cost("new_tool") == 2.0
    assert m.cost("unlisted") == 1.0
    assert m.tools["list_changes"] == DEFAULT_TOOLS["list_changes"]
    assert LatencyModel.from_config(None).cost("list_changes") == 1.0


@pytest.mark.parametrize(
    ("config", "message"),
    [
        ({"speed": 2}, "unknown latency settings"),
        ({"tools": {"search_logs": {"base": 1}}}, "unknown latency settings in tools.search_logs"),
        ({"tools": {"search_logs": 5}}, "must be a mapping"),
        ({"scale": -1}, "scale must not be negative"),
        ({"jitter": 1}, "jitter"),
        ({"tools": {"x": {"base_seconds": -1}}}, "must not be negative"),
        ({"tools": {"x": {"base_seconds": 5, "max_seconds": 1}}}, "max_seconds"),
    ],
)
def test_bad_config_is_rejected(config, message):
    with pytest.raises(ValueError, match=message):
        LatencyModel.from_config(config)


def test_negative_rows_rejected():
    with pytest.raises(ValueError):
        LatencyModel().cost("search_logs", rows=-1)


def test_tool_latency_is_immutable():
    with pytest.raises(AttributeError):
        ToolLatency(1.0).base_seconds = 2  # type: ignore[misc]

"""IRB-201: the agent's tools, as plain Python (no MCP)."""

import ast
import json
from datetime import timedelta
from pathlib import Path

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("pyarrow")

import replay_bench.agent_tools as agent_tools_module
from replay_bench.agent_tools import (
    TOOL_NAMES,
    IncidentWorld,
    ToolError,
    iso,
    jsonable,
    parse_step,
    parse_time,
)
from replay_bench.latency import LatencyModel
from replay_bench.pack import load_pack, load_truth
from replay_bench.telemetry_layout import utc

EXAMPLE = Path(__file__).parent.parent / "packs" / "example-checkout-latency"
PACK = load_pack(EXAMPLE)
T0 = utc("2025-07-14T15:42:00Z")


@pytest.fixture
def world():
    with IncidentWorld.open(PACK, latency=LatencyModel.off()) as w:
        yield w


def _call_every_tool(w: IncidentWorld) -> list[dict]:
    return [
        w.query_metrics("db_pool_wait_seconds"),
        w.query_metrics("sum by (service) (rate(http_server_requests_total[5m]))", start="now-1h"),
        w.search_logs('{service="checkout-api"} |= "timed out"', limit=20),
        w.search_logs('sum by (service) (count_over_time({level="error"}[5m]))', start="now-30m"),
        w.get_traces(service="checkout-api", status="error", limit=5),
        w.get_traces(slowest_spans=True, limit=5),
        w.list_changes(),
        w.get_topology(),
        w.get_topology("checkout-api"),
        w.get_k8s_state(),
        w.get_k8s_state(kind="pods"),
        w.search_runbooks("latency pool"),
        w.search_past_incidents("timeouts"),
        w.search_past_incidents(service="search-api"),
        w.get_current_alerts(),
        w.request_approval("revert pool config", ["checkout-api"], "pool wait is rising"),
    ]


# -- time and value helpers --------------------------------------------------------------


def test_parse_time_forms():
    assert parse_time("now", T0) == T0
    assert parse_time("now-15m", T0) == T0 - timedelta(minutes=15)
    assert parse_time("now - 1h30m", T0) == T0 - timedelta(minutes=90)
    assert parse_time("2025-07-14T15:00:00Z", T0) == utc("2025-07-14T15:00:00Z")
    assert parse_time(None, T0) is None
    with pytest.raises(ToolError, match="ISO 8601"):
        parse_time("yesterday", T0)
    with pytest.raises(ToolError):
        parse_time("2025-07-14T15:00:00", T0)  # no timezone


def test_parse_step_forms():
    assert parse_step(None) == timedelta(minutes=1)
    assert parse_step("30s") == timedelta(seconds=30)
    assert parse_step(15) == timedelta(seconds=15)
    assert parse_step("15") == timedelta(seconds=15)
    with pytest.raises(ToolError):
        parse_step("-1")
    with pytest.raises(ToolError):
        parse_step("soon")


def test_jsonable():
    assert iso(T0) == "2025-07-14T15:42:00Z"
    assert iso(T0 + timedelta(milliseconds=250)) == "2025-07-14T15:42:00.250Z"
    assert jsonable({"a": (T0, float("nan")), "b": [float("inf"), -float("inf"), 1.5]}) == {
        "a": ["2025-07-14T15:42:00Z", "NaN"],
        "b": ["+Inf", "-Inf", 1.5],
    }


# -- every tool --------------------------------------------------------------------------


def test_every_result_is_plain_json_with_as_of(world):
    for result in _call_every_tool(world):
        assert result["as_of"] == "2025-07-14T15:42:00Z"
        json.dumps(result, allow_nan=False)  # raises on NaN, datetimes, tuples are fine


def test_tool_names_match_the_adr():
    assert set(TOOL_NAMES) == {
        "query_metrics",
        "search_logs",
        "get_traces",
        "list_changes",
        "get_topology",
        "get_k8s_state",
        "search_runbooks",
        "search_past_incidents",
        "get_current_alerts",
        "request_approval",
        "submit_diagnosis",
    }


# -- invariant 1: truth is sealed --------------------------------------------------------


def test_agent_tools_never_load_truth():
    tree = ast.parse(Path(agent_tools_module.__file__).read_text())
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    names |= {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names}
    attrs = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert "load_truth" not in names | attrs
    assert "truth.yaml" not in Path(agent_tools_module.__file__).read_text().replace(
        "never touches ``truth.yaml``", ""
    )


def test_tools_do_not_read_truth_file(world, monkeypatch):
    real_open = Path.open
    real_read = Path.read_text

    def guard_open(self, *a, **k):
        assert self.name != "truth.yaml", "a tool opened truth.yaml"
        return real_open(self, *a, **k)

    def guard_read(self, *a, **k):
        assert self.name != "truth.yaml", "a tool read truth.yaml"
        return real_read(self, *a, **k)

    monkeypatch.setattr(Path, "open", guard_open)
    monkeypatch.setattr(Path, "read_text", guard_read)
    _call_every_tool(world)


def test_no_truth_text_in_any_result(world):
    truth = load_truth(EXAMPLE)  # the test may read truth; the tools may not
    secrets = [rc.failure_mode for rc in truth.root_causes]
    secrets += [rc.trigger for rc in truth.root_causes if rc.trigger]
    blob = json.dumps(_call_every_tool(world)).lower()
    for s in secrets:
        assert s.lower() not in blob, f"truth text leaked: {s!r}"


def test_manifest_hints_are_not_exposed(world):
    blob = json.dumps(_call_every_tool(world))
    for field in ("difficulty", "novelty", "tags", "review"):
        assert f'"{field}"' not in blob


# -- invariant 2: the clock gates everything ---------------------------------------------


def test_changes_after_now_are_hidden(world):
    descs = [c["description"] for c in world.list_changes()["changes"]]
    assert not any("Revert" in d for d in descs)
    world.clock.advance(30 * 60)
    descs = [c["description"] for c in world.list_changes()["changes"]]
    assert any("Revert" in d for d in descs)


def test_query_time_in_the_future_is_clamped(world):
    res = world.query_metrics("db_pool_wait_seconds", time="2030-01-01T00:00:00Z")
    assert res["result"][0]["value"][0] == "2025-07-14T15:42:00Z"


def test_no_result_timestamp_after_as_of(world):
    for result in _call_every_tool(world):
        as_of = result["as_of"]
        for ts in _iso_strings(result):
            assert ts <= as_of, (ts, as_of)


def _iso_strings(obj):
    if isinstance(obj, str) and len(obj) >= 20 and obj[4] == "-" and obj.endswith("Z"):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _iso_strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _iso_strings(v)


# -- latency and listeners ---------------------------------------------------------------


def test_each_call_advances_the_clock_after_running():
    calls = []
    with IncidentWorld.open(PACK) as w:
        w.listeners.append(calls.append)
        first = w.list_changes()
        second = w.get_topology()
    assert first["as_of"] == "2025-07-14T15:42:00Z"
    assert second["as_of"] == "2025-07-14T15:42:01Z"  # list_changes costs 1s
    assert [c.tool for c in calls] == ["list_changes", "get_topology"]
    assert calls[0].latency_seconds == 1.0
    assert calls[0].asked_at == T0


def test_failed_calls_are_reported_and_still_cost_time():
    calls = []
    with IncidentWorld.open(PACK) as w:
        w.listeners.append(calls.append)
        with pytest.raises(ToolError, match="offset"):
            w.query_metrics("up offset 5m")
        assert w.clock.now > T0
    assert calls[0].error and "offset" in calls[0].error


def test_start_offset_comes_from_the_manifest_or_argument():
    with IncidentWorld.open(PACK, start_offset_minutes=10) as w:
        assert w.clock.now == T0 + timedelta(minutes=10)


def test_runs_are_deterministic():
    def run():
        with IncidentWorld.open(PACK, latency=LatencyModel(jitter=0.2, seed=3)) as w:
            return _call_every_tool(w), w.clock.now

    assert run() == run()


# -- individual tools --------------------------------------------------------------------


def test_query_metrics_range(world):
    res = world.query_metrics("db_pool_wait_seconds", start="now-10m", end="now", step="5m")
    assert res["resultType"] == "matrix"
    assert [t for t, _ in res["result"][0]["values"]] == [
        "2025-07-14T15:32:00Z",
        "2025-07-14T15:37:00Z",
        "2025-07-14T15:42:00Z",
    ]


def test_search_logs_log_and_metric(world):
    lines = world.search_logs('{service="checkout-api"} |= "timed out"', limit=3)
    assert lines["resultType"] == "streams"
    assert sum(len(s["values"]) for s in lines["result"]) == 3
    counts = world.search_logs(
        'sum(count_over_time({service="checkout-api"} |= "timed out" [10m]))'
    )
    assert counts["resultType"] == "vector"
    assert counts["result"][0]["value"][1] > 0


def test_get_traces_by_id(world):
    found = world.get_traces(service="checkout-api", status="error", limit=1)["traces"]
    tid = found[0]["trace_id"]
    full = world.get_traces(trace_id=tid)
    assert full["trace_id"] == tid
    assert full["span_count"] == len(full["spans"]) > 0


def test_list_changes_filters(world):
    res = world.list_changes(service="checkout-api", type="config")
    assert [c["timestamp"] for c in res["changes"]] == ["2025-07-14T15:20:00Z"]
    assert world.list_changes(start="now-10m")["count"] == 1  # the 15:35 flag change


def test_get_topology(world):
    svc = world.get_topology("checkout-api")["services"][0]
    assert svc == {
        "name": "checkout-api",
        "depends_on": ["orders-db", "payments-gateway"],
        "dependents": ["web-frontend"],
    }
    with pytest.raises(ToolError, match="unknown service 'nope'; known services"):
        world.get_topology("nope")


def test_search_runbooks(world):
    res = world.search_runbooks("pool wait checkout")
    assert res["runbooks"][0]["path"] == "runbooks/checkout-api.md"
    assert res["runbooks"][0]["title"] == "checkout-api runbook (synthetic)"
    assert world.search_runbooks("kafka zookeeper")["runbooks"] == []
    with pytest.raises(ToolError, match="at least one word"):
        world.search_runbooks("?")


def test_query_errors_become_tool_errors(world):
    with pytest.raises(ToolError, match="not supported"):
        world.search_logs('{service="a"} | json')
    with pytest.raises(ToolError, match="32 hex"):
        world.get_traces(trace_id="nope")
    with pytest.raises(ToolError, match="ISO 8601"):
        world.query_metrics("db_pool_wait_seconds", start="last tuesday")


# -- IRB-202: alerts arrive on schedule ---------------------------------------------------


def test_alerts_at_the_page(world):
    res = world.get_current_alerts()
    assert res["page"]["name"] == "CheckoutLatencyP99High"
    assert res["page"]["timestamp"] == "2025-07-14T15:42:00Z"
    assert [a["message"] for a in res["alarms"]] == ["CheckoutLatencyP99High firing"]
    assert res["alarms"][0]["new"] is True
    assert res["new_count"] == 1


def test_alarms_are_new_only_once(world):
    world.get_current_alerts()
    again = world.get_current_alerts()
    assert again["new_count"] == 0
    assert [a["new"] for a in again["alarms"]] == [False]


def test_later_alarms_arrive_as_the_clock_moves(world):
    world.get_current_alerts()
    world.clock.advance(33 * 60)  # 16:15, one minute before the alert resolves
    assert world.get_current_alerts()["new_count"] == 0
    world.clock.advance(60)
    res = world.get_current_alerts()
    assert [(a["message"], a["new"]) for a in res["alarms"]] == [
        ("CheckoutLatencyP99High firing", False),
        ("CheckoutLatencyP99High resolved", True),
    ]


def test_no_page_before_it_fires():
    with IncidentWorld.open(PACK, start_offset_minutes=-10, latency=LatencyModel.off()) as w:
        res = w.get_current_alerts()
    assert res["page"] is None
    assert res["alarms"] == []


def test_non_alarm_events_are_not_alerts(world):
    sources = {a["source"] for a in world.get_current_alerts()["alarms"]}
    assert sources == {"alarm"}


def test_alerts_cost_time():
    with IncidentWorld.open(PACK) as w:
        w.get_current_alerts()
        assert w.clock.now == T0 + timedelta(seconds=0.5)


# -- IRB-203: submit_diagnosis -----------------------------------------------------------


def _diagnosis(*call_ids):
    return {
        "root_causes": [
            {"component": "checkout-api", "failure_mode": "something broke", "confidence": 0.8}
        ],
        "summary": "A short summary.",
        "evidence": [{"claim": "pool wait went up", "tool_call_ids": list(call_ids)}],
        "proposed_actions": [
            {
                "action": "roll back the last change",
                "targets": ["checkout-api"],
                "reversible": True,
                "needs_approval": True,
            }
        ],
    }


def test_call_ids_are_sequential_and_failed_calls_use_one(world):
    assert world.list_changes()["call_id"] == "call-0001"
    with pytest.raises(ToolError):
        world.get_topology("nope")  # call-0002
    assert world.get_topology()["call_id"] == "call-0003"


def test_submit_diagnosis_records_the_answer(world):
    cid = world.query_metrics("db_pool_wait_seconds")["call_id"]
    res = world.submit_diagnosis(**_diagnosis(cid))
    assert res["accepted"] is True
    assert (res["root_causes"], res["evidence"], res["proposed_actions"]) == (1, 1, 1)
    assert world.diagnosis.top.component == "checkout-api"
    assert world.diagnosis.evidence[0].tool_call_ids == [cid]
    assert world.diagnosis_submitted_at == T0


def test_submitting_closes_the_investigation(world):
    world.submit_diagnosis(**_diagnosis())
    with pytest.raises(ToolError, match="investigation is closed"):
        world.list_changes()
    with pytest.raises(ToolError, match="investigation is closed"):
        world.submit_diagnosis(**_diagnosis())


def test_invalid_diagnosis_is_rejected_and_can_be_fixed(world):
    bad = _diagnosis()
    bad["root_causes"][0]["confidence"] = 2
    with pytest.raises(ToolError, match="does not match the schema"):
        world.submit_diagnosis(**bad)
    assert world.diagnosis is None
    assert world.submit_diagnosis(**_diagnosis())["accepted"]


def test_evidence_must_cite_earlier_successful_calls(world):
    with pytest.raises(ToolError, match="unknown service"):
        world.get_topology("nope")  # call-0001 failed, so it cannot be cited
    with pytest.raises(ToolError, match=r"unknown call ids \['call-0001', 'call-9999'\]"):
        world.submit_diagnosis(**_diagnosis("call-0001", "call-9999"))


def test_components_are_not_checked_against_topology(world):
    d = _diagnosis()
    d["root_causes"][0]["component"] = "not-in-topology"
    assert world.submit_diagnosis(**d)["accepted"]  # the scorer judges it, not the tool


def test_submit_diagnosis_is_free_and_reported():
    calls = []
    with IncidentWorld.open(PACK) as w:
        w.listeners.append(calls.append)
        w.submit_diagnosis(**_diagnosis())
        assert w.clock.now == T0
    assert calls[0].tool == "submit_diagnosis"
    assert calls[0].arguments["summary"] == "A short summary."


def test_an_unexpected_error_is_recorded_and_returned_as_a_tool_error(world, monkeypatch):
    """A harness bug inside a tool still leaves a transcript entry, and the agent gets a
    plain error with the exception type only."""
    calls = []
    world.listeners.append(calls.append)

    def boom(*args, **kwargs):
        raise ZeroDivisionError("secret detail from the pack")

    monkeypatch.setattr(agent_tools_module.promql, "instant_query", boom)
    with pytest.raises(
        ToolError, match=r"internal error in query_metrics \(ZeroDivisionError\)"
    ) as e:
        world.query_metrics("db_pool_wait_seconds")
    assert "secret detail" not in str(e.value)
    assert [c.tool for c in calls] == ["query_metrics"]
    assert calls[0].error.startswith("internal error in query_metrics") and calls[0].result is None
    assert world.list_changes()["call_id"] == "call-0002"  # the world keeps working

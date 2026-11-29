"""IRB-301: the adapter interface and the runner (timeout, budgets, usage, cost)."""

import asyncio
from pathlib import Path

import pytest

pytest.importorskip("duckdb")
mcp = pytest.importorskip("mcp")

from replay_bench.adapters import (
    AgentAdapter,
    AgentResult,
    Limits,
    McpEndpoint,
    Prices,
    Usage,
    run_adapter,
)
from replay_bench.adapters.runner import make_task
from replay_bench.agent_tools import IncidentWorld
from replay_bench.latency import LatencyModel
from replay_bench.mcp_server import build_server
from replay_bench.pack import load_pack, load_truth
from replay_bench.transcript import TranscriptRecorder

EXAMPLE = Path(__file__).parent.parent / "packs" / "example-checkout-latency"
PACK = load_pack(EXAMPLE)

DIAGNOSIS = {
    "summary": "orders-db connections exhausted after a deploy",
    "root_causes": [{"component": "orders-db", "failure_mode": "pool full", "confidence": 0.7}],
}


def _run(adapter, limits=None, prices=None, latency=None, record=True):
    async def main():
        with IncidentWorld.open(PACK, latency=latency or LatencyModel.off()) as world:
            recorder = TranscriptRecorder().attach(world) if record else None
            endpoint = McpEndpoint(server=build_server(world))
            task = make_task(world, "run-1", limits or Limits(wall_seconds=10))
            out = await run_adapter(adapter, world, endpoint, task, recorder, prices)
            return out, world, recorder, task

    return asyncio.run(main())


class Scripted(AgentAdapter):
    """Calls the given tools over MCP, then optionally submits a diagnosis."""

    name = "scripted"

    def __init__(self, calls=(), submit=True, result=None, usage=()):
        self.calls, self.submit, self.result, self.usage = list(calls), submit, result, usage
        self.events = []
        self.seen_task = None
        self.replies = []

    async def start(self):
        self.events.append("start")

    async def investigate(self, task, endpoint):
        self.events.append("investigate")
        self.seen_task = task
        async with endpoint.client() as client:
            ids = []
            for name, args in self.calls:
                r = await client.call_tool(name, args)
                self.replies.append(r)
                if not r.is_error:
                    ids.append(r.structured_content["call_id"])
            if self.submit:
                d = {**DIAGNOSIS, "evidence": [{"claim": "seen", "tool_call_ids": ids[:1]}]}
                r = await client.call_tool("submit_diagnosis", d)
                self.replies.append(r)
        return self.result or AgentResult(final_text="done", usage=list(self.usage))

    async def stop(self):
        self.events.append("stop")


# -- happy path --------------------------------------------------------------------------


def test_diagnosis_through_the_tool():
    adapter = Scripted([("list_changes", {}), ("get_current_alerts", {})])
    out, world, rec, _task = _run(adapter)
    assert out.reason == "diagnosis_submitted" and out.diagnosis_source == "tool"
    assert out.tool_calls == 3 and adapter.events == ["start", "investigate", "stop"]
    assert world.diagnosis.root_causes[0].component == "orders-db"
    assert rec.ended and rec.entries[-1]["type"] == "run_end"
    assert rec.entries[-1]["reason"] == "diagnosis_submitted"


def test_task_has_only_agent_visible_fields():
    adapter = Scripted(submit=False)
    _, _, _, task = _run(adapter)
    assert set(task.incident) <= {"id", "title", "severity", "t0"}
    assert task.alert["name"] == "CheckoutLatencyP99High"
    msg = task.message()
    assert "CheckoutLatencyP99High" in msg and "submit_diagnosis" in msg
    truth = load_truth(EXAMPLE)
    for rc in truth.root_causes:
        assert rc.failure_mode not in repr(task)


def test_alert_not_yet_fired_is_not_given():
    async def main():
        with IncidentWorld.open(PACK, start_offset_minutes=-10, latency=LatencyModel.off()) as w:
            return make_task(w, "r", Limits())

    task = asyncio.run(main())
    assert task.alert is None and "No alert has fired yet" in task.message()


def test_adapter_returned_diagnosis_is_submitted_on_its_behalf():
    adapter = Scripted(submit=False, result=AgentResult(diagnosis=DIAGNOSIS))
    out, _world, rec, _ = _run(adapter)
    assert out.reason == "diagnosis_submitted" and out.diagnosis_source == "adapter"
    assert any(e["type"] == "tool_call" and e["tool"] == "submit_diagnosis" for e in rec.entries)
    assert any(e["type"] == "note" and "on its behalf" in e["text"] for e in rec.entries)


def test_invalid_adapter_diagnosis_is_reported():
    bad = {"summary": "x", "root_causes": [{"component": "a"}]}
    out, world, _, _ = _run(Scripted(submit=False, result=AgentResult(diagnosis=bad)))
    assert out.reason == "stopped" and world.diagnosis is None
    assert "adapter diagnosis rejected" in out.detail


def test_gave_up_without_diagnosis():
    out, *_ = _run(Scripted(submit=False, result=AgentResult(status="gave_up")))
    assert out.reason == "stopped" and out.detail == "agent gave_up without a diagnosis"


# -- failures ----------------------------------------------------------------------------


class Sleeper(AgentAdapter):
    def __init__(self):
        self.stopped = False

    async def investigate(self, task, endpoint):
        await asyncio.sleep(30)

    async def stop(self):
        self.stopped = True


def test_timeout_cancels_and_still_stops():
    adapter = Sleeper()
    out, _, rec, _ = _run(adapter, Limits(wall_seconds=0.2))
    assert out.reason == "timeout" and adapter.stopped
    assert rec.entries[-1]["reason"] == "timeout"


class Crasher(AgentAdapter):
    async def investigate(self, task, endpoint):
        raise RuntimeError("model API unreachable")


def test_adapter_exception_is_an_agent_error():
    out, _, rec, _ = _run(Crasher())
    assert out.reason == "agent_error" and "model API unreachable" in out.adapter_error
    assert rec.entries[-1]["reason"] == "agent_error"


def test_reported_error_status():
    out, *_ = _run(Scripted(submit=False, result=AgentResult(status="error", error="boom")))
    assert out.reason == "agent_error" and out.adapter_error == "boom"


class BadStop(Scripted):
    async def stop(self):
        raise OSError("process already gone")


def test_failing_stop_is_noted_not_fatal():
    out, _, rec, _ = _run(BadStop())
    assert out.reason == "diagnosis_submitted"
    assert any("adapter stop failed" in e.get("text", "") for e in rec.entries)


# -- budgets -----------------------------------------------------------------------------


def test_tool_budget_still_allows_the_diagnosis():
    adapter = Scripted([("list_changes", {})] * 3)
    out, world, _, _ = _run(adapter, Limits(wall_seconds=10, max_tool_calls=2))
    refused = adapter.replies[2]
    assert refused.is_error and "tool call budget (2) used up" in refused.content[0].text
    assert "submit_diagnosis is still accepted" in refused.content[0].text
    assert out.reason == "diagnosis_submitted" and world.diagnosis is not None


def test_tool_budget_without_diagnosis():
    adapter = Scripted([("list_changes", {})] * 3, submit=False)
    out, *_ = _run(adapter, Limits(wall_seconds=10, max_tool_calls=2))
    assert out.reason == "budget_exhausted" and "tool call budget" in out.detail


class Looper(AgentAdapter):
    """Ignores refusals and keeps calling tools."""

    def __init__(self):
        self.made = 0

    async def investigate(self, task, endpoint):
        async with endpoint.client() as client:
            while True:
                await client.call_tool("list_changes", {})
                self.made += 1


def test_agent_that_ignores_the_budget_is_stopped():
    adapter = Looper()
    out, *_ = _run(adapter, Limits(wall_seconds=10, max_tool_calls=2))
    assert out.reason == "budget_exhausted" and "kept calling tools" in out.detail
    assert adapter.made <= 2 + 3  # budget plus the refused calls allowed after it


def test_simulated_time_budget():
    adapter = Scripted([("list_changes", {})] * 5, submit=False)
    out, *_ = _run(adapter, Limits(wall_seconds=10, max_sim_minutes=0.01), latency=LatencyModel())
    assert out.reason == "budget_exhausted" and "simulated minutes" in out.detail


@pytest.mark.parametrize(
    "bad",
    [{"wall_seconds": 0}, {"max_tool_calls": 0}, {"max_sim_minutes": -1}, {"surprise": 1}],
)
def test_limits_validation(bad):
    with pytest.raises(ValueError):
        Limits.from_config(bad)


# -- usage and cost ----------------------------------------------------------------------

PRICES = Prices.from_config(
    {"models": {"m1": {"input_per_mtok": 3, "output_per_mtok": 15, "cache_read_per_mtok": 0.3}}}
)


def test_usage_is_recorded_and_cost_estimated():
    usage = [
        Usage(model="m1", input_tokens=1000, output_tokens=200, cache_read_tokens=10_000, turn=1),
        Usage(model="m1", input_tokens=2000, output_tokens=100, turn=2),
    ]
    out, _, rec, _ = _run(Scripted(usage=usage), prices=PRICES)
    assert out.usage.input_tokens == 3000 and out.usage.model == "m1"
    # (3000*3 + 300*15 + 10000*0.3) / 1e6
    assert out.cost_usd == pytest.approx(0.0165)
    entries = [e for e in rec.entries if e["type"] == "usage"]
    assert [e["turn"] for e in entries] == [1, 2] and entries[0]["cost_usd"] == pytest.approx(0.009)
    assert rec.entries[-1]["type"] == "run_end"


def test_reported_cost_wins_and_unknown_model_is_none():
    out, *_ = _run(
        Scripted(usage=[Usage(model="m1", input_tokens=10, cost_usd=0.5)]), prices=PRICES
    )
    assert out.cost_usd == 0.5
    out, *_ = _run(Scripted(usage=[Usage(model="other", input_tokens=10)]), prices=PRICES)
    assert out.cost_usd is None


@pytest.mark.parametrize(
    "bad",
    [
        {"models": {"m": {"input_per_mtok": 1}}},
        {"models": {"m": {"input_per_mtok": 1, "output_per_mtok": -1}}},
        {"currency": "EUR"},
    ],
)
def test_prices_validation(bad):
    with pytest.raises(ValueError):
        Prices.from_config(bad)


# -- interface ---------------------------------------------------------------------------


def test_endpoint_needs_exactly_one_target():
    with pytest.raises(ValueError):
        McpEndpoint()
    with pytest.raises(ValueError):
        McpEndpoint(url="http://x/mcp", server=object())


def test_describe_and_result_validation():
    d = Scripted().describe()
    assert d == {"name": "scripted", "version": "0", "api": "0"}
    with pytest.raises(ValueError):
        AgentResult(status="timeout")  # the runner decides timeouts


def test_no_recorder_needed():
    out, *_ = _run(Scripted(), record=False)
    assert out.reason == "diagnosis_submitted"


class Spender(AgentAdapter):
    """Pays for two turns, then hangs (or crashes) before returning a result."""

    def __init__(self, crash=False, broken_report=False):
        self.crash, self.broken_report = crash, broken_report
        self.spent = []

    async def investigate(self, task, endpoint):
        self.spent += [Usage(model="m1", input_tokens=1000, turn=1)]
        self.spent += [Usage(model="m1", input_tokens=1000, turn=2)]
        if self.crash:
            raise RuntimeError("connection reset")
        await asyncio.sleep(30)

    def usage_so_far(self):
        if self.broken_report:
            raise ValueError("lost track")
        return self.spent


@pytest.mark.parametrize("crash, reason", [(False, "timeout"), (True, "agent_error")])
def test_usage_before_a_cut_off_still_counts(crash, reason):
    out, _, rec, _ = _run(Spender(crash), Limits(wall_seconds=0.2), prices=PRICES)
    assert out.reason == reason
    assert out.usage.input_tokens == 2000 and out.cost_usd == pytest.approx(0.006)
    assert [e["turn"] for e in rec.entries if e["type"] == "usage"] == [1, 2]
    assert any("usage up to the cut-off" in e.get("text", "") for e in rec.entries)


def test_failing_usage_report_is_noted_not_fatal():
    out, _, rec, _ = _run(Spender(broken_report=True), Limits(wall_seconds=0.2))
    assert out.reason == "timeout" and out.usage.input_tokens == 0
    assert any("usage_so_far failed" in e.get("text", "") for e in rec.entries)


def test_default_adapter_reports_no_partial_usage():
    out, *_ = _run(Sleeper(), Limits(wall_seconds=0.2))
    assert out.usage.input_tokens == 0 and out.cost_usd is None


def test_cheap_turns_are_summed_before_rounding():
    # 0.3 USD per million cache-read tokens: one token is 3e-7, which rounds to 0 at 6 places.
    usage = [Usage(model="m1", cache_read_tokens=1, turn=i) for i in range(1, 101)]
    out, _, rec, _ = _run(Scripted(usage=usage), prices=PRICES)
    assert out.cost_usd == pytest.approx(3e-5)
    entries = [e for e in rec.entries if e["type"] == "usage"]
    assert entries[0]["cost_usd"] == pytest.approx(3e-7)

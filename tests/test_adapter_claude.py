"""IRB-302: the Claude baseline adapter, driven by a fake Anthropic client (no network)."""

import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("mcp")

from replay_bench.adapters import Limits, McpEndpoint, Prices, run_adapter
from replay_bench.adapters.claude import (
    FALLBACK_BETA,
    MODEL,
    SYSTEM_PROMPT,
    ClaudeAdapter,
    ClaudeConfig,
    prompt_sha256,
)
from replay_bench.adapters.runner import make_task
from replay_bench.agent_tools import IncidentWorld
from replay_bench.latency import LatencyModel
from replay_bench.mcp_server import build_server
from replay_bench.pack import load_pack, load_truth
from replay_bench.transcript import TranscriptRecorder

EXAMPLE = Path(__file__).parent.parent / "packs" / "example-checkout-latency"
PACK = load_pack(EXAMPLE)


# -- a fake Anthropic client -------------------------------------------------------------


def text(t):
    return NS(type="text", text=t)


def use(i, name, args):
    return NS(type="tool_use", id=f"tu_{i}", name=name, input=args)


def reply(content, stop, model=MODEL, iterations=None, details=None, inp=100, out=20):
    usage = NS(
        input_tokens=inp,
        output_tokens=out,
        cache_read_input_tokens=50,
        cache_creation_input_tokens=10,
        iterations=iterations,
    )
    return NS(content=content, stop_reason=stop, model=model, usage=usage, stop_details=details)


class _Stream:
    def __init__(self, message):
        self.message = message

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get_final_message(self):
        return self.message


class FakeClaude:
    """``script`` is a list of functions: (messages) -> reply. The last one repeats."""

    def __init__(self, *script):
        self.script = list(script)
        self.requests = []
        self.closed = False
        self.beta = NS(messages=NS(stream=self._stream))

    def _stream(self, **params):
        self.requests.append(json.loads(json.dumps(params, default=_plain)))
        step = self.script[min(len(self.requests), len(self.script)) - 1]
        return _Stream(step(params["messages"]))

    async def close(self):
        self.closed = True


def _plain(o):
    return vars(o)


def call_ids(messages):
    """call_id values from every tool result so far (what a real model would cite)."""
    ids = []
    for m in messages:
        if m["role"] == "user" and isinstance(m["content"], list):
            for b in m["content"]:
                if b.get("type") == "tool_result" and not b.get("is_error"):
                    ids += re.findall(r'"call_id":\s*"([^"]+)"', b["content"])
    return ids


DIAGNOSIS = {
    "summary": "orders-db connections exhausted after a deploy",
    "root_causes": [{"component": "orders-db", "failure_mode": "pool full", "confidence": 0.7}],
}


def investigate(m):
    return reply(
        [text("Looking."), use(1, "list_changes", {}), use(2, "get_current_alerts", {})], "tool_use"
    )


def diagnose(m):
    d = {**DIAGNOSIS, "evidence": [{"claim": "deploy", "tool_call_ids": call_ids(m)[:1]}]}
    return reply([use(3, "submit_diagnosis", d)], "tool_use")


def done(m):
    return reply([text("Submitted.")], "end_turn")


def _run(client, config=None, limits=None, prices=None):
    async def main():
        with IncidentWorld.open(PACK, latency=LatencyModel.off()) as world:
            rec = TranscriptRecorder().attach(world)
            endpoint = McpEndpoint(server=build_server(world))
            task = make_task(world, "run-1", limits or Limits(wall_seconds=20))
            adapter = ClaudeAdapter(config, client=client)
            out = await run_adapter(adapter, world, endpoint, task, rec, prices)
            return out, world, rec

    return asyncio.run(main())


# -- happy path --------------------------------------------------------------------------


def test_investigates_and_submits_through_the_tool():
    client = FakeClaude(investigate, diagnose, done)
    out, world, rec = _run(client)
    assert out.reason == "diagnosis_submitted" and out.diagnosis_source == "tool"
    assert out.tool_calls == 3 and out.final_text == "Submitted."
    assert world.diagnosis.evidence[0].tool_call_ids  # cited a real call_id
    assert out.meta["turns"] == 3 and out.meta["fallback_turns"] == []
    assert out.meta["stop_reasons"] == ["tool_use", "tool_use", "end_turn"]
    tools = [e["tool"] for e in rec.entries if e["type"] == "tool_call"]
    assert tools == ["list_changes", "get_current_alerts", "submit_diagnosis"]


def test_request_shape_is_pinned():
    client = FakeClaude(investigate, diagnose, done)
    _run(client)
    r = client.requests[0]
    assert r["model"] == MODEL and r["output_config"] == {"effort": "medium"}
    assert r["max_tokens"] == 16000 and r["cache_control"] == {"type": "ephemeral"}
    assert r["fallbacks"] == "default" and r["betas"] == [FALLBACK_BETA]
    assert "temperature" not in r and "tool_choice" not in r and "thinking" not in r
    assert r["system"][0]["text"] == SYSTEM_PROMPT
    names = [t["name"] for t in r["tools"]]
    assert names == sorted(names) and "submit_diagnosis" in names
    assert all("input_schema" in t for t in r["tools"])
    assert "CheckoutLatencyP99High" in r["messages"][0]["content"]


def test_all_tool_results_go_back_in_one_message():
    client = FakeClaude(investigate, diagnose, done)
    _run(client)
    msgs = client.requests[1]["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    results = msgs[2]["content"]
    assert [b["tool_use_id"] for b in results] == ["tu_1", "tu_2"]
    assert all(b["type"] == "tool_result" and "is_error" not in b for b in results)
    assert msgs[1]["content"][0]["type"] == "text"  # the full assistant turn is echoed


def test_usage_per_turn_and_cost():
    prices = Prices.from_config(
        {
            "models": {
                MODEL: {
                    "input_per_mtok": 5,
                    "output_per_mtok": 25,
                    "cache_read_per_mtok": 0.5,
                    "cache_write_per_mtok": 6.25,
                }
            }
        }
    )
    out, _, rec = _run(FakeClaude(investigate, diagnose, done), prices=prices)
    assert out.usage.input_tokens == 300 and out.usage.cache_read_tokens == 150
    assert out.usage.cache_write_tokens == 30 and out.usage.model == MODEL
    # 3 turns of (100*5 + 20*25 + 50*0.5 + 10*6.25) / 1e6
    assert out.cost_usd == pytest.approx(3 * 0.0010875, abs=1e-5)  # rounded per turn
    assert [e["turn"] for e in rec.entries if e["type"] == "usage"] == [1, 2, 3]


# -- tool errors -------------------------------------------------------------------------


def test_tool_errors_are_relayed_as_errors():
    def bad(m):
        return reply(
            [use(1, "query_metrics", {"query": "rate(("}), use(2, "list_changes", "x")], "tool_use"
        )

    client = FakeClaude(bad, done)
    out, *_ = _run(client)
    results = client.requests[1]["messages"][2]["content"]
    assert results[0]["is_error"] is True
    assert results[1]["is_error"] is True and "JSON object" in results[1]["content"]
    assert out.meta["tool_calls"] == 1  # the non-object input never reached the server
    assert out.reason == "stopped" and out.detail == "agent finished without a diagnosis"


# -- stop reasons ------------------------------------------------------------------------


def test_refusal_gives_up_and_is_recorded():
    details = NS(category="cyber", explanation="declined")
    out, *_ = _run(FakeClaude(lambda m: reply([], "refusal", details=details)))
    assert out.reason == "stopped" and "gave_up" in out.detail
    assert out.meta["refusal"] == {"category": "cyber", "explanation": "declined"}


def test_max_tokens_does_not_run_cut_off_calls():
    cut = reply([use(1, "list_changes", {})], "max_tokens")
    client = FakeClaude(lambda m: cut, diagnose, done)
    out, *_ = _run(client)
    second = client.requests[1]["messages"][-1]["content"]
    assert second[0]["is_error"] and "cut off" in second[0]["content"]
    assert second[1]["type"] == "text"
    assert out.reason == "diagnosis_submitted"
    assert out.tool_calls == 1  # only submit_diagnosis ran


def test_max_tokens_streak_is_an_error():
    out, *_ = _run(FakeClaude(lambda m: reply([text("…")], "max_tokens")))
    assert out.reason == "agent_error" and "max_tokens 3 turns" in out.adapter_error


def test_turn_limit():
    loop = lambda m: reply([use(len(m), "list_changes", {})], "tool_use")
    out, *_ = _run(FakeClaude(loop), ClaudeConfig(max_turns=2))
    assert out.reason == "stopped" and out.meta["turn_limit"] is True
    assert out.meta["turns"] == 2


def test_runner_budget_stops_a_looping_model():
    loop = lambda m: reply([use(len(m), "list_changes", {})], "tool_use")
    out, _, rec = _run(FakeClaude(loop), limits=Limits(wall_seconds=20, max_tool_calls=3))
    assert out.reason == "budget_exhausted"
    # The cancelled run's turns still count (100 input tokens each).
    turns = [e for e in rec.entries if e["type"] == "usage"]
    assert turns and out.usage.input_tokens == 100 * len(turns)


# -- fallbacks ---------------------------------------------------------------------------


def test_fallback_turn_is_flagged_and_echoed_correctly():
    content = [
        NS(type="thinking", thinking="", signature="s"),
        use(1, "list_changes", {}),
        NS(type="fallback", **{"from": {"model": MODEL}, "to": {"model": "other"}}),
        text("Continuing."),
        use(2, "get_current_alerts", {}),
    ]
    first = reply(
        content,
        "tool_use",
        model="other",
        iterations=[NS(type="message"), NS(type="fallback_message")],
    )
    client = FakeClaude(lambda m: first, diagnose, done)
    out, *_ = _run(client)
    assert out.meta["fallback_turns"] == [{"turn": 1, "served_by": "other"}]
    echoed = client.requests[1]["messages"][1]["content"]
    assert [b["type"] for b in echoed] == ["fallback", "text", "tool_use"]
    results = client.requests[1]["messages"][2]["content"]
    assert [b["tool_use_id"] for b in results] == ["tu_2"]  # pre-fallback call not run
    assert out.usage.model == f"{MODEL}, other"


def test_fallbacks_off():
    client = FakeClaude(done)
    _run(client, ClaudeConfig(fallbacks=None, prompt_cache=False, effort="high"))
    r = client.requests[0]
    assert "fallbacks" not in r and "betas" not in r and "cache_control" not in r
    assert r["output_config"] == {"effort": "high"}


# -- config, describe, client lifecycle --------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [{"effort": "turbo"}, {"max_turns": 0}, {"fallbacks": "claude-x"}, {"temperature": 0}],
)
def test_config_validation(bad):
    with pytest.raises(ValueError):
        ClaudeConfig.from_config(bad)


def test_describe_pins_the_run():
    d = ClaudeAdapter(ClaudeConfig(effort="high")).describe()
    assert d["model"] == MODEL and d["effort"] == "high" and d["api"] == "0"
    assert d["prompt_sha256"] == prompt_sha256() and len(d["prompt_sha256"]) == 64
    assert d["deterministic"] is False and d["temperature"] is None
    assert not any("key" in k.lower() for k in d)


def test_start_creates_and_stop_closes_its_own_client(monkeypatch):
    anthropic = pytest.importorskip("anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-not-a-key")
    adapter = ClaudeAdapter()

    async def main():
        await adapter.start()
        assert isinstance(adapter._client, anthropic.AsyncAnthropic)
        await adapter.stop()
        assert adapter._client is None

    asyncio.run(main())


def test_injected_client_is_not_closed():
    client = FakeClaude(done)
    _run(client)
    assert client.closed is False


def test_nothing_truth_only_is_sent_to_the_model():
    client = FakeClaude(investigate, diagnose, done)
    _run(client)
    sent = json.dumps(client.requests)
    truth = load_truth(EXAMPLE)
    for rc in truth.root_causes:
        assert rc.failure_mode not in sent

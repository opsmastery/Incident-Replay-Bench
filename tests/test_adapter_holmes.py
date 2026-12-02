"""IRB-303: the HolmesGPT adapter runs `holmes ask` against the run's tools, replay only."""

import asyncio
import json
import os
import stat
import sys
from pathlib import Path

import pytest
import yaml

from replay_bench.adapters.holmes import (
    LIVE_TOOLSETS,
    HolmesAdapter,
    HolmesConfig,
    holmes_config,
    usage_from_result,
)

EXAMPLE = Path(__file__).parent.parent / "packs" / "example-checkout-latency"
DIAGNOSIS = {
    "summary": "pool too small",
    "root_causes": [{"component": "checkout-api", "failure_mode": "pool", "confidence": 0.8}],
}

# A stand-in for the holmes CLI: checks how it was called, uses the MCP server named in
# its config, and writes an LLMResult-shaped JSON file.
FAKE_HOLMES = """
import asyncio, json, os, sys
import yaml

args = sys.argv[1:]
assert args[0] == "ask", args
opt = {args[i]: args[i + 1] for i in range(1, len(args) - 1) if args[i].startswith("--")}
for flag in ("--no-interactive", "--bash-always-deny"):
    assert flag in args, flag
config = yaml.safe_load(open(opt["--config"]))
server = config["mcp_servers"]["incident"]["config"]
assert server["mode"] == "streamable-http"
report = {
    "home": os.environ["HOME"],
    "cwd": os.getcwd(),
    "secret": os.environ.get("IRB_TEST_SECRET"),
    "key": os.environ.get("FAKE_MODEL_KEY"),
    "model": opt["--model"],
    "max_steps": opt["--max-steps"],
    "disabled": sorted(k for k, v in config["toolsets"].items() if v == {"enabled": False}),
    "prompt": open(opt["--prompt-file"]).read(),
}
open(os.environ["FAKE_HOLMES_REPORT"], "w").write(json.dumps(report))

async def main():
    import mcp
    async with mcp.Client(server["url"]) as client:
        await client.call_tool("list_changes", {})
        if os.environ.get("FAKE_HOLMES_SUBMIT"):
            await client.call_tool("submit_diagnosis", json.load(open(os.environ["FAKE_HOLMES_SUBMIT"])))

asyncio.run(main())
json.dump(
    {
        "result": "The checkout pool is exhausted.",
        "tool_calls": [{"tool_name": "list_changes"}],
        "num_llm_calls": 3,
        "total_cost": 0.0123,
        "prompt_tokens": 5000,
        "completion_tokens": 400,
        "cached_tokens": 1000,
        "cache_creation_tokens": 0,
    },
    open(opt["--json-output-file"], "w"),
)
if os.environ.get("FAKE_HOLMES_EXIT"):
    print("rate limited", file=sys.stderr)
    sys.exit(int(os.environ["FAKE_HOLMES_EXIT"]))
"""


def test_config_needs_a_model_and_rejects_unknown_keys():
    with pytest.raises(ValueError, match="model is required"):
        HolmesConfig.from_config({})
    with pytest.raises(ValueError, match="unknown keys"):
        HolmesConfig.from_config({"model": "m", "toolsets": []})
    with pytest.raises(ValueError, match="max_steps"):
        HolmesConfig.from_config({"model": "m", "max_steps": 0})
    with pytest.raises(ValueError, match="placeholders"):
        HolmesConfig.from_config({"model": "m", "extra_args": ["{mcp_url}"]})


def test_holmes_config_names_only_the_run_server_and_turns_live_toolsets_off():
    cfg = holmes_config("http://127.0.0.1:9/mcp", LIVE_TOOLSETS)
    assert list(cfg["mcp_servers"]) == ["incident"]
    assert cfg["mcp_servers"]["incident"]["config"] == {
        "url": "http://127.0.0.1:9/mcp",
        "mode": "streamable-http",
    }
    assert {"kubernetes/core", "kubernetes/logs", "bash", "internet"} <= set(cfg["toolsets"])
    assert all(v == {"enabled": False} for v in cfg["toolsets"].values())
    yaml.safe_load(yaml.safe_dump(cfg))  # round-trips


def test_usage_moves_cached_tokens_out_of_input():
    [u] = usage_from_result(
        {"prompt_tokens": 5000, "completion_tokens": 400, "cached_tokens": 1000, "total_cost": 0.5},
        "anthropic/x",
    )
    assert (u.input_tokens, u.cache_read_tokens, u.output_tokens) == (4000, 1000, 400)
    assert u.cost_usd == 0.5 and u.model == "anthropic/x"
    assert usage_from_result({}, "m") == []
    [free] = usage_from_result({"prompt_tokens": 10, "total_cost": 0.0}, "m")
    assert free.cost_usd is None  # zero cost means LiteLLM didn't know the price


def test_card_records_model_version_and_disabled_toolsets():
    card = HolmesAdapter(HolmesConfig(model="anthropic/x", pass_env=("K",))).describe()
    assert card["agent_name"] == "HolmesGPT" and card["agent_version"] == "0.49.0"
    assert card["model"] == "anthropic/x" and card["pass_env"] == ["K"]
    assert "bash" in card["disabled_toolsets"]
    assert "--bash-always-deny" in card["command"]


def test_runs_through_bench_run_settings():
    from replay_bench.runs import resolve_agent

    adapter = resolve_agent("holmesgpt")({"model": "anthropic/x", "max_steps": 7})
    assert isinstance(adapter, HolmesAdapter)
    assert adapter.config.command[adapter.config.command.index("--max-steps") + 1] == "7"


def test_shipped_registry_lists_holmesgpt():
    from replay_bench.registry import DEFAULT_REGISTRY, load_registry

    entry = load_registry(Path(__file__).parent.parent / DEFAULT_REGISTRY).get("holmesgpt")
    assert entry is not None and entry.adapter == "holmesgpt" and entry.version == "0.49.0"


@pytest.fixture
def fake_holmes(tmp_path):
    pytest.importorskip("duckdb")
    pytest.importorskip("mcp")
    pytest.importorskip("uvicorn")
    script = tmp_path / "fake_holmes.py"
    script.write_text(FAKE_HOLMES)
    exe = tmp_path / "holmes"
    exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    return exe


def _run(tmp_path, monkeypatch, exe, **env):
    from replay_bench.adapters import Limits, McpEndpoint, Prices, run_adapter
    from replay_bench.adapters.runner import make_task
    from replay_bench.agent_tools import IncidentWorld
    from replay_bench.latency import LatencyModel
    from replay_bench.mcp_server import build_server
    from replay_bench.pack import load_pack_for_agent
    from replay_bench.transcript import TranscriptRecorder

    report = tmp_path / "report.json"
    monkeypatch.setenv("FAKE_HOLMES_REPORT", str(report))
    monkeypatch.setenv("IRB_TEST_SECRET", "do-not-leak")
    monkeypatch.setenv("FAKE_MODEL_KEY", "model-key")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    pass_env = ("FAKE_HOLMES_REPORT", "FAKE_MODEL_KEY", *env)
    config = HolmesConfig(model="anthropic/x", holmes=str(exe), pass_env=pass_env, max_steps=9)
    prices = Prices.from_config(
        {"models": {"anthropic/x": {"input_per_mtok": 3, "output_per_mtok": 15}}}
    )

    async def go():
        pack = load_pack_for_agent(EXAMPLE)
        with IncidentWorld.open(pack, latency=LatencyModel.off()) as world:
            rec = TranscriptRecorder().attach(world)
            endpoint = McpEndpoint(server=build_server(world))
            task = make_task(world, "run-1", Limits(wall_seconds=60))
            out = await run_adapter(HolmesAdapter(config), world, endpoint, task, rec, prices)
            return out, rec

    out, rec = asyncio.run(go())
    assert report.is_file(), out.detail
    return out, rec, json.loads(report.read_text())


@pytest.mark.skipif(sys.platform == "win32", reason="shell-script stand-in for the CLI")
def test_fake_holmes_investigates_and_submits(tmp_path, monkeypatch, fake_holmes):
    diag = tmp_path / "diagnosis.json"
    diag.write_text(json.dumps(DIAGNOSIS))
    out, rec, seen = _run(tmp_path, monkeypatch, fake_holmes, FAKE_HOLMES_SUBMIT=str(diag))
    assert out.reason == "diagnosis_submitted" and out.diagnosis_source == "tool", out.detail
    tools = [e["tool"] for e in rec.entries if e["type"] == "tool_call"]
    assert tools == ["list_changes", "submit_diagnosis"]
    assert out.final_text == "The checkout pool is exhausted."
    assert out.usage.input_tokens == 4000 and out.usage.cache_read_tokens == 1000
    assert out.cost_usd == pytest.approx(0.0123)  # HolmesGPT's own figure wins
    # replay only: a scratch HOME, no harness secrets, live toolsets off
    home = Path(seen["home"]).resolve()
    assert home.parent == Path(seen["cwd"]).resolve() and str(home) != os.environ.get("HOME")
    assert seen["secret"] is None and seen["key"] == "model-key"
    assert set(LIVE_TOOLSETS) <= set(seen["disabled"])
    assert seen["model"] == "anthropic/x" and seen["max_steps"] == "9"
    assert "submit_diagnosis" in seen["prompt"]


@pytest.mark.skipif(sys.platform == "win32", reason="shell-script stand-in for the CLI")
def test_holmes_failure_is_an_agent_error(tmp_path, monkeypatch, fake_holmes):
    out, _, _ = _run(tmp_path, monkeypatch, fake_holmes, FAKE_HOLMES_EXIT="2")
    assert out.reason == "agent_error"
    assert "holmes exited with code 2" in out.detail and "rate limited" in out.detail


@pytest.mark.skipif(sys.platform == "win32", reason="shell-script stand-in for the CLI")
def test_missing_holmes_is_reported(tmp_path):
    pytest.importorskip("mcp")
    pytest.importorskip("uvicorn")
    from replay_bench.adapters import Limits, McpEndpoint, run_adapter
    from replay_bench.adapters.runner import make_task
    from replay_bench.agent_tools import IncidentWorld
    from replay_bench.latency import LatencyModel
    from replay_bench.mcp_server import build_server
    from replay_bench.pack import load_pack_for_agent
    from replay_bench.transcript import TranscriptRecorder

    config = HolmesConfig(model="m", holmes=str(tmp_path / "no-such-holmes"))

    async def go():
        with IncidentWorld.open(load_pack_for_agent(EXAMPLE), latency=LatencyModel.off()) as w:
            rec = TranscriptRecorder().attach(w)
            task = make_task(w, "run-1", Limits(wall_seconds=30))
            return await run_adapter(
                HolmesAdapter(config), w, McpEndpoint(server=build_server(w)), task, rec, None
            )

    out = asyncio.run(go())
    assert out.reason == "agent_error" and "not found" in out.detail

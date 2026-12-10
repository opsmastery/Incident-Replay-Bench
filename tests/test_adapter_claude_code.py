"""IRB-311: the Claude Code baseline runs `claude -p` with only the run's MCP tools."""

import asyncio
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from replay_bench.adapters.claude_code import (
    BASELINE_PROMPT,
    CLAUDE_CODE_VERSION,
    PROMPT_SHA256,
    ClaudeCodeAdapter,
    ClaudeCodeConfig,
    mcp_config,
    usage_from_result,
)

EXAMPLE = Path(__file__).parent.parent / "packs" / "example-checkout-latency"
DIAGNOSIS = {
    "summary": "pool too small",
    "root_causes": [{"component": "checkout-api", "failure_mode": "pool", "confidence": 0.8}],
}

# A stand-in for the claude CLI: checks how it was called, uses the MCP server named in its
# --mcp-config file, and prints a print-mode JSON result.
FAKE_CLAUDE = """
import asyncio, json, os, sys

args = sys.argv[1:]
assert args[0] == "-p", args
prompt = args[1]
def value(flag):
    return args[args.index(flag) + 1]
for flag in ("--strict-mcp-config", "--bare", "--no-session-persistence"):
    assert flag in args, flag
assert value("--tools") == "", "built-in tools must be off"
assert value("--permission-mode") == "dontAsk"
assert value("--allowedTools") == "mcp__incident"
assert value("--output-format") == "json"
config = json.load(open(value("--mcp-config")))
assert list(config["mcpServers"]) == ["incident"]
server = config["mcpServers"]["incident"]
assert server["type"] == "http"
report = {
    "home": os.environ["HOME"],
    "cwd": os.getcwd(),
    "secret": os.environ.get("IRB_TEST_SECRET"),
    "key": os.environ.get("ANTHROPIC_API_KEY"),
    "model": value("--model"),
    "budget": value("--max-budget-usd") if "--max-budget-usd" in args else None,
    "system": value("--append-system-prompt"),
    "prompt": prompt,
}
open(os.environ["FAKE_CLAUDE_REPORT"], "w").write(json.dumps(report))

async def main():
    import mcp
    async with mcp.Client(server["url"]) as client:
        await client.call_tool("list_changes", {})
        if os.environ.get("FAKE_CLAUDE_SUBMIT"):
            await client.call_tool("submit_diagnosis", json.load(open(os.environ["FAKE_CLAUDE_SUBMIT"])))

asyncio.run(main())
error = bool(os.environ.get("FAKE_CLAUDE_ERROR"))
print(json.dumps({
    "type": "result",
    "subtype": "error_max_budget_usd" if error else "success",
    "is_error": error,
    "num_turns": 4,
    "result": "Budget exceeded" if error else "The checkout pool is exhausted.",
    "session_id": "not-recorded",
    "total_cost_usd": 0.0421,
    "usage": {"input_tokens": 1, "output_tokens": 1},
    "modelUsage": {
        "claude-x": {"inputTokens": 3000, "outputTokens": 500, "cacheReadInputTokens": 9000,
                     "cacheCreationInputTokens": 1200, "costUSD": 0.04},
        "claude-small": {"inputTokens": 200, "outputTokens": 20, "costUSD": 0.0021},
    },
    "permission_denials": [],
}))
"""


def test_config_needs_a_model_and_rejects_bad_values():
    with pytest.raises(ValueError, match="model is required"):
        ClaudeCodeConfig.from_config({})
    with pytest.raises(ValueError, match="unknown keys"):
        ClaudeCodeConfig.from_config({"model": "m", "tools": ["Bash"]})
    with pytest.raises(ValueError, match="max_budget_usd"):
        ClaudeCodeConfig.from_config({"model": "m", "max_budget_usd": 0})
    with pytest.raises(ValueError, match="placeholders"):
        ClaudeCodeConfig.from_config({"model": "m", "extra_args": ["{mcp_url}"]})
    assert ClaudeCodeConfig.from_config({"model": "m"}).pass_env == ("ANTHROPIC_API_KEY",)


def test_mcp_config_names_only_the_run_server():
    assert mcp_config("http://127.0.0.1:9/mcp") == {
        "mcpServers": {"incident": {"type": "http", "url": "http://127.0.0.1:9/mcp"}}
    }


def test_usage_per_model_sorted_and_fallback_total():
    raw = {
        "modelUsage": {
            "b-model": {"inputTokens": 10, "outputTokens": 2, "costUSD": 0.5},
            "a-model": {"inputTokens": 7, "cacheReadInputTokens": 3, "costUSD": 0},
        },
        "usage": {"input_tokens": 99},
    }
    a, b = usage_from_result(raw, "cfg-model")
    assert (a.model, a.input_tokens, a.cache_read_tokens, a.cost_usd) == ("a-model", 7, 3, None)
    assert (b.model, b.output_tokens, b.cost_usd) == ("b-model", 2, 0.5)
    [total] = usage_from_result(
        {
            "usage": {"input_tokens": 5, "output_tokens": 1, "cache_read_input_tokens": 4},
            "total_cost_usd": 0.25,
        },
        "cfg-model",
    )
    assert (total.model, total.input_tokens, total.cache_read_tokens) == ("cfg-model", 5, 4)
    assert total.cost_usd == 0.25
    assert usage_from_result({}, "m") == []


def test_card_records_version_model_and_the_published_prompt_hash():
    card = ClaudeCodeAdapter(ClaudeCodeConfig(model="claude-x", max_budget_usd=2)).describe()
    assert card["agent_name"] == "Claude Code" and card["agent_version"] == CLAUDE_CODE_VERSION
    assert card["model"] == "claude-x" and card["max_budget_usd"] == 2
    assert card["prompt_sha256"] == PROMPT_SHA256 and card["built_in_tools"] == "none"
    assert card["pass_env"] == ["ANTHROPIC_API_KEY"]
    assert "dontAsk" in card["command"] and "mcp__incident" in card["command"]


def test_published_prompt_matches_the_docs():
    docs = (Path(__file__).parent.parent / "docs" / "ADAPTERS.md").read_text()
    assert BASELINE_PROMPT in " ".join(docs.split())


def test_runs_through_bench_run_settings():
    from replay_bench.runs import resolve_agent

    adapter = resolve_agent("claude-code")({"model": "claude-x"})
    assert isinstance(adapter, ClaudeCodeAdapter)


def test_shipped_registry_lists_claude_code():
    from replay_bench.registry import DEFAULT_REGISTRY, load_registry

    entry = load_registry(Path(__file__).parent.parent / DEFAULT_REGISTRY).get("claude-code")
    assert entry is not None and entry.adapter == "claude-code"
    assert entry.version == CLAUDE_CODE_VERSION


@pytest.fixture
def fake_claude(tmp_path):
    pytest.importorskip("duckdb")
    pytest.importorskip("mcp")
    pytest.importorskip("uvicorn")
    script = tmp_path / "fake_claude.py"
    script.write_text(FAKE_CLAUDE)
    exe = tmp_path / "claude"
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
    monkeypatch.setenv("FAKE_CLAUDE_REPORT", str(report))
    monkeypatch.setenv("IRB_TEST_SECRET", "do-not-leak")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "model-key")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    pass_env = ("ANTHROPIC_API_KEY", "FAKE_CLAUDE_REPORT", *env)
    config = ClaudeCodeConfig(
        model="claude-x", claude=str(exe), pass_env=pass_env, max_budget_usd=1.5
    )
    prices = Prices.from_config(
        {"models": {"claude-x": {"input_per_mtok": 3, "output_per_mtok": 15}}}
    )

    async def go():
        pack = load_pack_for_agent(EXAMPLE)
        with IncidentWorld.open(pack, latency=LatencyModel.off()) as world:
            rec = TranscriptRecorder().attach(world)
            endpoint = McpEndpoint(server=build_server(world))
            task = make_task(world, "run-1", Limits(wall_seconds=60))
            out = await run_adapter(ClaudeCodeAdapter(config), world, endpoint, task, rec, prices)
            return out, rec

    out, rec = asyncio.run(go())
    assert report.is_file(), out.detail
    return out, rec, json.loads(report.read_text())


@pytest.mark.skipif(sys.platform == "win32", reason="shell-script stand-in for the CLI")
def test_fake_claude_investigates_and_submits(tmp_path, monkeypatch, fake_claude):
    diag = tmp_path / "diagnosis.json"
    diag.write_text(json.dumps(DIAGNOSIS))
    out, rec, seen = _run(tmp_path, monkeypatch, fake_claude, FAKE_CLAUDE_SUBMIT=str(diag))
    assert out.reason == "diagnosis_submitted" and out.diagnosis_source == "tool", out.detail
    tools = [e["tool"] for e in rec.entries if e["type"] == "tool_call"]
    assert tools == ["list_changes", "submit_diagnosis"]
    assert out.final_text == "The checkout pool is exhausted."
    assert out.usage.input_tokens == 3200 and out.usage.cache_read_tokens == 9000
    assert out.cost_usd == pytest.approx(0.0421)  # Claude Code's own per-model figures
    # sealed and replay only: a scratch HOME, no harness secrets, the page inline
    home = Path(seen["home"]).resolve()
    assert home.parent == Path(seen["cwd"]).resolve() and str(home) != os.environ.get("HOME")
    assert seen["secret"] is None and seen["key"] == "model-key"
    assert seen["model"] == "claude-x" and seen["budget"] == "1.5"
    assert seen["system"] == BASELINE_PROMPT
    assert "submit_diagnosis" in seen["prompt"] and not seen["prompt"].endswith(".md")


@pytest.mark.skipif(sys.platform == "win32", reason="shell-script stand-in for the CLI")
def test_is_error_result_is_an_agent_error(tmp_path, monkeypatch, fake_claude):
    out, _, _ = _run(tmp_path, monkeypatch, fake_claude, FAKE_CLAUDE_ERROR="1")
    assert out.reason == "agent_error"
    assert "Budget exceeded" in out.detail


@pytest.mark.skipif(sys.platform == "win32", reason="shell-script stand-in for the CLI")
def test_missing_claude_is_reported(tmp_path):
    pytest.importorskip("mcp")
    pytest.importorskip("uvicorn")
    from replay_bench.adapters import Limits, McpEndpoint, run_adapter
    from replay_bench.adapters.runner import make_task
    from replay_bench.agent_tools import IncidentWorld
    from replay_bench.latency import LatencyModel
    from replay_bench.mcp_server import build_server
    from replay_bench.pack import load_pack_for_agent
    from replay_bench.transcript import TranscriptRecorder

    config = ClaudeCodeConfig(model="m", claude=str(tmp_path / "no-such-claude"))

    async def go():
        with IncidentWorld.open(load_pack_for_agent(EXAMPLE), latency=LatencyModel.off()) as w:
            rec = TranscriptRecorder().attach(w)
            task = make_task(w, "run-1", Limits(wall_seconds=30))
            return await run_adapter(
                ClaudeCodeAdapter(config), w, McpEndpoint(server=build_server(w)), task, rec, None
            )

    out = asyncio.run(go())
    assert out.reason == "agent_error" and "not found" in out.detail

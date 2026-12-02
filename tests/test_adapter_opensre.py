"""IRB-309: the OpenSRE adapter runs `opensre ask` headless against the run's tools."""

import asyncio
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from replay_bench.adapters.opensre import (
    INSTRUCTION,
    OpenSreAdapter,
    OpenSreConfig,
    bridged_name,
    mcp_instances,
)

EXAMPLE = Path(__file__).parent.parent / "packs" / "example-checkout-latency"
DIAGNOSIS = {
    "summary": "pool too small",
    "root_causes": [{"component": "checkout-api", "failure_mode": "pool", "confidence": 0.8}],
}

# A stand-in for the opensre CLI: checks its flags and environment, uses only the tools it
# was allowed through the MCP server named in MCP_INSTANCES, and prints the headless JSON.
FAKE_OPENSRE = """
import asyncio, json, os, sys

args = sys.argv[1:]
assert args[:4] == ["--json", "ask", "--ephemeral", "-i"], args
prompt = open(args[4]).read()
allowed = [args[i + 1] for i, a in enumerate(args) if a == "--allowed-tool"]
[server] = json.loads(os.environ["MCP_INSTANCES"])
report = {
    "home": os.environ["HOME"],
    "opensre_home": os.environ["OPENSRE_HOME"],
    "home_files": os.listdir(os.environ["OPENSRE_HOME"]),
    "provider": os.environ.get("LLM_PROVIDER"),
    "model": os.environ.get("ANTHROPIC_REASONING_MODEL"),
    "secret": os.environ.get("IRB_TEST_SECRET"),
    "key": os.environ.get("FAKE_MODEL_KEY"),
    "allowed": allowed,
    "instruction": args[5],
    "prompt": prompt,
    "server": server,
}
open(os.environ["FAKE_OPENSRE_REPORT"], "w").write(json.dumps(report))

async def main():
    import mcp
    async with mcp.Client(server["config"]["url"]) as client:
        for tool, arguments in (("list_changes", {}), ("submit_diagnosis", None)):
            if arguments is None:
                if not os.environ.get("FAKE_OPENSRE_SUBMIT"):
                    continue
                arguments = json.load(open(os.environ["FAKE_OPENSRE_SUBMIT"]))
            assert "mcp__incident__" + tool in allowed, tool
            await client.call_tool(tool, arguments)

asyncio.run(main())
if os.environ.get("FAKE_OPENSRE_DENY"):
    print(json.dumps({"status": "denied", "response": "", "denied_tools": ["mcp__x__restart"],
                      "error": None, "session_id": None, "questions": []}))
    sys.exit(3)
print(json.dumps({"status": "completed", "response": "Checkout pool exhausted.",
                  "session_id": None, "questions": [], "denied_tools": [], "error": None}))
"""


def test_config_needs_a_provider_and_keeps_replay_only_settings():
    with pytest.raises(ValueError, match="provider is required"):
        OpenSreConfig.from_config({})
    with pytest.raises(ValueError, match="unknown keys"):
        OpenSreConfig.from_config({"provider": "anthropic", "bypass": True})
    for name in ("OPENSRE_HOME", "MCP_INSTANCES", "KUBECONFIG", "OPENSRE_ALLOW_NETWORK", "HOME"):
        with pytest.raises(ValueError, match="replay only"):
            OpenSreConfig.from_config({"provider": "anthropic", "settings": {name: "x"}})
    with pytest.raises(ValueError, match="replay only"):
        OpenSreConfig.from_config({"provider": "anthropic", "pass_env": ["OPENSRE_ACCOUNT_TOKEN"]})
    with pytest.raises(ValueError, match="not an environment variable"):
        OpenSreConfig.from_config({"provider": "anthropic", "settings": {"bad name": "x"}})


def test_mcp_instances_names_only_the_run_server():
    [inst] = mcp_instances("http://127.0.0.1:9/mcp")
    assert inst["name"] == "incident"
    assert inst["config"]["mode"] == "streamable-http" and inst["config"]["url"].endswith("/mcp")
    assert bridged_name("search_logs") == "mcp__incident__search_logs"
    assert "mcp__incident__submit_diagnosis" in INSTRUCTION


def test_card_and_bench_run_settings():
    from replay_bench.runs import resolve_agent

    adapter = resolve_agent("opensre")(
        {"provider": "anthropic", "pass_env": ["K"], "settings": {"ANTHROPIC_REASONING_MODEL": "m"}}
    )
    assert isinstance(adapter, OpenSreAdapter)
    card = adapter.describe()
    assert card["agent_name"] == "OpenSRE" and card["agent_version"] == "0.1.2026.12.2"
    assert card["provider"] == "anthropic" and card["ANTHROPIC_REASONING_MODEL"] == "m"
    assert "--dangerously-bypass-approvals" not in card["command"]


def test_shipped_registry_lists_opensre():
    from replay_bench.registry import DEFAULT_REGISTRY, load_registry

    entry = load_registry(Path(__file__).parent.parent / DEFAULT_REGISTRY).get("opensre")
    assert entry is not None and entry.adapter == "opensre" and entry.version == "0.1.2026.12.2"


@pytest.fixture
def fake_opensre(tmp_path):
    pytest.importorskip("duckdb")
    pytest.importorskip("mcp")
    pytest.importorskip("uvicorn")
    script = tmp_path / "fake_opensre.py"
    script.write_text(FAKE_OPENSRE)
    exe = tmp_path / "opensre"
    exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    return exe


def _run(tmp_path, monkeypatch, exe, **env):
    from replay_bench.adapters import Limits, McpEndpoint, run_adapter
    from replay_bench.adapters.runner import make_task
    from replay_bench.agent_tools import IncidentWorld
    from replay_bench.latency import LatencyModel
    from replay_bench.mcp_server import build_server
    from replay_bench.pack import load_pack_for_agent
    from replay_bench.transcript import TranscriptRecorder

    report = tmp_path / "report.json"
    monkeypatch.setenv("FAKE_OPENSRE_REPORT", str(report))
    monkeypatch.setenv("IRB_TEST_SECRET", "do-not-leak")
    monkeypatch.setenv("FAKE_MODEL_KEY", "model-key")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    config = OpenSreConfig(
        provider="anthropic",
        opensre=str(exe),
        pass_env=("FAKE_OPENSRE_REPORT", "FAKE_MODEL_KEY", *env),
        settings={"ANTHROPIC_REASONING_MODEL": "claude-x"},
    )

    async def go():
        with IncidentWorld.open(load_pack_for_agent(EXAMPLE), latency=LatencyModel.off()) as w:
            rec = TranscriptRecorder().attach(w)
            task = make_task(w, "run-1", Limits(wall_seconds=60))
            endpoint = McpEndpoint(server=build_server(w))
            out = await run_adapter(OpenSreAdapter(config), w, endpoint, task, rec, None)
            return out, rec

    out, rec = asyncio.run(go())
    assert report.is_file(), out.detail
    return out, rec, json.loads(report.read_text())


@pytest.mark.skipif(sys.platform == "win32", reason="shell-script stand-in for the CLI")
def test_fake_opensre_investigates_and_submits(tmp_path, monkeypatch, fake_opensre):
    diag = tmp_path / "diagnosis.json"
    diag.write_text(json.dumps(DIAGNOSIS))
    out, rec, seen = _run(tmp_path, monkeypatch, fake_opensre, FAKE_OPENSRE_SUBMIT=str(diag))
    assert out.reason == "diagnosis_submitted" and out.diagnosis_source == "tool", out.detail
    tools = [e["tool"] for e in rec.entries if e["type"] == "tool_call"]
    assert tools == ["list_changes", "submit_diagnosis"]
    assert out.final_text == "Checkout pool exhausted."
    assert out.cost_usd is None  # OpenSRE reports no usage headless
    # replay only: empty OpenSRE home, scratch HOME, no harness secrets, only run tools allowed
    assert seen["home_files"] == [] and str(Path(seen["home"]).resolve()) != os.environ.get("HOME")
    assert Path(seen["opensre_home"]).parent == Path(seen["home"])
    assert seen["secret"] is None and seen["key"] == "model-key"
    assert seen["provider"] == "anthropic" and seen["model"] == "claude-x"
    assert all(t.startswith("mcp__incident__") for t in seen["allowed"])
    assert "mcp__incident__submit_diagnosis" in seen["allowed"]
    assert "submit_diagnosis" in seen["prompt"] and seen["instruction"] == INSTRUCTION


@pytest.mark.skipif(sys.platform == "win32", reason="shell-script stand-in for the CLI")
def test_denied_tool_is_an_agent_error(tmp_path, monkeypatch, fake_opensre):
    out, _, _ = _run(tmp_path, monkeypatch, fake_opensre, FAKE_OPENSRE_DENY="1")
    assert out.reason == "agent_error"
    assert "approval was denied" in out.detail and "mcp__x__restart" in out.detail

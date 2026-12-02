"""IRB-308: the Aurora adapter starts an RCA through Aurora's MCP server and waits for it."""

import asyncio
import json
import socket
from pathlib import Path
from typing import Any

import pytest

from replay_bench.adapters.aurora import AuroraAdapter, AuroraConfig, issue_description

EXAMPLE = Path(__file__).parent.parent / "packs" / "example-checkout-latency"
DIAGNOSIS = {
    "summary": "pool too small",
    "root_causes": [{"component": "checkout-api", "failure_mode": "pool", "confidence": 0.8}],
}


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _config(**kw):
    base = {"no_live_connectors": True, "public_host": "127.0.0.1", "poll_seconds": 0.05}
    return AuroraConfig.from_config({**base, **kw})


def test_refuses_to_run_without_the_no_live_connectors_attestation():
    with pytest.raises(ValueError, match="no_live_connectors"):
        AuroraConfig.from_config({})
    with pytest.raises(ValueError, match="unknown keys"):
        AuroraConfig.from_config({"no_live_connectors": True, "token": "x"})
    with pytest.raises(ValueError, match="serve_port"):
        AuroraConfig.from_config({"no_live_connectors": True, "serve_port": 0})


def test_card_names_the_token_variable_never_its_value(monkeypatch):
    monkeypatch.setenv("AURORA_MCP_TOKEN", "secret-token")
    card = AuroraAdapter(_config()).describe()
    assert card["agent_name"] == "Aurora" and card["agent_version"] == "v1.5.31"
    assert card["token_env"] == "AURORA_MCP_TOKEN" and card["no_live_connectors"]
    assert "secret-token" not in json.dumps(card)


def test_issue_description_points_at_the_registered_server():
    from replay_bench.adapters import AgentTask

    task = AgentTask(
        run_id="r",
        incident={"title": "Checkout slow", "severity": "high"},
        alert=None,
        started_at="2025-01-01T00:00:00Z",
    )
    text = issue_description(task, "irb-incident")
    assert "Checkout slow" in text and "'irb-incident'" in text
    assert "mcp_call_tool" in text and "submit_diagnosis" in text


def test_shipped_registry_lists_aurora():
    from replay_bench.registry import DEFAULT_REGISTRY, load_registry
    from replay_bench.runs import resolve_agent

    entry = load_registry(Path(__file__).parent.parent / DEFAULT_REGISTRY).get("aurora")
    assert entry is not None and entry.adapter == "aurora" and entry.version == "v1.5.31"
    adapter = resolve_agent("aurora")({"no_live_connectors": True})
    assert isinstance(adapter, AuroraAdapter)


def _fake_aurora(port, *, submit=True, final="complete"):
    """An in-process stand-in for Aurora's MCP server: trigger_rca starts a background
    'investigation' that uses the benchmark's MCP server over HTTP, like Aurora's agent."""
    import mcp
    from mcp.server.mcpserver import MCPServer

    server = MCPServer(name="aurora-fake")
    incidents = {}
    seen = {}

    async def investigate(incident_id):
        async with mcp.Client(f"http://127.0.0.1:{port}/mcp") as client:
            await client.call_tool("list_changes", {})
            if submit:
                await client.call_tool("submit_diagnosis", DIAGNOSIS)
        incidents[incident_id].update(
            auroraStatus=final,
            summary="Connection pool exhausted on checkout-api.",
            tokenUsage={"total": 1234},
            unfinishedReason="llm quota" if final == "error" else None,
        )

    async def trigger_rca(
        issue_description: str, title: str = "", service: str = "", severity: str = "medium"
    ) -> dict[str, Any]:
        seen.update(
            issue_description=issue_description, title=title, service=service, severity=severity
        )
        incident_id = f"inc-{len(incidents) + 1}"
        incidents[incident_id] = {"id": incident_id, "auroraStatus": "running", "summary": ""}
        seen["task"] = asyncio.ensure_future(investigate(incident_id))
        return {"incident_id": incident_id, "rca_session_id": "s-1"}

    async def get_incident(incident_id: str) -> dict[str, Any]:
        return {"incident": dict(incidents[incident_id])}

    server.add_tool(trigger_rca, name="trigger_rca", structured_output=True)
    server.add_tool(get_incident, name="get_incident", structured_output=True)
    return server, seen


def _run(config, server):
    pytest.importorskip("duckdb")
    import mcp

    from replay_bench.adapters import Limits, McpEndpoint, run_adapter
    from replay_bench.adapters.runner import make_task
    from replay_bench.agent_tools import IncidentWorld
    from replay_bench.latency import LatencyModel
    from replay_bench.mcp_server import build_server
    from replay_bench.pack import load_pack_for_agent
    from replay_bench.transcript import TranscriptRecorder

    async def go():
        with IncidentWorld.open(load_pack_for_agent(EXAMPLE), latency=LatencyModel.off()) as w:
            rec = TranscriptRecorder().attach(w)
            task = make_task(w, "run-1", Limits(wall_seconds=30))
            adapter = AuroraAdapter(config, client_factory=lambda: mcp.Client(server))
            out = await run_adapter(
                adapter, w, McpEndpoint(server=build_server(w)), task, rec, None
            )
            return out, rec

    return asyncio.run(go())


@pytest.fixture
def deps():
    pytest.importorskip("mcp")
    pytest.importorskip("uvicorn")


def test_aurora_investigates_through_the_registered_server(deps):
    port = _free_port()
    server, seen = _fake_aurora(port)
    out, rec = _run(_config(serve_port=port), server)
    assert out.reason == "diagnosis_submitted" and out.diagnosis_source == "tool", out.detail
    tools = [e["tool"] for e in rec.entries if e["type"] == "tool_call"]
    assert tools == ["list_changes", "submit_diagnosis"]
    assert out.final_text == "Connection pool exhausted on checkout-api."
    assert seen["severity"] in {"critical", "high", "medium", "low"}
    assert "irb-incident" in seen["issue_description"]
    assert out.usage.input_tokens == 0 and out.cost_usd is None  # Aurora reports no usage


def test_aurora_error_is_an_agent_error(deps):
    port = _free_port()
    server, _ = _fake_aurora(port, submit=False, final="error")
    out, _ = _run(_config(serve_port=port), server)
    assert out.reason == "agent_error" and "llm quota" in out.detail


def test_finished_without_a_diagnosis(deps):
    port = _free_port()
    server, _ = _fake_aurora(port, submit=False)
    out, _ = _run(_config(serve_port=port), server)
    assert out.reason == "stopped" and "without a diagnosis" in out.detail
    assert out.final_text == "Connection pool exhausted on checkout-api."


def test_missing_token_is_reported(deps, monkeypatch):
    pytest.importorskip("duckdb")
    monkeypatch.delenv("AURORA_MCP_TOKEN", raising=False)
    from replay_bench.adapters import Limits, McpEndpoint, run_adapter
    from replay_bench.adapters.runner import make_task
    from replay_bench.agent_tools import IncidentWorld
    from replay_bench.latency import LatencyModel
    from replay_bench.mcp_server import build_server
    from replay_bench.pack import load_pack_for_agent

    async def go():
        with IncidentWorld.open(load_pack_for_agent(EXAMPLE), latency=LatencyModel.off()) as w:
            task = make_task(w, "run-1", Limits(wall_seconds=30))
            adapter = AuroraAdapter(_config(serve_port=_free_port()))
            return await run_adapter(
                adapter, w, McpEndpoint(server=build_server(w)), task, None, None
            )

    out = asyncio.run(go())
    assert out.reason == "agent_error" and "AURORA_MCP_TOKEN" in out.detail

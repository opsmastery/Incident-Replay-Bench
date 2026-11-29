"""IRB-201: the agent-facing MCP server, exercised through a real MCP client in process."""

import asyncio
import json
from pathlib import Path

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("pyarrow")
mcp = pytest.importorskip("mcp")

from replay_bench.agent_tools import TOOL_NAMES, IncidentWorld
from replay_bench.latency import LatencyModel
from replay_bench.mcp_server import build_server
from replay_bench.pack import load_pack, load_truth

EXAMPLE = Path(__file__).parent.parent / "packs" / "example-checkout-latency"
PACK = load_pack(EXAMPLE)


def _session(fn, latency=None):
    """Run ``fn(client, world)`` against a fresh server; returns its result."""

    async def main():
        with IncidentWorld.open(PACK, latency=latency or LatencyModel.off()) as world:
            async with mcp.Client(build_server(world)) as client:
                return await fn(client, world)

    return asyncio.run(main())


def test_lists_exactly_the_agent_tools():
    async def fn(client, world):
        return await client.list_tools()

    tools = _session(fn).tools
    assert sorted(t.name for t in tools) == sorted(TOOL_NAMES)
    for t in tools:
        assert t.description and len(t.description) > 40
        assert t.input_schema["type"] == "object"


def test_tool_descriptions_do_not_mention_the_benchmark():
    async def fn(client, world):
        return await client.list_tools()

    tools = _session(fn).tools
    text = json.dumps([t.model_dump() for t in tools]).lower()
    for word in ("benchmark", "truth", "score", "replay", "pack"):
        assert word not in text
    # asking for root causes is natural for a diagnosis tool, odd anywhere else
    others = json.dumps([t.model_dump() for t in tools if t.name != "submit_diagnosis"]).lower()
    assert "root cause" not in others


def test_server_instructions_show_only_agent_visible_manifest_fields():
    async def fn(client, world):
        return client.instructions

    text = _session(fn) or ""
    assert PACK.manifest["title"] in text
    hidden = [PACK.manifest.get("difficulty"), PACK.manifest.get("novelty")]
    hidden += list(PACK.manifest.get("tags") or [])
    for value in hidden:
        if isinstance(value, str) and value not in PACK.manifest["title"]:
            assert value not in text


def test_structured_results_and_clock():
    async def fn(client, world):
        r1 = await client.call_tool("list_changes", {})
        r2 = await client.call_tool(
            "query_metrics", {"query": "db_pool_wait_seconds", "start": "now-5m"}
        )
        return r1, r2, world.clock.now

    r1, r2, now = _session(fn, latency=LatencyModel())
    assert not r1.is_error and not r2.is_error
    assert r1.structured_content["as_of"] == "2025-07-14T15:42:00Z"
    assert r2.structured_content["as_of"] == "2025-07-14T15:42:01Z"
    assert r2.structured_content["resultType"] == "matrix"
    assert not any("Revert" in c["description"] for c in r1.structured_content["changes"])
    assert now.isoformat() > "2025-07-14T15:42:01"


def test_bad_queries_are_tool_errors_not_crashes():
    async def fn(client, world):
        bad = await client.call_tool("search_logs", {"query": '{service="a"} | json'})
        good = await client.call_tool("get_topology", {})
        return bad, good

    bad, good = _session(fn)
    assert bad.is_error
    assert "not supported" in bad.content[0].text
    assert not good.is_error


def test_no_truth_in_any_mcp_result():
    truth = load_truth(EXAMPLE)
    secrets = [rc.failure_mode.lower() for rc in truth.root_causes]

    async def fn(client, world):
        calls = [
            ("query_metrics", {"query": "db_pool_wait_seconds"}),
            ("search_logs", {"query": '{service="checkout-api"}', "limit": 50}),
            ("get_traces", {"slowest_spans": True}),
            ("list_changes", {}),
            ("get_topology", {}),
            ("search_runbooks", {"query": "checkout latency pool"}),
        ]
        out = []
        for name, args in calls:
            r = await client.call_tool(name, args)
            out.append(json.dumps(r.structured_content))
        return " ".join(out).lower()

    blob = _session(fn)
    for s in secrets:
        assert s not in blob


def test_submit_diagnosis_schema_matches_the_diagnosis_schema():
    from replay_bench.schema import schema

    async def fn(client, world):
        return await client.list_tools()

    tool = next(t for t in _session(fn).tools if t.name == "submit_diagnosis")
    published = tool.input_schema
    spec = schema("diagnosis")
    assert set(published["required"]) == set(spec["required"])
    assert set(published["properties"]) == set(spec["properties"])
    defs = published.get("$defs", {})
    rc = defs["RootCause"]
    assert set(rc["required"]) == set(spec["properties"]["root_causes"]["items"]["required"])
    assert set(rc["properties"]) == set(spec["properties"]["root_causes"]["items"]["properties"])
    for name, key in (("Evidence", "evidence"), ("ProposedAction", "proposed_actions")):
        assert set(defs[name]["properties"]) == set(spec["properties"][key]["items"]["properties"])


def test_submit_diagnosis_over_mcp():
    async def fn(client, world):
        q = await client.call_tool("query_metrics", {"query": "db_pool_wait_seconds"})
        cid = q.structured_content["call_id"]
        bad = await client.call_tool(
            "submit_diagnosis",
            {
                "root_causes": [{"component": "x", "failure_mode": "y", "confidence": 5}],
                "summary": "s",
            },
        )
        good = await client.call_tool(
            "submit_diagnosis",
            {
                "root_causes": [{"component": "x", "failure_mode": "y", "confidence": 0.5}],
                "summary": "s",
                "evidence": [{"claim": "c", "tool_call_ids": [cid]}],
            },
        )
        after = await client.call_tool("get_topology", {})
        return bad, good, after, world.diagnosis

    bad, good, after, diagnosis = _session(fn)
    assert bad.is_error
    assert not good.is_error and good.structured_content["accepted"] is True
    assert after.is_error and "closed" in after.content[0].text
    assert diagnosis.evidence[0].tool_call_ids == ["call-0001"]

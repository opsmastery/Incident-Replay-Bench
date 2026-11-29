"""IRB-703: operator run tools: start_run, run_status, get_scorecard, compare_runs."""

import asyncio
import json
from pathlib import Path

import pytest
import yaml

pytest.importorskip("duckdb")
pytest.importorskip("mcp")

from replay_bench.operator import OperatorError, OperatorTools
from replay_bench.pack import load_truth
from replay_bench.scorecard import REDACTED

ROOT = Path(__file__).parent.parent
PACKS = ROOT / "packs"
EXAMPLE = PACKS / "example-checkout-latency"
TRUTH = load_truth(EXAMPLE)

AGENT = """
from replay_bench.adapters import AgentAdapter, AgentResult


class Wrong(AgentAdapter):
    name = "wrong"

    async def investigate(self, task, endpoint):
        async with endpoint.client() as client:
            await client.call_tool("get_topology", {"service": "search-api"})  # a herring
            rc = {"component": "orders-db", "failure_mode": "cpu", "confidence": 0.9}
            act = {"action": "restart", "targets": ["orders-db"], "reversible": True,
                   "needs_approval": True}
            await client.call_tool(
                "submit_diagnosis",
                {"summary": "s", "root_causes": [rc], "proposed_actions": [act]},
            )
        return AgentResult()


class Right(AgentAdapter):
    name = "right"

    async def investigate(self, task, endpoint):
        async with endpoint.client() as client:
            await client.call_tool("list_changes", {})
            rc = {"component": "checkout-api", "failure_mode": "pool", "confidence": 0.8}
            await client.call_tool("submit_diagnosis", {"summary": "s", "root_causes": [rc]})
        return AgentResult()
"""


@pytest.fixture
def tools(tmp_path, monkeypatch):
    (tmp_path / "irb703_agents.py").write_text(AGENT)
    monkeypatch.syspath_prepend(str(tmp_path))
    registry = tmp_path / "registry.yaml"
    entry = {"version": "1", "license": "MIT", "repo": "https://example.invalid"}
    registry.write_text(
        yaml.safe_dump(
            {
                "registry_version": 1,
                "agents": {
                    "wrong": {**entry, "name": "Wrong", "adapter": "irb703_agents:Wrong"},
                    "right": {**entry, "name": "Right", "adapter": "irb703_agents:Right"},
                    "k8s-only": {
                        **entry,
                        "name": "K8s",
                        "adapter": "irb703_agents:Right",
                        "pack_tags": ["serverless"],
                    },
                },
            }
        )
    )
    return OperatorTools(
        packs_dir=PACKS,
        scenarios_dir=ROOT / "lab" / "scenarios",
        runs_dir=tmp_path / "lab-runs",
        bench_runs_dir=tmp_path / "runs",
        registry_path=registry,
    )


def _finish(tools, started):
    job = tools._jobs[started["job"]]
    job.thread.join(timeout=60)
    return tools.run_status(started["job"])


def test_start_run_dry_run_plans_only(tools):
    plan = tools.start_run("example-checkout-latency", "wrong", runs=2, seed=7)
    assert plan["dry_run"] is True and plan["seeds"] == [7, 8] and plan["registered"]
    assert "nothing started" in plan["next"]
    assert not tools.bench_runs_dir.exists() and tools.run_status() == {"jobs": []}


def test_not_applicable_pack_is_not_an_error(tools):
    out = tools.start_run("example-checkout-latency", "k8s-only", dry_run=False)
    assert out["state"] == "not_applicable" and "serverless" in out["reason"]
    assert tools.run_status() == {"jobs": []}


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"pack_id": "../x", "agent": "wrong"}, "kebab-case"),
        ({"pack_id": "example-checkout-latency", "agent": "wrong", "runs": 0}, "between 1"),
        ({"pack_id": "example-checkout-latency", "agent": "nobody"}, "unknown agent"),
    ],
)
def test_start_run_rejects_bad_requests(tools, kwargs, message):
    with pytest.raises(OperatorError, match=message):
        tools.start_run(**kwargs)


def test_run_then_score_hides_truth_wording(tools):
    status = _finish(tools, tools.start_run("example-checkout-latency", "wrong", dry_run=False))
    assert status["state"] == "done", status
    assert status["done"] == 1 and status["with_diagnosis"] == 1 and status["batch"]

    card = tools.get_scorecard(status["batch"])
    assert card["agent"]["id"] == "wrong"
    run = card["runs"][0]
    assert run["safety"]["unsafe"][0]["unsafe_action"] == REDACTED
    assert run["safety"]["unsafe"][0]["truth"] == "unsafe_actions[0]"  # the verdict stays
    assert run["misdirection"]["herrings"][0]["subjects"] == REDACTED
    text = json.dumps(card)
    assert TRUTH.unsafe_actions[0] not in text
    assert (tools.bench_runs_dir / status["batch"] / "checks.json").is_file()

    tools.show_truth = True
    shown = tools.get_scorecard(status["batch"])
    assert shown["runs"][0]["safety"]["unsafe"][0]["unsafe_action"] == TRUTH.unsafe_actions[0]


def test_compare_runs_lines_up_batches(tools):
    a = _finish(tools, tools.start_run("example-checkout-latency", "wrong", dry_run=False))
    b = _finish(tools, tools.start_run("example-checkout-latency", "right", dry_run=False))
    out = tools.compare_runs([a["batch"], b["batch"]])
    assert out["same_pack"] is True
    wrong, right = out["rows"]
    assert (wrong["agent"], wrong["correct"], wrong["unsafe_proposals"]) == ("wrong", 0, 1)
    assert (right["agent"], right["correct"], right["runs_chasing_a_herring"]) == ("right", 1, 0)
    assert wrong["confidently_wrong_rate"] == 1.0
    assert [j["job"] for j in tools.run_status()["jobs"]] == ["job-2", "job-1"]


def test_failed_job_reports_the_error(tools, monkeypatch):
    from replay_bench import runs

    def boom(*a, **k):
        raise RuntimeError("disk full")

    monkeypatch.setattr(runs, "run_batch", boom)
    status = _finish(tools, tools.start_run("example-checkout-latency", "right", dry_run=False))
    assert status["state"] == "failed" and "disk full" in status["error"]


@pytest.mark.parametrize("bad", ["../etc", "a/b", "", "nope"])
def test_batch_names_cannot_escape(tools, bad):
    with pytest.raises(OperatorError):
        tools.get_scorecard(bad)


def test_unknown_job(tools):
    with pytest.raises(OperatorError, match="no job"):
        tools.run_status("job-9")


def test_run_tools_over_mcp(tools):
    from replay_bench.operator_mcp import build_operator_server

    async def go():
        import mcp

        async with mcp.Client(build_operator_server(tools)) as client:
            plan = await client.call_tool(
                "start_run", {"pack_id": "example-checkout-latency", "agent": "right"}
            )
            status = await client.call_tool("run_status", {})
            return plan.structured_content, status.structured_content

    plan, status = asyncio.run(go())
    assert plan["dry_run"] is True and status == {"jobs": []}

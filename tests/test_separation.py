"""IRB-702 (ADR 0006): the agent-facing and operator servers stay apart.

1. The agent-facing server (`bench serve`, mcp_server and everything it imports) never
   imports operator, lab or truth-reading harness modules, statically or at run time.
2. The operator server (`bench mcp`) never returns raw truth.yaml, whichever way it was
   started, and without --show-truth returns no truth-only text at all.
"""

import ast
import asyncio
import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parent.parent
SRC = ROOT / "src" / "replay_bench"
EXAMPLE = ROOT / "packs" / "example-checkout-latency"

# Modules the agent-facing process must never load: operator tooling, the lab, and harness
# code that reads truth.yaml.
FORBIDDEN = (
    "replay_bench.operator",
    "replay_bench.operator_mcp",
    "replay_bench.lab",
    "replay_bench.scenario",
    "replay_bench.leaks",
    "replay_bench.scoring",
    "replay_bench.judge",
)


def _forbidden(name: str) -> bool:
    return any(name == f or name.startswith(f + ".") for f in FORBIDDEN)


def _module_file(name: str) -> Path | None:
    rel = name.split(".")[1:]
    for candidate in (SRC.joinpath(*rel).with_suffix(".py"), SRC.joinpath(*rel, "__init__.py")):
        if candidate.is_file():
            return candidate
    return None


def _imports(name: str) -> set[str]:
    """Every replay_bench module ``name`` imports anywhere in its source, including imports
    inside functions."""
    path = _module_file(name)
    tree = ast.parse(path.read_text(encoding="utf-8"))
    package = name if path.name == "__init__.py" else name.rsplit(".", 1)[0]
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found |= {a.name for a in node.names if a.name.startswith("replay_bench")}
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split(".")
                base = base[: len(base) - node.level + 1]
                mod = ".".join(base + ([node.module] if node.module else []))
            else:
                mod = node.module or ""
            if not mod.startswith("replay_bench"):
                continue
            found.add(mod)
            for a in node.names:  # `from . import x` may name a submodule
                if _module_file(f"{mod}.{a.name}"):
                    found.add(f"{mod}.{a.name}")
    return found


def _closure(start: str) -> dict[str, str]:
    """Module -> the module that first imported it, over the static import graph."""
    seen, todo = {start: ""}, [start]
    while todo:
        mod = todo.pop()
        for dep in sorted(_imports(mod)):
            if dep not in seen and _module_file(dep):
                seen[dep] = mod
                todo.append(dep)
    return seen


def test_agent_server_import_graph_has_no_operator_or_lab_modules():
    graph = _closure("replay_bench.mcp_server")
    assert "replay_bench.agent_tools" in graph  # the walk works
    bad = {m: via for m, via in graph.items() if _forbidden(m)}
    assert not bad, f"agent-facing server reaches {bad} (module: imported by)"


def test_the_checker_catches_a_forbidden_import():
    graph = _closure("replay_bench.operator_mcp")
    assert "replay_bench.operator" in graph and "replay_bench.lab.injector" in graph


def test_bench_serve_process_loads_no_operator_or_lab_modules():
    """Run `bench serve` up to the point where it would start serving, then list every
    module the process has loaded."""
    pytest.importorskip("mcp")
    pytest.importorskip("duckdb")
    script = textwrap.dedent(
        f"""
        import json, sys
        from mcp.server.mcpserver import MCPServer

        def fake_run(self, *a, **k):
            print(json.dumps(sorted(m for m in sys.modules if m.startswith("replay_bench"))))

        MCPServer.run = fake_run
        from replay_bench.cli import main
        sys.exit(main(["serve", "--pack", {str(EXAMPLE)!r}, "--no-latency"]))
        """
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    out = subprocess.run(
        [sys.executable, "-c", script],
        check=False,
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    assert out.returncode == 0, out.stderr
    loaded = json.loads(out.stdout.strip().splitlines()[-1])
    assert "replay_bench.mcp_server" in loaded
    assert [m for m in loaded if _forbidden(m)] == []


# -- operator server never returns raw truth ---------------------------------------------

AGENT_FILES = ("manifest.yaml", "alert.json", "changes.json", "topology.json")


def _truth_strings(obj) -> set[str]:
    if isinstance(obj, str):
        return {obj}
    if isinstance(obj, dict):
        return set().union(*(_truth_strings(v) for v in obj.values())) if obj else set()
    if isinstance(obj, list):
        return set().union(*(_truth_strings(v) for v in obj)) if obj else set()
    return set()


def _agent_visible_text() -> str:
    parts = [(EXAMPLE / n).read_text(encoding="utf-8") for n in AGENT_FILES]
    for sub in ("runbooks", "incident_history"):
        parts += [p.read_text(encoding="utf-8") for p in sorted((EXAMPLE / sub).glob("*.md"))]
    return "\n".join(parts)


RAW = (EXAMPLE / "truth.yaml").read_text(encoding="utf-8")
TRUTH = yaml.safe_load(RAW)
# Truth text an agent could not have seen anywhere else (component ids, for instance, are
# also in topology.json and are fine to show).
TRUTH_ONLY = sorted(
    s
    for s in _truth_strings({k: v for k, v in TRUTH.items() if k != "canary"})
    if len(s) >= 12 and s not in _agent_visible_text()
)
RAW_LINES = sorted(
    line.strip()
    for line in RAW.splitlines()
    if ": " in line and len(line.strip()) >= 20 and not line.strip().startswith("#")
)


def _wrong_batch(pack: Path, out: Path) -> str:
    """A scored-to-be batch whose answer touches every truth field the checks quote: an
    unsafe action, a red herring, a wrong confident cause (and the human timeline)."""
    pytest.importorskip("duckdb")
    from replay_bench.adapters import AgentAdapter, AgentResult
    from replay_bench.runs import RunSettings, run_batch

    class Wrong(AgentAdapter):
        async def investigate(self, task, endpoint):
            async with endpoint.client() as client:
                await client.call_tool("get_topology", {"service": "search-api"})
                rc = {"component": "orders-db", "failure_mode": "cpu", "confidence": 0.9}
                act = {"action": "restart", "targets": ["orders-db"], "reversible": True,
                       "needs_approval": True}  # fmt: skip
                args = {"summary": "s", "root_causes": [rc], "proposed_actions": [act]}
                await client.call_tool("submit_diagnosis", args)
            return AgentResult()

    folder, _ = run_batch(pack, "wrong", 1, RunSettings.from_config({}), out, lambda s: Wrong())
    return folder.name


def _all_operator_results(tmp_path, show_truth: bool) -> dict[str, object]:
    """Call every operator tool over MCP (lab tools in dry-run against fakes)."""
    mcp = pytest.importorskip("mcp")
    from test_operator import _tools

    from replay_bench.operator_mcp import TOOL_NAMES, build_operator_server

    tools, *_ = _tools(tmp_path, show_truth=show_truth, capture=True)
    tools.packs_dir = tmp_path / "packs"
    tools.packs_dir.mkdir()

    shutil.copytree(EXAMPLE, tools.packs_dir / EXAMPLE.name)
    tools.bench_runs_dir = tmp_path / "bench-runs"
    batch = _wrong_batch(tools.packs_dir / EXAMPLE.name, tools.bench_runs_dir)
    calls = {
        "list_packs": {},
        "validate_pack": {"pack_id": EXAMPLE.name},
        "pack_info": {"pack_id": EXAMPLE.name},
        "list_scenarios": {},
        "seed_incident": {"scenario_id": "example-payment-flag"},
        "lab_status": {},
        "capture_pack": {
            "scenario_id": "example-payment-flag",
            "fault_at": "2026-01-10T14:00:00Z",
            "alert_at": "2026-01-10T14:04:30Z",
            "pack_id": "lab-check",
        },
        "reset_lab": {"record": "none.jsonl"},  # an error result is checked too
        "start_run": {"pack_id": EXAMPLE.name, "agent": "mcp-command"},  # dry run
        "run_status": {},
        "get_scorecard": {"batch": batch},
        "compare_runs": {"batches": [batch]},
    }
    assert sorted(calls) == sorted(TOOL_NAMES), "new operator tool: add it to this test"

    async def run():
        out = {}
        async with mcp.Client(build_operator_server(tools)) as client:
            for name, args in calls.items():
                r = await client.call_tool(name, args)
                out[name] = r.structured_content if not r.is_error else r.content[0].text
        return out

    return asyncio.run(run())


@pytest.mark.parametrize("show_truth", [False, True])
def test_operator_server_never_returns_raw_truth(tmp_path, show_truth):
    results = _all_operator_results(tmp_path, show_truth)
    for name, result in results.items():
        text = json.dumps(result, default=str)
        assert RAW not in text, name
        for line in RAW_LINES:
            assert line not in text, f"{name} returns truth.yaml line {line!r}"


def test_operator_server_hides_truth_only_text_by_default(tmp_path):
    assert TRUTH_ONLY, "the example truth should have text no agent-visible file has"
    results = _all_operator_results(tmp_path, show_truth=False)
    for name, result in results.items():
        text = json.dumps(result, default=str)
        leaked = [s for s in TRUTH_ONLY if s in text]
        assert not leaked, f"{name} returns truth text {leaked}"

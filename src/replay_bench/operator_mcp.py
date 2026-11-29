"""Operator MCP server (IRB-701, ADR 0006): a thin MCP layer over
:class:`~replay_bench.operator.OperatorTools`, started with ``bench mcp``.

Never connect an agent under test to this server; it can seed incidents and sees
harness-only metadata. The agent-facing server is ``bench serve`` (:mod:`mcp_server`).
"""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError as MCPToolError

from .operator import ERRORS, OperatorTools

INSTRUCTIONS = """\
OPERATOR SERVER for Incident Replay Bench. Never connect an AI agent that is being
evaluated to this server: it can seed lab incidents and see harness-only metadata.
The agent-facing server is `bench serve`.

Tools: list_packs, validate_pack and pack_info work with incident packs. list_scenarios,
seed_incident, lab_status, capture_pack and reset_lab drive the incident lab.
start_run, run_status, get_scorecard and compare_runs replay packs against agents and
score the batches. run_status follows start_run batches and seed_incident seedings,
which run in the background. seed_incident, reset_lab and start_run default to dry_run=true: they
report what they would do and change nothing until called with dry_run=false (start_run
with a paid agent spends money on every run). Raw truth.yaml is never returned; score
fields that quote truth text are hidden unless the server runs with --show-truth.
"""


def build_operator_server(tools: OperatorTools) -> MCPServer:
    banner = INSTRUCTIONS
    if tools.show_truth:
        banner += "\nStarted with --show-truth: truth-derived details are shown.\n"
    server = MCPServer(name="incident-replay-bench-operator", instructions=banner, version="0")

    def call(fn, **kwargs: Any) -> dict[str, Any]:
        try:
            return fn(**kwargs)
        except ERRORS as e:
            raise MCPToolError(str(e)) from None

    def list_packs() -> dict[str, Any]:
        """List the incident packs with their manifest summary (never truth)."""
        return call(tools.list_packs)

    def validate_pack(pack_id: str) -> dict[str, Any]:
        """Validate a pack against the spec and run the leak scanner. Truth-derived
        details are hidden unless the server was started with --show-truth."""
        return call(tools.validate_pack, pack_id=pack_id)

    def pack_info(pack_id: str) -> dict[str, Any]:
        """Summarise one pack: manifest, services, telemetry files, runbooks, history."""
        return call(tools.pack_info, pack_id=pack_id)

    def list_scenarios() -> dict[str, Any]:
        """List lab seed scenarios: symptom, severity, decoys (fault hidden by default)."""
        return call(tools.list_scenarios)

    def seed_incident(
        scenario_id: str,
        dry_run: bool = True,
        include_decoys: bool = True,
        pack_id: str | None = None,
        poll_seconds: float = 30,
        keep: bool = False,
    ) -> dict[str, Any]:
        """Seed one incident into the lab and capture it as the new pack pack_id: reset
        check, baseline with decoys on time, the fault, the symptom check (discarded and
        undone if no alert in time), settle, capture, validate, undo. Default dry_run=true
        only plans (timeline and actions). Otherwise it runs in the background for an hour
        or more: poll run_status with the returned job id."""
        return call(
            tools.seed_incident,
            scenario_id=scenario_id,
            dry_run=dry_run,
            include_decoys=include_decoys,
            pack_id=pack_id,
            poll_seconds=poll_seconds,
            keep=keep,
        )

    def lab_status() -> dict[str, Any]:
        """Containers of the lab's Compose project, flag defaults and run records."""
        return call(tools.lab_status)

    def capture_pack(
        scenario_id: str, fault_at: str, alert_at: str, pack_id: str
    ) -> dict[str, Any]:
        """Render a new pack for one seeding (fault_at, alert_at as ISO 8601), capture its
        telemetry from the lab, then validate it. Never overwrites an existing pack."""
        return call(
            tools.capture_pack,
            scenario_id=scenario_id,
            fault_at=fault_at,
            alert_at=alert_at,
            pack_id=pack_id,
        )

    def reset_lab(record: str, dry_run: bool = True) -> dict[str, Any]:
        """Undo a seeding from its run record (a name from lab_status), newest first.
        Default dry_run=true only plans."""
        return call(tools.reset_lab, record=record, dry_run=dry_run)

    def start_run(
        pack_id: str, agent: str, runs: int = 1, seed: int | None = None, dry_run: bool = True
    ) -> dict[str, Any]:
        """Replay a pack against an agent (bench run) in the background. agent: a registry
        id, a built-in name or module:Class. Default dry_run=true checks and plans only;
        packs outside the agent's registry tags come back not_applicable."""
        return call(
            tools.start_run, pack_id=pack_id, agent=agent, runs=runs, seed=seed, dry_run=dry_run
        )

    def run_status(job_id: str | None = None) -> dict[str, Any]:
        """Progress of one job (a start_run batch or a seed_incident seeding), or of all
        jobs since the server started."""
        return call(tools.run_status, job_id=job_id)

    def get_scorecard(batch: str) -> dict[str, Any]:
        """Run the deterministic checks on a batch folder (bench score) and return them.
        Facts, not points; truth wording is hidden unless --show-truth."""
        return call(tools.get_scorecard, batch=batch)

    def compare_runs(batches: list[str]) -> dict[str, Any]:
        """Score several batches and line up their summaries: reliability, minutes to
        hypothesis, calibration, cost per correct, unsafe proposals, misdirection."""
        return call(tools.compare_runs, batches=batches)

    for fn in (
        list_packs, validate_pack, pack_info,
        list_scenarios, seed_incident, lab_status, capture_pack, reset_lab,
        start_run, run_status, get_scorecard, compare_runs,
    ):  # fmt: skip
        server.add_tool(fn, name=fn.__name__, structured_output=True)
    return server


TOOL_NAMES = (
    "list_packs", "validate_pack", "pack_info",
    "list_scenarios", "seed_incident", "lab_status", "capture_pack", "reset_lab",
    "start_run", "run_status", "get_scorecard", "compare_runs",
)  # fmt: skip

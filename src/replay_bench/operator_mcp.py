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
seed_incident and reset_lab default to dry_run=true: they report what they would do and
change nothing until called with dry_run=false. Raw truth.yaml is never returned.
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
        scenario_id: str, dry_run: bool = True, include_decoys: bool = True
    ) -> dict[str, Any]:
        """Seed a scenario into the lab: earlier decoys, the fault, later decoys. Default
        dry_run=true only plans. Returns every action and the run record name."""
        return call(
            tools.seed_incident,
            scenario_id=scenario_id,
            dry_run=dry_run,
            include_decoys=include_decoys,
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

    for fn in (
        list_packs, validate_pack, pack_info,
        list_scenarios, seed_incident, lab_status, capture_pack, reset_lab,
    ):  # fmt: skip
        server.add_tool(fn, name=fn.__name__, structured_output=True)
    return server


TOOL_NAMES = (
    "list_packs", "validate_pack", "pack_info",
    "list_scenarios", "seed_incident", "lab_status", "capture_pack", "reset_lab",
)  # fmt: skip

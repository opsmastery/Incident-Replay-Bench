"""Agent-facing MCP server (IRB-201): a thin MCP layer over :mod:`replay_bench.agent_tools`.

The tool names, arguments and descriptions read like an ordinary observability stack,
not a benchmark (ADR 0002). All logic, clock gating and latency live in
:class:`~replay_bench.agent_tools.IncidentWorld`; this module only registers the tools and
turns :class:`~replay_bench.agent_tools.ToolError` into MCP tool errors.

Needs the ``mcp`` extra (MCP Python SDK 2.x) plus ``telemetry``.
Transports (stdio, streamable HTTP) and ``bench serve`` arrive in IRB-205.
"""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError as MCPToolError

from .agent_tools import IncidentWorld, ToolError
from .pack import agent_visible_manifest

INSTRUCTIONS = """\
You are on call. An alert has fired for a production incident. Use these tools to
investigate: current alerts, metrics (PromQL), logs (LogQL), traces, recent changes,
service topology and runbooks. Every result includes `as_of`, the current time. Times accept ISO 8601 with a
timezone, 'now' or 'now-30m'. Data from the future does not exist yet; time moves on as
you work.
"""


def build_server(world: IncidentWorld) -> MCPServer:
    """An MCP server exposing ``world``'s tools."""
    visible = agent_visible_manifest(world.pack.manifest)
    server = MCPServer(
        name="observability",
        instructions=INSTRUCTIONS
        + f"\nIncident: {visible['title']} (severity {visible['severity']}).",
        version="0",
    )

    def call(fn, **kwargs: Any) -> dict[str, Any]:
        try:
            return fn(**kwargs)
        except ToolError as e:
            raise MCPToolError(str(e)) from None

    def query_metrics(
        query: str,
        time: str | None = None,
        start: str | None = None,
        end: str | None = None,
        step: str | None = None,
    ) -> dict[str, Any]:
        """Run a PromQL query. Without `start` it is an instant query at `time` (default
        now). With `start` it is a range query from `start` to `end` (default now) every
        `step` (default 1m). Example: sum by (service) (rate(http_server_requests_total[5m]))"""
        return call(world.query_metrics, query=query, time=time, start=start, end=end, step=step)

    def search_logs(
        query: str,
        start: str | None = None,
        end: str | None = None,
        limit: int = 100,
        direction: str = "backward",
        step: str | None = None,
    ) -> dict[str, Any]:
        """Run a LogQL query. A log query like {service="api"} |= "timeout" returns matching
        lines, newest first (default range: the last hour; limit up to 5000). A metric query
        like sum by (service) (count_over_time({level="error"}[5m])) returns counts; give
        `start` for a range."""
        return call(
            world.search_logs,
            query=query,
            start=start,
            end=end,
            limit=limit,
            direction=direction,
            step=step,
        )

    def get_traces(
        trace_id: str | None = None,
        service: str | None = None,
        operation: str | None = None,
        status: str | None = None,
        min_duration_ms: float | None = None,
        attributes: dict[str, str] | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int = 20,
        slowest_spans: bool = False,
    ) -> dict[str, Any]:
        """Distributed traces. Give `trace_id` to fetch one trace's spans. Otherwise search
        traces (newest first) by service, operation, status (ok, error, unset), minimum
        duration and span attributes, or set `slowest_spans` to list the slowest spans."""
        return call(
            world.get_traces,
            trace_id=trace_id,
            service=service,
            operation=operation,
            status=status,
            min_duration_ms=min_duration_ms,
            attributes=attributes,
            start=start,
            end=end,
            limit=limit,
            slowest_spans=slowest_spans,
        )

    def list_changes(
        service: str | None = None,
        type: str | None = None,
        start: str | None = None,
        end: str | None = None,
    ) -> dict[str, Any]:
        """Recent deploys, config changes and feature-flag changes, oldest first. Filter by
        service, type (deploy, config, flag, infra) or time range."""
        return call(world.list_changes, service=service, type=type, start=start, end=end)

    def get_topology(service: str | None = None) -> dict[str, Any]:
        """Services, what each depends on, and what depends on it. Give `service` to see
        only its neighbours."""
        return call(world.get_topology, service=service)

    def search_runbooks(query: str) -> dict[str, Any]:
        """Search the team's runbooks by keywords. Returns the best matches with their
        content."""
        return call(world.search_runbooks, query=query)

    def get_current_alerts() -> dict[str, Any]:
        """The page that opened this incident and every alarm that has fired or resolved so
        far, oldest first. Alarms you have not seen before are marked `new`."""
        return call(world.get_current_alerts)

    for fn in (
        query_metrics,
        search_logs,
        get_traces,
        list_changes,
        get_topology,
        search_runbooks,
        get_current_alerts,
    ):
        server.add_tool(fn, name=fn.__name__, structured_output=True)
    return server

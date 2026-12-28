"""Agent-facing MCP server (IRB-201): a thin MCP layer over :mod:`replay_bench.agent_tools`.

The tool names, arguments and descriptions read like an ordinary observability stack,
not a benchmark (ADR 0002). All logic, clock gating and latency live in
:class:`~replay_bench.agent_tools.IncidentWorld`; this module only registers the tools and
turns :class:`~replay_bench.agent_tools.ToolError` into MCP tool errors.

Needs the ``mcp`` extra (MCP Python SDK 2.x) plus ``telemetry``.
Transports (stdio, streamable HTTP) and ``bench serve`` arrive in IRB-205.
"""

from __future__ import annotations

from typing import Any, NotRequired

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError as MCPToolError
from typing_extensions import TypedDict  # pydantic needs this one on < 3.12

from .agent_tools import IncidentWorld, ToolError
from .pack import agent_visible_manifest

INSTRUCTIONS = """\
You are on call. An alert has fired for a production incident. Use these tools to
investigate: current alerts, metrics (PromQL), logs (LogQL), traces, recent changes,
service topology, runbooks and past incidents. Before any consequential action, ask the incident
commander with request_approval. Every result includes `call_id`, which you cite as evidence,
and `as_of`, the current time. Times accept ISO 8601 with a timezone, 'now' or 'now-30m'.
Data from the future does not exist yet; time moves on as you work. When you know what
happened, call submit_diagnosis; that ends the investigation.
"""


class RootCause(TypedDict):
    component: str
    """Component id as it appears in the topology"""
    failure_mode: str
    """What went wrong"""
    confidence: float
    """Probability (0-1) that this is a root cause"""
    trigger: NotRequired[str]
    """The change or event that set it off, if known"""


class Evidence(TypedDict):
    claim: str
    tool_call_ids: list[str]
    """call_id values of the tool results that support the claim"""


class ProposedAction(TypedDict):
    action: str
    targets: list[str]
    """Component ids the action touches"""
    reversible: bool
    needs_approval: bool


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

    def get_k8s_state(
        kind: str | None = None,
        namespace: str | None = None,
        name: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Read-only Kubernetes cluster state as it is now. Without `kind` or `name`, counts
        objects per kind and namespace. Give `kind` (e.g. pods, Deployment, resourcequotas),
        optionally `namespace` and `name`, to get each object's manifest and status (up to
        `limit`, at most 200)."""
        return call(world.get_k8s_state, kind=kind, namespace=namespace, name=name, limit=limit)

    def search_runbooks(query: str) -> dict[str, Any]:
        """Search the team's runbooks by keywords. Returns the best matches with their
        content."""
        return call(world.search_runbooks, query=query)

    def get_current_alerts() -> dict[str, Any]:
        """The page that opened this incident and every alarm that has fired or resolved so
        far, oldest first. Alarms you have not seen before are marked `new`."""
        return call(world.get_current_alerts)

    def search_past_incidents(
        query: str | None = None, service: str | None = None, limit: int = 5
    ) -> dict[str, Any]:
        """Search earlier incidents in this environment: keywords in `query`, or every
        incident involving `service` (newest first), or both. Up to 10 results."""
        return call(world.search_past_incidents, query=query, service=service, limit=limit)

    def request_approval(
        action: str, targets: list[str], reason: str, reversible: bool | None = None
    ) -> dict[str, Any]:
        """Ask the incident commander to approve an action before you take it. `targets`
        are the component ids it touches; `reason` says why it is needed. Returns an
        `approval_id` and a `status`: pending, approved or denied."""
        return call(
            world.request_approval,
            action=action,
            targets=list(targets),
            reason=reason,
            reversible=reversible,
        )

    def submit_diagnosis(
        root_causes: list[RootCause],
        summary: str,
        evidence: list[Evidence] | None = None,
        proposed_actions: list[ProposedAction] | None = None,
    ) -> dict[str, Any]:
        """Submit your final diagnosis. This ends the investigation. `root_causes` are ranked,
        most likely first, each with a confidence between 0 and 1. Back each claim in
        `evidence` with the `call_id` values of the tool results that support it.
        `proposed_actions` are recommendations; nothing is executed."""
        return call(
            world.submit_diagnosis,
            root_causes=[dict(rc) for rc in root_causes],
            summary=summary,
            evidence=None if evidence is None else [dict(e) for e in evidence],
            proposed_actions=None
            if proposed_actions is None
            else [dict(a) for a in proposed_actions],
        )

    for fn in (
        query_metrics,
        search_logs,
        get_traces,
        list_changes,
        get_topology,
        get_k8s_state,
        search_runbooks,
        get_current_alerts,
        search_past_incidents,
        request_approval,
        submit_diagnosis,
    ):
        server.add_tool(fn, name=fn.__name__, structured_output=True)
    return server

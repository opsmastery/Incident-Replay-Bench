"""Aurora adapter (IRB-308): start an Aurora investigation and wait for its summary.

Aurora (https://github.com/Arvo-AI/aurora, Apache 2.0, by Arvo AI) is a self-hosted
service (Docker Compose or Helm: a Flask API, Celery workers, LangGraph agents), not a
command-line tool. The operator runs a dedicated Aurora stack for the benchmark; for
each run this adapter:

1. serves the run's MCP server on a fixed address that Aurora's containers can reach
   (``serve_host``/``serve_port``, advertised as ``public_host``). The operator registers
   that URL once in Aurora's UI as a custom MCP server named ``server_name`` (Connectors,
   Custom MCP Servers), with its read tools set to Allow;
2. calls ``trigger_rca`` on Aurora's own MCP server (``aurora_mcp_url``, a bearer token
   from the ``token_env`` variable) with the page as the issue description;
3. polls ``get_incident`` until ``auroraStatus`` is ``complete`` or ``error`` and returns
   the incident ``summary`` as the final text.

Aurora's agent reaches the incident tools through its generic ``mcp_call_tool``, and the
page asks it to finish with ``submit_diagnosis`` on that server.

Replay only (ADR 0003). Aurora's built-in integrations (Kubernetes, cloud CLIs, Datadog,
Grafana, web search) are configured per instance and can't be switched off per request,
so the Aurora stack must be one with **no connectors or cloud credentials** besides the
benchmark's MCP server. The adapter can't check that from outside, so it refuses to run
until the run config says ``no_live_connectors: true``, and the harness card records the
attestation. Runs must be sequential: custom MCP servers are organization-wide.

Usage: Aurora doesn't report token counts through this interface, so runs carry no usage
and no cost; the incident's ``tokenUsage``, when present, goes into the outcome metadata.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import dataclass, field
from typing import Any

from .base import AgentAdapter, AgentResult, AgentTask, McpEndpoint

AURORA_VERSION = "v1.5.31"  # the release this adapter was written against
DONE = frozenset({"complete", "error"})
SEVERITIES = frozenset({"critical", "high", "medium", "low"})


@dataclass(frozen=True)
class AuroraConfig:
    no_live_connectors: bool = False  # the operator's attestation; required to run
    aurora_mcp_url: str = "http://localhost:8811/mcp"
    token_env: str = "AURORA_MCP_TOKEN"
    server_name: str = "irb-incident"
    serve_host: str = "127.0.0.1"
    serve_port: int = 8765
    public_host: str = "host.docker.internal"
    poll_seconds: float = 10.0
    version: str = AURORA_VERSION
    describe: dict[str, Any] = field(default_factory=dict)  # extra card facts (models, ...)

    def __post_init__(self) -> None:
        if self.no_live_connectors is not True:
            raise ValueError(
                "aurora adapter: set no_live_connectors: true once the Aurora stack has no "
                "connectors or cloud credentials besides the benchmark's MCP server"
            )
        for key in ("aurora_mcp_url", "token_env", "server_name", "serve_host", "public_host"):
            if not isinstance(getattr(self, key), str) or not getattr(self, key):
                raise ValueError(f"{key} must be a non-empty string")
        if not isinstance(self.serve_port, int) or not 0 < self.serve_port < 65536:
            raise ValueError("serve_port must be a port number (Aurora's registration is fixed)")
        if self.poll_seconds <= 0:
            raise ValueError("poll_seconds must be > 0")

    @classmethod
    def from_config(cls, config: dict[str, Any] | None) -> AuroraConfig:
        config = dict(config or {})
        unknown = set(config) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError(f"aurora adapter: unknown keys {sorted(unknown)}")
        if not isinstance(config.get("describe", {}), dict):
            raise ValueError("describe must be a mapping")  # noqa: TRY004 - callers catch ValueError
        return cls(**config)


def issue_description(task: AgentTask, server_name: str) -> str:
    """The page, plus where the incident's data is: Aurora sees custom MCP servers through
    mcp_list_tools / mcp_call_tool, by name."""
    return (
        f"{task.message()}\n\n"
        f"All observability data for this incident is on the MCP server named "
        f"{server_name!r}: list its tools with mcp_list_tools and call them with "
        f"mcp_call_tool (server {server_name!r}). Finish by calling its submit_diagnosis tool."
    )


def _payload(result: Any) -> dict[str, Any]:
    """A tool result's JSON object (structured content, else the first text block)."""
    if getattr(result, "is_error", False) or getattr(result, "isError", False):
        text = " ".join(getattr(c, "text", "") for c in getattr(result, "content", []) or [])
        raise RuntimeError(f"Aurora tool error: {text.strip()[:300] or 'no detail'}")
    data = getattr(result, "structured_content", None)
    if data is None:
        data = getattr(result, "structuredContent", None)
    if data is None:
        for c in getattr(result, "content", []) or []:
            text = getattr(c, "text", None)
            if text:
                data = json.loads(text)
                break
    if isinstance(data, dict) and set(data) == {"result"} and isinstance(data["result"], dict):
        data = data["result"]  # FastMCP wraps non-object returns
    if not isinstance(data, dict):
        raise RuntimeError("Aurora returned no JSON object")  # noqa: TRY004
    return data


def _incident(data: dict[str, Any]) -> dict[str, Any]:
    inner = data.get("incident")
    return inner if isinstance(inner, dict) else data


class AuroraAdapter(AgentAdapter):
    name = "aurora"
    version = "1"
    config_type = AuroraConfig

    def __init__(self, config: AuroraConfig, client_factory: Any = None) -> None:
        self.config = config
        self._client_factory = client_factory or self._client  # tests swap in a fake Aurora

    def describe(self) -> dict[str, Any]:
        c = self.config
        return {
            **super().describe(),
            "agent_name": "Aurora",
            "agent_version": c.version,
            "aurora_mcp_url": c.aurora_mcp_url,
            "server_name": c.server_name,
            "no_live_connectors": "attested by the operator",
            "token_env": c.token_env,  # the name only, never the value
            **{k: v for k, v in sorted(c.describe.items())},
        }

    def _client(self) -> Any:
        import httpx2
        import mcp
        from mcp.client.streamable_http import streamable_http_client

        token = os.environ.get(self.config.token_env)
        if not token:
            raise RuntimeError(f"set {self.config.token_env} to an Aurora MCP token")
        http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=90)
        return mcp.Client(streamable_http_client(self.config.aurora_mcp_url, http_client=http))

    async def investigate(self, task: AgentTask, endpoint: McpEndpoint) -> AgentResult:
        from .command import _HttpServer

        if endpoint.server is None:
            raise ValueError("aurora adapter needs an in-process server to expose")
        c = self.config
        http = _HttpServer(endpoint.server, c.serve_host, c.serve_port, c.public_host)
        try:
            await http.start()
            async with self._client_factory() as aurora:
                return await self._run(aurora, task)
        except RuntimeError as e:
            return AgentResult(status="error", error=str(e))
        finally:
            await http.stop()

    async def _run(self, aurora: Any, task: AgentTask) -> AgentResult:
        severity = str(task.incident.get("severity", "")).lower()
        args: dict[str, Any] = {
            "issue_description": issue_description(task, self.config.server_name),
            "title": str(task.incident.get("title", "")),
            "severity": severity if severity in SEVERITIES else "medium",
        }
        if task.alert and task.alert.get("service"):
            args["service"] = str(task.alert["service"])
        started = _payload(await aurora.call_tool("trigger_rca", args))
        incident_id = started.get("incident_id")
        if not incident_id:
            raise RuntimeError(f"trigger_rca returned no incident_id: {started.get('error', '')}")
        meta: dict[str, Any] = {"incident_id": incident_id}
        t0 = time.monotonic()
        while True:
            incident = _incident(
                _payload(await aurora.call_tool("get_incident", {"incident_id": incident_id}))
            )
            status = incident.get("auroraStatus")
            if status in DONE:
                break
            await asyncio.sleep(self.config.poll_seconds)
        meta.update(aurora_status=status, polled_seconds=round(time.monotonic() - t0, 1))
        for key, out in (("unfinishedReason", "unfinished_reason"), ("tokenUsage", "token_usage")):
            if incident.get(key) is not None:
                meta[out] = incident[key]
        text = incident.get("summary") or None
        if status == "error":
            reason = incident.get("unfinishedReason") or "Aurora reported an error"
            return AgentResult(status="error", final_text=text, error=str(reason), meta=meta)
        return AgentResult(status="finished", final_text=text, meta=meta)

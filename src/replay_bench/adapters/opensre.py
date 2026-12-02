"""OpenSRE adapter (IRB-309): run ``opensre ask`` headless against the run's MCP server.

OpenSRE (https://github.com/Tracer-Cloud/opensre, Apache 2.0, by Tracer) is a LangGraph
SRE agent with a headless CLI. This adapter builds on the generic MCP-client adapter
(:mod:`.command`): it serves the run's tools over Streamable HTTP and runs::

    opensre --json ask --ephemeral -i prompt.md "<instruction>" \\
        --allowed-tool mcp__incident__<tool> ...

OpenSRE's generic ``mcp`` integration bridges a configured MCP server into tools named
``mcp__<server>__<tool>``; the adapter configures exactly one, the run's server, through
the ``MCP_INSTANCES`` environment variable. Tools without a ``readOnlyHint`` are
approval-gated in headless mode, so each of the run server's tools (and only those) is
allowed by name.

Replay only (ADR 0003). OpenSRE's integrations (Grafana, Datadog, AWS, Kubernetes, ...)
are read from ``~/.opensre/integrations.json`` and from per-integration environment
variables. The process gets an empty ``OPENSRE_HOME`` and a scratch ``HOME`` (no saved
integrations, no signed-in account, no kubeconfig), and the minimal environment carries
none of the integration variables. Nothing else is allowed: other approval-gated tools
are denied, and ``--dangerously-bypass-approvals`` is never passed.

The answer is the ``response`` field of the JSON OpenSRE prints; exit code 3 (a tool
approval was denied) is an error with the denied tools in the metadata. OpenSRE doesn't
report token usage headless, so runs carry no usage or cost.

Run config::

    agent:
      provider: anthropic                     # LLM_PROVIDER
      pass_env: [ANTHROPIC_API_KEY]
      settings: {ANTHROPIC_REASONING_MODEL: claude-sonnet-4-5}   # non-secret OpenSRE env
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .base import AgentResult
from .command import CommandAdapter, CommandConfig

OPENSRE_VERSION = "0.1.2026.12.2"  # the release this adapter was written against
SERVER_NAME = "incident"
INSTRUCTION = (
    "You are on call. The attached page describes the incident. Investigate it with the "
    f"tools from the {SERVER_NAME!r} MCP server (their names start with mcp__{SERVER_NAME}__), "
    "cite the call_id values of the results you rely on, and finish by calling "
    f"mcp__{SERVER_NAME}__submit_diagnosis."
)
_ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")
# Settings that would reconnect OpenSRE to something real or widen what it may do.
_FORBIDDEN = re.compile(
    r"^(OPENSRE_(HOME|INTEGRATIONS_STORE_PATH|ACCOUNT_TOKEN|ALLOW_NETWORK)|MCP_INSTANCES|HOME|KUBECONFIG)$"
)


@dataclass(frozen=True)
class OpenSreConfig:
    provider: str  # LLM_PROVIDER, e.g. anthropic
    opensre: str = "opensre"  # the executable
    pass_env: tuple[str, ...] = ()  # the model's API key, by name
    settings: dict[str, str] = field(default_factory=dict)  # non-secret env (models, ...)
    version: str = OPENSRE_VERSION
    stop_grace_seconds: float = 5.0
    describe: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.provider, str) or not self.provider:
            raise ValueError("provider is required (OpenSRE's LLM_PROVIDER)")
        if not isinstance(self.opensre, str) or not self.opensre:
            raise ValueError("opensre must be the executable to run")
        if not all(isinstance(n, str) and n for n in self.pass_env):
            raise ValueError("pass_env must be a list of environment variable names")
        for name, value in self.settings.items():
            if not isinstance(name, str) or not _ENV_NAME.match(name):
                raise ValueError(f"settings: {name!r} is not an environment variable name")
            if not isinstance(value, str):
                raise ValueError(f"settings: {name} must be a string")  # noqa: TRY004 - callers catch ValueError
        for name in (*self.settings, *self.pass_env):
            if _FORBIDDEN.match(name) or name.startswith("OPENSRE_DANGEROUS"):
                raise ValueError(
                    f"{name} is set by the adapter (replay only) and can't be overridden"
                )

    @classmethod
    def from_config(cls, config: dict[str, Any] | None) -> OpenSreConfig:
        config = dict(config or {})
        unknown = set(config) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError(f"opensre adapter: unknown keys {sorted(unknown)}")
        if "provider" not in config:
            raise ValueError("opensre adapter: agent.provider is required")
        if "pass_env" in config:
            if not isinstance(config["pass_env"], list):
                raise ValueError("pass_env must be a list")
            config["pass_env"] = tuple(config["pass_env"])
        for key in ("settings", "describe"):
            if not isinstance(config.get(key, {}), dict):
                raise ValueError(f"{key} must be a mapping")  # noqa: TRY004 - callers catch ValueError
        return cls(**config)

    def command_config(self) -> CommandConfig:
        return CommandConfig(
            command=(
                self.opensre,
                "--json",
                "ask",
                "--ephemeral",
                "-i",
                "{prompt_file}",
                INSTRUCTION,
            ),
            pass_env=self.pass_env,
            name="OpenSRE",
            version=self.version,
            stop_grace_seconds=self.stop_grace_seconds,
            describe={"provider": self.provider, **self.settings, **self.describe},
        )


def mcp_instances(mcp_url: str) -> list[dict[str, Any]]:
    """OpenSRE's ``MCP_INSTANCES``: one server, the run's."""
    return [
        {
            "name": SERVER_NAME,
            "tags": {},
            "config": {"mode": "streamable-http", "url": mcp_url, "timeout_seconds": 60.0},
        }
    ]


def bridged_name(tool: str) -> str:
    return f"mcp__{SERVER_NAME}__{tool}"


class OpenSreAdapter(CommandAdapter):
    name = "opensre"
    version = "1"
    config_type = OpenSreConfig
    stdout_limit = 1_000_000  # the answer is in the JSON on stdout

    def __init__(self, config: OpenSreConfig) -> None:
        super().__init__(config.command_config())
        self.opensre = config

    def describe(self) -> dict[str, Any]:
        return {
            **super().describe(),
            "mcp_server": SERVER_NAME,
            "allowed_tools": "the run server's tools",
        }

    def _prepare(self, work: Path, values: dict[str, str]) -> None:
        home = work / "home"
        (home / ".opensre").mkdir(parents=True)
        values.update(home=str(home), opensre_home=str(home / ".opensre"))

    def _argv(self, values: dict[str, str]) -> list[str]:
        argv = super()._argv(values)
        for tool in sorted(self._tool_names):
            argv += ["--allowed-tool", bridged_name(tool)]
        return argv

    def _env(self, values: dict[str, str]) -> dict[str, str]:
        env = super()._env(values)
        env.update(self.opensre.settings)
        env["LLM_PROVIDER"] = self.opensre.provider
        if "home" in values:
            env["HOME"] = env["USERPROFILE"] = values["home"]
            env["OPENSRE_HOME"] = values["opensre_home"]
            env["MCP_INSTANCES"] = json.dumps(mcp_instances(values["mcp_url"]))
        return env

    def _result(self, code: int, output: Path, stdout: str, stderr: str) -> AgentResult:
        meta: dict[str, Any] = {"exit_code": code}
        if stderr:
            meta["stderr_tail"] = stderr[-4000:]
        answer: dict[str, Any] = {}
        text = stdout.strip()
        if text:
            try:
                answer = json.loads(text[text.index("{") :] if "{" in text else text)
            except ValueError:
                answer = {}
        if not isinstance(answer, dict):
            answer = {}
        for key in ("status", "session_id", "denied_tools", "questions"):
            if answer.get(key):
                meta[f"opensre_{key}"] = answer[key]
        response = answer.get("response") if isinstance(answer.get("response"), str) else None
        final = response or (text[-4000:] if text and not answer else None)
        if code != 0 or answer.get("error"):
            error = answer.get("error") or f"opensre exited with code {code}"
            if code == 3:
                error = f"a tool approval was denied: {answer.get('denied_tools') or '?'}"
            elif stderr and not answer.get("error"):
                error += f": {stderr[-500:]}"
            return AgentResult(status="error", final_text=final, error=str(error), meta=meta)
        return AgentResult(status="finished", final_text=final, meta=meta)

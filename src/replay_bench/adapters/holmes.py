"""HolmesGPT adapter (IRB-303): run the ``holmes`` CLI against the run's MCP server.

HolmesGPT (https://github.com/HolmesGPT/holmesgpt, Apache 2.0) is an open-source
investigation agent. This adapter builds on the generic MCP-client adapter
(:mod:`.command`): it serves the run's tools over Streamable HTTP, writes a HolmesGPT
config that names that server as the only data source, and runs one non-interactive
``holmes ask``::

    holmes ask --prompt-file prompt.md --model <model> --no-interactive \\
        --bash-always-deny --max-steps <n> --config config.yaml --json-output-file holmes.json

Replay only (ADR 0003). HolmesGPT ships built-in toolsets that read live systems
(``kubectl``, ``bash``, the internet). The config turns each of them off, every ``bash``
command is refused, and the process gets a scratch ``HOME`` so it can't find a real
``~/.kube/config`` or ``~/.holmes/config.yaml``. Only the variables in ``pass_env`` (the
model's API key) cross over. It is still an ordinary process: run it in a sandbox that
can't see ``packs/`` when the agent isn't trusted (docs/ADAPTERS.md).

The page goes in as the prompt, which asks for ``submit_diagnosis``. HolmesGPT's JSON
output (an ``LLMResult``) gives the final text, the number of model calls and the token
usage and cost that LiteLLM reported; the adapter maps those onto :class:`.base.Usage`.

Run config::

    agent:
      model: anthropic/claude-sonnet-4-5-20250929   # LiteLLM model string
      pass_env: [ANTHROPIC_API_KEY]
      max_steps: 40
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .base import AgentResult, Usage
from .command import CommandAdapter, CommandConfig

HOLMES_VERSION = "0.49.0"  # the release this adapter was written against

# Built-in toolsets that read live systems, named as HolmesGPT's docs name them (the ones
# the docs mark enabled by default, plus two that turn on when their system is found).
# Each gets `enabled: false`; the scratch HOME and `--bash-always-deny` back this up, and
# `disable_toolsets` in the run config can add more.
LIVE_TOOLSETS = (
    "kubernetes/core",
    "kubernetes/logs",
    "kubernetes/live-metrics",
    "kubernetes/kube-prometheus-stack",
    "bash",
    "internet",
)

SERVER_NAME = "incident"
SERVER_INSTRUCTIONS = (
    "These are the only tools for this incident: metrics, logs, traces, changes, topology, "
    "runbooks and past incidents, as they were at the time of the page. Cite the call_id of "
    "the results you rely on, and end by calling submit_diagnosis."
)


@dataclass(frozen=True)
class HolmesConfig:
    model: str
    holmes: str = "holmes"  # the executable (a path, or a name on PATH)
    pass_env: tuple[str, ...] = ()
    max_steps: int = 40
    version: str = HOLMES_VERSION
    disable_toolsets: tuple[str, ...] = LIVE_TOOLSETS
    extra_args: tuple[str, ...] = ()
    stop_grace_seconds: float = 5.0
    describe: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.model, str) or not self.model:
            raise ValueError("model is required (a LiteLLM model string)")
        if not isinstance(self.holmes, str) or not self.holmes:
            raise ValueError("holmes must be the executable to run")
        if not isinstance(self.max_steps, int) or self.max_steps < 1:
            raise ValueError("max_steps must be an integer >= 1")
        for key in ("pass_env", "disable_toolsets", "extra_args"):
            if not all(isinstance(v, str) and v for v in getattr(self, key)):
                raise ValueError(f"{key} must be a list of strings")
        if "{" in "".join(self.extra_args):
            raise ValueError("extra_args can't use placeholders")

    @classmethod
    def from_config(cls, config: dict[str, Any] | None) -> HolmesConfig:
        config = dict(config or {})
        unknown = set(config) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError(f"holmesgpt adapter: unknown keys {sorted(unknown)}")
        if "model" not in config:
            raise ValueError("holmesgpt adapter: agent.model is required")
        for key in ("pass_env", "disable_toolsets", "extra_args"):
            if key in config:
                if not isinstance(config[key], list):
                    raise ValueError(f"{key} must be a list")
                config[key] = tuple(config[key])
        if not isinstance(config.get("describe", {}), dict):
            raise ValueError("describe must be a mapping")  # noqa: TRY004 - callers catch ValueError
        return cls(**config)

    def command_config(self) -> CommandConfig:
        command = (
            self.holmes,
            "ask",
            "--prompt-file",
            "{prompt_file}",
            "--model",
            self.model,
            "--no-interactive",
            "--bash-always-deny",
            "--max-steps",
            str(self.max_steps),
            *self.extra_args,
        )
        return CommandConfig(
            command=command,
            pass_env=self.pass_env,
            name="HolmesGPT",
            version=self.version,
            stop_grace_seconds=self.stop_grace_seconds,
            describe={"model": self.model, "max_steps": self.max_steps, **self.describe},
        )


def holmes_config(mcp_url: str, disable: tuple[str, ...]) -> dict[str, Any]:
    """The HolmesGPT config for one run: the run's MCP server, live toolsets off."""
    return {
        "mcp_servers": {
            SERVER_NAME: {
                "description": "Observability data for the incident under investigation",
                "config": {"url": mcp_url, "mode": "streamable-http"},
                "llm_instructions": SERVER_INSTRUCTIONS,
            }
        },
        "toolsets": {name: {"enabled": False} for name in disable},
    }


def _int(raw: dict[str, Any], key: str) -> int:
    value = raw.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def usage_from_result(raw: dict[str, Any], model: str) -> list[Usage]:
    """One total from an LLMResult's RequestStats fields (prompt_tokens, completion_tokens,
    cached_tokens, cache_creation_tokens, total_cost). LiteLLM counts cached tokens inside
    prompt_tokens, so they are moved out of input_tokens."""
    prompt = _int(raw, "prompt_tokens")
    cached = _int(raw, "cached_tokens")
    written = _int(raw, "cache_creation_tokens")
    output = _int(raw, "completion_tokens")
    if not (prompt or output):
        return []
    cost = raw.get("total_cost")
    return [
        Usage(
            model=model,
            input_tokens=max(prompt - cached - written, 0),
            output_tokens=output,
            cache_read_tokens=cached,
            cache_write_tokens=written,
            cost_usd=float(cost) if isinstance(cost, (int, float)) and cost > 0 else None,
        )
    ]


class HolmesAdapter(CommandAdapter):
    name = "holmesgpt"
    version = "1"
    config_type = HolmesConfig

    def __init__(self, config: HolmesConfig) -> None:
        super().__init__(config.command_config())
        self.holmes = config
        self._json: Path | None = None

    def describe(self) -> dict[str, Any]:
        return {**super().describe(), "disabled_toolsets": sorted(self.holmes.disable_toolsets)}

    def _prepare(self, work: Path, values: dict[str, str]) -> None:
        home = work / "home"
        home.mkdir()
        config = work / "config.yaml"
        config.write_text(
            yaml.safe_dump(holmes_config(values["mcp_url"], self.holmes.disable_toolsets)),
            encoding="utf-8",
        )
        self._json = work / "holmes.json"
        values.update(home=str(home), config_file=str(config), holmes_json=str(self._json))

    def _argv(self, values: dict[str, str]) -> list[str]:
        # The per-run files live in the scratch folder, so they're added here, not in the
        # command the card records.
        argv = super()._argv(values)
        return [
            *argv,
            "--config",
            values["config_file"],
            "--json-output-file",
            values["holmes_json"],
        ]

    def _env(self, values: dict[str, str]) -> dict[str, str]:
        env = super()._env(values)
        if "home" in values:
            env["HOME"] = env["USERPROFILE"] = values["home"]  # no real ~/.kube or ~/.holmes
        return env

    def _result(self, code: int, output: Path, stdout: str, stderr: str) -> AgentResult:
        meta: dict[str, Any] = {"exit_code": code}
        if stderr:
            meta["stderr_tail"] = stderr
        raw: dict[str, Any] = {}
        if self._json is not None and self._json.is_file():
            try:
                raw = json.loads(self._json.read_text(encoding="utf-8"))
            except ValueError as e:
                return AgentResult(status="error", error=f"bad HolmesGPT JSON: {e}", meta=meta)
            if not isinstance(raw, dict):
                return AgentResult(
                    status="error", error="HolmesGPT JSON is not an object", meta=meta
                )
        for key in ("num_llm_calls", "finish_reason"):
            if raw.get(key) is not None:
                meta[key] = raw[key]
        if isinstance(raw.get("tool_calls"), list):
            meta["holmes_tool_calls"] = len(raw["tool_calls"])
        usage = usage_from_result(raw, self.holmes.model)
        text = raw.get("result") if isinstance(raw.get("result"), str) else None
        text = text or stdout or None
        if code != 0:
            error = f"holmes exited with code {code}" + (f": {stderr[-500:]}" if stderr else "")
            return AgentResult(status="error", final_text=text, usage=usage, error=error, meta=meta)
        return AgentResult(status="finished", final_text=text, usage=usage, meta=meta)

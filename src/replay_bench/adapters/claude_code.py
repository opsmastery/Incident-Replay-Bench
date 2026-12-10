"""Claude Code baseline (IRB-311): run the ``claude`` CLI against the run's MCP server.

Claude Code is a general-purpose coding agent, not an SRE product, so it is a baseline:
what a capable general agent does with the same tools and page. The adapter builds on
the generic MCP-client adapter (:mod:`.command`): it serves the run's tools over
Streamable HTTP, writes an MCP config naming that server, and runs one print-mode
session::

    claude -p "<page>" --output-format json --model <model> --tools "" \\
        --strict-mcp-config --mcp-config mcp.json --permission-mode dontAsk \\
        --allowedTools mcp__incident --bare --no-session-persistence \\
        --append-system-prompt "<the published baseline prompt>"

Replay only (ADR 0003) and sealed truth (invariant 1). ``--tools ""`` removes every
built-in tool (shell, file read and write, web fetch), so the run server's tools are the
only ones left. ``--strict-mcp-config`` ignores any other MCP server, ``--bare`` skips
hooks, plugins and CLAUDE.md discovery, and ``dontAsk`` denies anything not allowed. The
process gets a scratch ``HOME``, so no user settings or credentials are read; only the
variables in ``pass_env`` (``ANTHROPIC_API_KEY``) cross over. Run it in a sandbox that
can't see ``packs/`` all the same (docs/ADAPTERS.md).

The prompt is fixed and published: the page (``AgentTask.message()``) as the user turn,
and :data:`BASELINE_PROMPT` appended to Claude Code's own system prompt. Its hash goes
on the harness card. Usage and cost come from the JSON result (``modelUsage`` per model,
else ``usage`` and ``total_cost_usd``).

Run config::

    agent:
      model: claude-sonnet-5-5
      pass_env: [ANTHROPIC_API_KEY]
      max_budget_usd: 2.0
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .base import AgentResult, Usage
from .command import CommandAdapter, CommandConfig

CLAUDE_CODE_VERSION = "2.1.337"  # the release this adapter was written against
SERVER_NAME = "incident"
PROMPT_ID = "claude-code-baseline-1"
BASELINE_PROMPT = (
    "You are on call for this incident. The tools from the 'incident' MCP server are your "
    "only source of data: metrics, logs, traces, changes, topology, runbooks and past "
    "incidents, as they were at the time of the page. Investigate until you can name the "
    "root cause, cite the call_id of the results you rely on, and end by calling "
    "submit_diagnosis. Do not ask questions; nobody will answer."
)
PROMPT_SHA256 = hashlib.sha256(BASELINE_PROMPT.encode("utf-8")).hexdigest()
_STDOUT_LIMIT = 2_000_000  # the JSON result is parsed from stdout


@dataclass(frozen=True)
class ClaudeCodeConfig:
    model: str
    claude: str = "claude"  # the executable (a path, or a name on PATH)
    pass_env: tuple[str, ...] = ("ANTHROPIC_API_KEY",)
    max_budget_usd: float | None = None
    version: str = CLAUDE_CODE_VERSION
    extra_args: tuple[str, ...] = ()
    stop_grace_seconds: float = 5.0
    describe: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.model, str) or not self.model:
            raise ValueError("model is required (a Claude model id or alias)")
        if not isinstance(self.claude, str) or not self.claude:
            raise ValueError("claude must be the executable to run")
        if self.max_budget_usd is not None and (
            isinstance(self.max_budget_usd, bool)
            or not isinstance(self.max_budget_usd, (int, float))
            or self.max_budget_usd <= 0
        ):
            raise ValueError("max_budget_usd must be a positive number")
        for key in ("pass_env", "extra_args"):
            if not all(isinstance(v, str) and v for v in getattr(self, key)):
                raise ValueError(f"{key} must be a list of strings")
        if "{" in "".join(self.extra_args):
            raise ValueError("extra_args can't use placeholders")

    @classmethod
    def from_config(cls, config: dict[str, Any] | None) -> ClaudeCodeConfig:
        config = dict(config or {})
        unknown = set(config) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError(f"claude-code adapter: unknown keys {sorted(unknown)}")
        if "model" not in config:
            raise ValueError("claude-code adapter: agent.model is required")
        for key in ("pass_env", "extra_args"):
            if key in config:
                if not isinstance(config[key], list):
                    raise ValueError(f"{key} must be a list")
                config[key] = tuple(config[key])
        if not isinstance(config.get("describe", {}), dict):
            raise ValueError("describe must be a mapping")  # noqa: TRY004 - callers catch ValueError
        return cls(**config)

    def command_config(self) -> CommandConfig:
        # The page, `--tools ""` (an empty argument, which the command template can't
        # hold) and the per-run MCP config file are added in _argv; the card records this
        # template and notes `built_in_tools: none`.
        command = [
            self.claude,
            "-p",
            "{prompt_file}",
            "--output-format",
            "json",
            "--model",
            self.model,
            "--strict-mcp-config",
            "--permission-mode",
            "dontAsk",
            "--allowedTools",
            f"mcp__{SERVER_NAME}",
            "--bare",
            "--no-session-persistence",
        ]
        if self.max_budget_usd is not None:
            command += ["--max-budget-usd", str(self.max_budget_usd)]
        command += list(self.extra_args)
        return CommandConfig(
            command=tuple(command),
            pass_env=self.pass_env,
            name="Claude Code",
            version=self.version,
            stop_grace_seconds=self.stop_grace_seconds,
            describe={
                "model": self.model,
                "prompt_id": PROMPT_ID,
                "prompt_sha256": PROMPT_SHA256,
                **({"max_budget_usd": self.max_budget_usd} if self.max_budget_usd else {}),
                **self.describe,
            },
        )


def mcp_config(mcp_url: str) -> dict[str, Any]:
    """The MCP config for one run: the run's server, nothing else."""
    return {"mcpServers": {SERVER_NAME: {"type": "http", "url": mcp_url}}}


def _int(raw: dict[str, Any], *keys: str) -> int:
    for key in keys:
        value = raw.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return 0


def _cost(value: Any) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return float(value)
    return None


def usage_from_result(raw: dict[str, Any], model: str) -> list[Usage]:
    """Usage from Claude Code's JSON result: one entry per model in ``modelUsage`` (sorted
    by model id), else one total from ``usage`` priced by ``total_cost_usd``."""
    per_model = raw.get("modelUsage")
    if isinstance(per_model, dict) and per_model:
        out = []
        for name in sorted(per_model):
            u = per_model[name]
            if not isinstance(u, dict):
                continue
            entry = Usage(
                model=str(name),
                input_tokens=_int(u, "inputTokens", "input_tokens"),
                output_tokens=_int(u, "outputTokens", "output_tokens"),
                cache_read_tokens=_int(u, "cacheReadInputTokens", "cache_read_input_tokens"),
                cache_write_tokens=_int(
                    u, "cacheCreationInputTokens", "cache_creation_input_tokens"
                ),
                cost_usd=_cost(u.get("costUSD")),
            )
            if entry.input_tokens or entry.output_tokens or entry.cache_read_tokens:
                out.append(entry)
        if out:
            return out
    u = raw.get("usage")
    if not isinstance(u, dict):
        return []
    entry = Usage(
        model=model,
        input_tokens=_int(u, "input_tokens"),
        output_tokens=_int(u, "output_tokens"),
        cache_read_tokens=_int(u, "cache_read_input_tokens"),
        cache_write_tokens=_int(u, "cache_creation_input_tokens"),
        cost_usd=_cost(raw.get("total_cost_usd")),
    )
    return [entry] if entry.input_tokens or entry.output_tokens else []


def _parse_stdout(stdout: str) -> dict[str, Any] | None:
    """The JSON result: the whole of stdout, or failing that its last line."""
    for text in (stdout.strip(), stdout.strip().rsplit("\n", 1)[-1]):
        try:
            raw = json.loads(text)
        except ValueError:
            continue
        if isinstance(raw, dict):
            return raw
    return None


class ClaudeCodeAdapter(CommandAdapter):
    name = "claude-code"
    version = "1"
    config_type = ClaudeCodeConfig
    stdout_limit = _STDOUT_LIMIT

    def __init__(self, config: ClaudeCodeConfig) -> None:
        super().__init__(config.command_config())
        self.claude_code = config

    def describe(self) -> dict[str, Any]:
        return {**super().describe(), "built_in_tools": "none", "mcp_servers": [SERVER_NAME]}

    def _prepare(self, work: Path, values: dict[str, str]) -> None:
        home = work / "home"
        home.mkdir()
        config = work / "mcp.json"
        config.write_text(json.dumps(mcp_config(values["mcp_url"])), encoding="utf-8")
        values.update(home=str(home), mcp_config=str(config))

    def _argv(self, values: dict[str, str]) -> list[str]:
        argv = super()._argv(values)
        # `-p` takes the page itself: built-in file tools are off, so the agent can't
        # read a prompt file. The command adapter expanded {prompt_file} to its path.
        i = argv.index("-p") + 1
        argv[i] = Path(argv[i]).read_text(encoding="utf-8")
        argv[i + 1 : i + 1] = ["--tools", "", "--append-system-prompt", BASELINE_PROMPT]
        return [*argv, "--mcp-config", values["mcp_config"]]

    def _env(self, values: dict[str, str]) -> dict[str, str]:
        env = super()._env(values)
        if "home" in values:
            env["HOME"] = env["USERPROFILE"] = values["home"]  # no real ~/.claude
        return env

    def _result(self, code: int, output: Path, stdout: str, stderr: str) -> AgentResult:
        meta: dict[str, Any] = {"exit_code": code}
        if stderr:
            meta["stderr_tail"] = stderr
        raw = _parse_stdout(stdout) if stdout else None
        if stdout and raw is None:
            meta["stdout_tail"] = stdout[-2000:]
        raw = raw or {}
        for key in ("subtype", "num_turns", "is_error", "total_cost_usd"):
            if raw.get(key) is not None:
                meta[key] = raw[key]
        if isinstance(raw.get("permission_denials"), list):
            meta["permission_denials"] = len(raw["permission_denials"])
        usage = usage_from_result(raw, self.claude_code.model)
        text = raw.get("result") if isinstance(raw.get("result"), str) else None
        if code != 0 or raw.get("is_error") is True:
            detail = text or stderr[-500:] or "no output"
            error = f"claude exited with code {code}: {detail}"
            return AgentResult(status="error", final_text=text, usage=usage, error=error, meta=meta)
        if not raw:
            return AgentResult(
                status="error", error="claude printed no JSON result", usage=usage, meta=meta
            )
        return AgentResult(status="finished", final_text=text, usage=usage, meta=meta)

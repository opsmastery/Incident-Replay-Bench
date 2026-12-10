"""OpenHands baseline (IRB-311b): an OpenHands SDK agent with only the run's MCP tools.

OpenHands (https://github.com/OpenHands/software-agent-sdk, MIT) is a general-purpose
coding agent, so like Claude Code it runs as a baseline. Its own CLI is no longer
maintained, so the adapter runs a small script on the SDK instead
(``replay_bench/runners/openhands_runner.py``). The script runs in a Python you install
the SDK into; the harness never imports the SDK::

    <python> -I openhands_runner.py --model <model> --max-iterations <n> \\
        --instructions-file instructions.md --allowed-tools-file tools.json

Sealed and replay only (invariants 1 and 3). The agent has no terminal, file editor,
browser or task tracker, and of the SDK's default tools only ``finish``. Before the first
model call the runner checks the agent's tools against the run server's list and refuses
to run (exit code 3) if anything else is there. The process gets a scratch ``HOME`` and
``OH_PERSISTENCE_DIR``, so it finds no saved OpenHands profiles, skills or settings, and
the SDK's tracing stays off because its variables can't be passed through. Run it in a
sandbox that can't see ``packs/`` all the same (docs/ADAPTERS.md).

The prompt is fixed and published: the page is the user message, and the same baseline
instructions as the Claude Code baseline are appended to the system prompt
(``openhands-baseline-1``; its hash is on the harness card).

Run config::

    agent:
      python: /path/to/openhands-venv/bin/python   # Python 3.12 with openhands-sdk==1.68.0
      model: anthropic/claude-sonnet-5-5           # a LiteLLM model string
      pass_env: [ANTHROPIC_API_KEY]
      max_iterations: 40
      max_budget_usd: 2.0                          # the SDK stops the run once spend reaches it
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .base import AgentResult
from .claude_code import BASELINE_PROMPT
from .command import CommandAdapter, CommandConfig

OPENHANDS_SDK_VERSION = "1.68.0"  # the openhands-sdk release the runner was written against
PROMPT_ID = "openhands-baseline-1"
PROMPT_SHA256 = hashlib.sha256(BASELINE_PROMPT.encode("utf-8")).hexdigest()
RUNNER = Path(__file__).resolve().parent.parent / "runners" / "openhands_runner.py"
REFUSED_EXIT = 3  # the runner found a tool that isn't the run server's
# Variables the agent must not get from the harness: they would point it at saved
# profiles and settings, or turn on the SDK's tracing exporters.
BLOCKED_ENV = frozenset(
    {
        "HOME",
        "OH_PERSISTENCE_DIR",
        "LMNR_PROJECT_API_KEY",
        "OTEL_ENDPOINT",
        "OTEL_EXPORTER_OTLP_ENDPOINT",
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
    }
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@dataclass(frozen=True)
class OpenHandsConfig:
    python: str
    model: str
    pass_env: tuple[str, ...] = ()
    api_key_env: str = ""  # passed to the SDK as the key; else LiteLLM reads provider vars
    max_iterations: int = 40
    max_budget_usd: float | None = None  # the SDK's max_budget_per_run
    version: str = OPENHANDS_SDK_VERSION
    stop_grace_seconds: float = 5.0
    describe: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.python, str) or not self.python:
            raise ValueError("python is required (the interpreter with openhands-sdk installed)")
        if not isinstance(self.model, str) or not self.model:
            raise ValueError("model is required (a LiteLLM model string)")
        if (
            isinstance(self.max_iterations, bool)
            or not isinstance(self.max_iterations, int)
            or self.max_iterations < 1
        ):
            raise ValueError("max_iterations must be an integer >= 1")
        if self.max_budget_usd is not None and (
            isinstance(self.max_budget_usd, bool)
            or not isinstance(self.max_budget_usd, (int, float))
            or self.max_budget_usd <= 0
        ):
            raise ValueError("max_budget_usd must be a number > 0")
        if not all(isinstance(v, str) and v for v in self.pass_env):
            raise ValueError("pass_env must be a list of strings")
        blocked = sorted(BLOCKED_ENV & set(self.pass_env))
        if blocked:
            raise ValueError(f"pass_env can't include {blocked}")
        if self.api_key_env and self.api_key_env not in self.pass_env:
            raise ValueError("api_key_env must also be listed in pass_env")

    @classmethod
    def from_config(cls, config: dict[str, Any] | None) -> OpenHandsConfig:
        config = dict(config or {})
        unknown = set(config) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError(f"openhands adapter: unknown keys {sorted(unknown)}")
        for key in ("python", "model"):
            if key not in config:
                raise ValueError(f"openhands adapter: agent.{key} is required")
        if "pass_env" in config:
            if not isinstance(config["pass_env"], list):
                raise ValueError("pass_env must be a list")
            config["pass_env"] = tuple(config["pass_env"])
        if not isinstance(config.get("describe", {}), dict):
            raise ValueError("describe must be a mapping")  # noqa: TRY004 - callers catch ValueError
        return cls(**config)

    def command_config(self) -> CommandConfig:
        # The card records the runner by name and hash, not by its path on this machine;
        # _argv swaps in the path and adds the per-run instructions and tools files.
        command = [
            self.python,
            "-I",
            RUNNER.name,
            "--model",
            self.model,
            "--max-iterations",
            str(self.max_iterations),
        ]
        if self.api_key_env:
            command += ["--api-key-env", self.api_key_env]
        if self.max_budget_usd is not None:
            command += ["--max-budget-usd", str(self.max_budget_usd)]
        return CommandConfig(
            command=tuple(command),
            pass_env=self.pass_env,
            name="OpenHands",
            version=self.version,
            stop_grace_seconds=self.stop_grace_seconds,
            describe={
                "model": self.model,
                "max_iterations": self.max_iterations,
                "max_budget_usd": self.max_budget_usd,
                "prompt_id": PROMPT_ID,
                "prompt_sha256": PROMPT_SHA256,
                "runner_sha256": _sha256(RUNNER),
                **self.describe,
            },
        )


class OpenHandsAdapter(CommandAdapter):
    name = "openhands"
    version = "1"
    config_type = OpenHandsConfig

    def __init__(self, config: OpenHandsConfig) -> None:
        super().__init__(config.command_config())
        self.openhands = config

    def describe(self) -> dict[str, Any]:
        return {**super().describe(), "built_in_tools": ["finish"]}

    def _prepare(self, work: Path, values: dict[str, str]) -> None:
        home = work / "home"
        home.mkdir()
        instructions = work / "instructions.md"
        instructions.write_text(BASELINE_PROMPT, encoding="utf-8")
        tools = work / "tools.json"
        tools.write_text(json.dumps(sorted(self._tool_names)), encoding="utf-8")
        values.update(
            home=str(home),
            oh_dir=str(work / "openhands"),
            instructions_file=str(instructions),
            tools_file=str(tools),
        )

    def _argv(self, values: dict[str, str]) -> list[str]:
        argv = super()._argv(values)
        argv[argv.index(RUNNER.name)] = str(RUNNER)
        return [
            *argv,
            "--instructions-file",
            values["instructions_file"],
            "--allowed-tools-file",
            values["tools_file"],
        ]

    def _env(self, values: dict[str, str]) -> dict[str, str]:
        env = super()._env(values)
        if "home" in values:
            env["HOME"] = env["USERPROFILE"] = values["home"]
            env["OH_PERSISTENCE_DIR"] = values["oh_dir"]  # no saved profiles or skills
        env["OPENHANDS_SUPPRESS_BANNER"] = "1"
        return env

    def _result(self, code: int, output: Path, stdout: str, stderr: str) -> AgentResult:
        result = super()._result(code, output, stdout, stderr)
        if code == REFUSED_EXIT:
            result.error = "openhands runner refused to start: " + (
                stderr.strip().splitlines()[-1] if stderr.strip() else "unexpected tools"
            )
        if output.is_file():
            try:
                meta = json.loads(output.read_text(encoding="utf-8")).get("meta")
            except (ValueError, AttributeError):
                meta = None
            if isinstance(meta, dict):
                result.meta.update({k: meta[k] for k in sorted(meta)})
        return result

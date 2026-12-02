"""Generic MCP-client adapter (IRB-304): run any agent that can be pointed at an MCP server.

The adapter serves the run's MCP server over Streamable HTTP on an ephemeral
``127.0.0.1`` port, then starts the agent as a subprocess with the URL, a prompt file (the
page, as an on-call engineer gets it) and a path for an optional answer file::

    agent:
      command: [my-agent, --mcp, "{mcp_url}", --prompt-file, "{prompt_file}"]
      pass_env: [MY_AGENT_API_KEY]

Placeholders: ``{mcp_url}``, ``{prompt_file}``, ``{output_file}``, ``{run_id}``. The same
values are in the environment as ``IRB_MCP_URL``, ``IRB_PROMPT_FILE``,
``IRB_OUTPUT_FILE`` and ``IRB_RUN_ID``.

The agent answers by calling ``submit_diagnosis`` (preferred), or by writing JSON to the
output file: ``{"diagnosis": {...}, "final_text": "...", "usage": [{...}]}``; every key is
optional. A diagnosis there is submitted on the agent's behalf by the runner.

Isolation: the subprocess starts in an empty scratch folder with a minimal environment
(``PATH``, ``HOME``, locale, temp dir, plus the variables named in ``pass_env``), so
harness credentials don't leak into it. It is still an ordinary process: an agent that can
read the file system could open the pack folder. Run untrusted agents in a sandbox that
can't see ``packs/`` (invariant 1; docs/ADAPTERS.md). On timeout or budget the process
group is terminated, then killed after ``stop_grace_seconds``.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import signal
import socket
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .base import AgentAdapter, AgentResult, AgentTask, McpEndpoint, Usage

PLACEHOLDERS = ("mcp_url", "prompt_file", "output_file", "run_id")
_BASE_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "SYSTEMROOT", "USERPROFILE")
_TAIL = 4000  # characters of stdout/stderr kept for the result


@dataclass(frozen=True)
class CommandConfig:
    command: tuple[str, ...]
    pass_env: tuple[str, ...] = ()
    name: str = "mcp-command"
    version: str = "0"
    stop_grace_seconds: float = 5.0
    describe: dict[str, Any] = field(default_factory=dict)  # extra card facts (model, ...)

    def __post_init__(self) -> None:
        if not self.command or not all(isinstance(a, str) and a for a in self.command):
            raise ValueError("command must be a non-empty list of strings")
        for arg in self.command:
            try:
                arg.format(**{k: "" for k in PLACEHOLDERS})
            except (KeyError, IndexError, ValueError) as e:
                raise ValueError(
                    f"command argument {arg!r}: unknown placeholder ({e}); "
                    f"use {', '.join('{' + p + '}' for p in PLACEHOLDERS)}"
                ) from None
        if not all(isinstance(n, str) and n for n in self.pass_env):
            raise ValueError("pass_env must be a list of environment variable names")
        if self.stop_grace_seconds < 0:
            raise ValueError("stop_grace_seconds must be >= 0")

    @classmethod
    def from_config(cls, config: dict[str, Any] | None) -> CommandConfig:
        config = dict(config or {})
        unknown = set(config) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError(f"mcp-command adapter: unknown keys {sorted(unknown)}")
        if "command" not in config:
            raise ValueError("mcp-command adapter: agent.command is required")
        for key in ("command", "pass_env"):
            if key in config:
                if not isinstance(config[key], list):
                    raise ValueError(f"{key} must be a list")
                config[key] = tuple(config[key])
        if not isinstance(config.get("describe", {}), dict):
            raise ValueError("describe must be a mapping")  # noqa: TRY004 - callers catch ValueError
        return cls(**config)


class _HttpServer:
    """The run's in-process MCP server, on an ephemeral localhost port by default. Agents
    that run elsewhere (a container stack) need a fixed ``port`` and the ``public_host``
    they reach this machine by."""

    def __init__(
        self, server: Any, host: str = "127.0.0.1", port: int = 0, public_host: str | None = None
    ) -> None:
        import uvicorn

        app = server.streamable_http_app()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind((host, port))
        self.url = f"http://{public_host or host}:{self._sock.getsockname()[1]}/mcp"
        self._server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="on"))
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self._task = asyncio.ensure_future(self._server.serve(sockets=[self._sock]))
        while not self._server.started:
            if self._task.done():
                self._task.result()  # raises the startup error
                raise RuntimeError("MCP HTTP server stopped during startup")
            await asyncio.sleep(0.01)

    async def stop(self) -> None:
        if self._task is None:
            self._sock.close()
            return
        self._server.should_exit = True
        with contextlib.suppress(Exception, asyncio.CancelledError):
            await asyncio.wait_for(asyncio.shield(self._task), timeout=5)
        if not self._task.done():
            self._task.cancel()
        self._sock.close()


def _tail(path: Path, limit: int = _TAIL) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return text[-limit:]


def _usage(raw: Any) -> list[Usage]:
    if not isinstance(raw, list):
        raise ValueError("output file: usage must be a list")  # noqa: TRY004 - callers catch ValueError
    fields = set(Usage.__dataclass_fields__)
    out = []
    for u in raw:
        if not isinstance(u, dict) or set(u) - fields:
            raise ValueError(f"output file: usage entries take {sorted(fields)}")
        out.append(Usage(**u))
    return out


class CommandAdapter(AgentAdapter):
    name = "mcp-command"
    version = "1"
    config_type = CommandConfig
    stdout_limit = _TAIL  # characters of stdout kept; adapters that parse stdout raise it

    def __init__(self, config: CommandConfig) -> None:
        self.config = config
        self._proc: asyncio.subprocess.Process | None = None
        self._tool_names: list[str] = []  # the run server's tools, for adapters that list them

    def describe(self) -> dict[str, Any]:
        command = list(self.config.command)
        return {
            **super().describe(),
            "agent_name": self.config.name,
            "agent_version": self.config.version,
            "command": command,
            "command_sha256": hashlib.sha256(json.dumps(command).encode()).hexdigest(),
            "pass_env": sorted(self.config.pass_env),  # names only, never values
            **{k: v for k, v in sorted(self.config.describe.items())},
        }

    def _env(self, values: dict[str, str]) -> dict[str, str]:
        env = {k: os.environ[k] for k in (*_BASE_ENV, *self.config.pass_env) if k in os.environ}
        env.update({f"IRB_{k.upper()}": v for k, v in values.items()})
        return env

    def _prepare(self, work: Path, values: dict[str, str]) -> None:
        """Hook for subclasses: write files into the scratch folder before the agent starts
        (a config file, say) and add values for placeholders. The base adapter needs none."""

    def _argv(self, values: dict[str, str]) -> list[str]:
        return [arg.format(**values) for arg in self.config.command]

    async def investigate(self, task: AgentTask, endpoint: McpEndpoint) -> AgentResult:
        if endpoint.server is None:
            raise ValueError("mcp-command adapter needs an in-process server to expose")
        self._tool_names = [t.name for t in await endpoint.server.list_tools()]
        http = _HttpServer(endpoint.server)
        with tempfile.TemporaryDirectory(prefix="irb-agent-") as scratch:
            work = Path(scratch)
            prompt = work / "prompt.md"
            prompt.write_text(task.message() + "\n", encoding="utf-8")
            output = work / "answer.json"
            stdout, stderr = work / ".stdout", work / ".stderr"
            try:
                await http.start()
                values = {
                    "mcp_url": http.url,
                    "prompt_file": str(prompt),
                    "output_file": str(output),
                    "run_id": task.run_id,
                }
                self._prepare(work, values)
                argv = self._argv(values)
                with stdout.open("wb") as out, stderr.open("wb") as err:
                    self._proc = await asyncio.create_subprocess_exec(
                        *argv,
                        cwd=scratch,
                        env=self._env(values),
                        stdin=asyncio.subprocess.DEVNULL,
                        stdout=out,
                        stderr=err,
                        start_new_session=sys.platform != "win32",
                    )
                    try:
                        code = await self._proc.wait()
                    except asyncio.CancelledError:
                        await self._terminate()
                        raise
                    finally:
                        self._proc = None
            except FileNotFoundError as e:
                return AgentResult(status="error", error=f"agent command not found: {e.filename}")
            finally:
                await http.stop()
            return self._result(code, output, _tail(stdout, self.stdout_limit), _tail(stderr))

    def _result(self, code: int, output: Path, stdout: str, stderr: str) -> AgentResult:
        meta: dict[str, Any] = {"exit_code": code}
        if stderr:
            meta["stderr_tail"] = stderr
        answer: dict[str, Any] = {}
        if output.is_file():
            try:
                answer = json.loads(output.read_text(encoding="utf-8"))
                if not isinstance(answer, dict):
                    raise ValueError("output file must hold a JSON object")  # noqa: TRY004 - callers catch ValueError
                usage = _usage(answer.get("usage", []))
            except ValueError as e:
                return AgentResult(status="error", error=f"bad output file: {e}", meta=meta)
        else:
            usage = []
        text = answer.get("final_text") or stdout or None
        if code != 0:
            error = f"agent exited with code {code}" + (f": {stderr[-500:]}" if stderr else "")
            return AgentResult(status="error", final_text=text, usage=usage, error=error, meta=meta)
        return AgentResult(
            status="finished",
            final_text=text,
            diagnosis=answer.get("diagnosis"),
            usage=usage,
            meta=meta,
        )

    async def _terminate(self) -> None:
        proc = self._proc
        if proc is None or proc.returncode is not None:
            return
        self._signal(proc, signal.SIGTERM)
        try:
            await asyncio.wait_for(proc.wait(), timeout=self.config.stop_grace_seconds)
        except (TimeoutError, asyncio.TimeoutError):
            self._signal(proc, getattr(signal, "SIGKILL", signal.SIGTERM))
            with contextlib.suppress(Exception):
                await asyncio.wait_for(proc.wait(), timeout=5)

    @staticmethod
    def _signal(proc: asyncio.subprocess.Process, sig: int) -> None:
        with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
            if sys.platform != "win32":
                os.killpg(proc.pid, sig)  # the whole group: agents spawn helpers
            else:
                proc.send_signal(sig)

    async def stop(self) -> None:
        await self._terminate()

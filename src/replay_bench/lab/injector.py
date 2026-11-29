"""Fault injector (IRB-603): breaks the lab on purpose, and records everything it did.

What it can do:

- **flag**: set an OpenTelemetry Demo flag's ``defaultVariant`` in the flagd file (flagd
  watches the file and picks the change up).
- **docker**: ``stop``, ``pause``, ``restart``, ``cpu_limit`` (``docker update --cpus``) or
  ``memory_limit`` (``docker update --memory``) on the target service's container.
- **config**: recreate the target service with extra environment variables, through a
  Compose override file.
- **decoys**: harmless changes (optionally a harmless flag flip) that look like suspects.

Safety boundaries (ADR 0005):

- Every container action first resolves the service's container *inside the configured
  Compose project* (by the ``com.docker.compose.project`` label) and refuses anything else.
- Dry run plans the actions without running a single command or request.
- Every action is recorded (command, time, outcome) with an undo step where one exists.
- Only *changes* are written as Grafana annotations (decoys and the fault's change-log
  entry): capture turns annotations into ``changes.json``, so a fault meant to leave no
  trace in the change log gets no annotation. It is in the run record only.
- The Grafana token is sent in a header and never recorded.
"""

from __future__ import annotations

import json
import subprocess
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

import yaml

from ..scenario import Scenario
from .config import LabConfig

ANNOTATION_TAG = "irb-change"  # capture (IRB-604) reads annotations with this tag


class LabError(RuntimeError):
    pass


class Runner(Protocol):
    def __call__(self, args: Sequence[str]) -> str: ...


class Http(Protocol):
    def __call__(
        self, method: str, url: str, body: dict[str, Any], headers: dict[str, str]
    ) -> Any: ...


def subprocess_runner(args: Sequence[str]) -> str:
    """Run a command without a shell; raise LabError with its stderr on failure."""
    proc = subprocess.run(list(args), capture_output=True, text=True, check=False, timeout=120)
    if proc.returncode != 0:
        raise LabError(f"{' '.join(args[:3])} failed: {proc.stderr.strip()[:500]}")
    return proc.stdout


def urllib_http(method: str, url: str, body: dict[str, Any], headers: dict[str, str]) -> Any:
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(), method=method, headers=headers
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read() or b"null")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class Action:
    kind: str  # flag | docker | config | annotation | lookup
    description: str
    command: list[str] | None = None
    request: dict[str, Any] | None = None  # method, url, body (never headers)
    undo: dict[str, Any] | None = None
    at: str | None = None
    outcome: str = "planned"  # planned | done | failed | undone | skipped
    error: str | None = None
    undo_of: str | None = None  # "at" of the action this one undoes


@dataclass
class InjectionResult:
    at: datetime | None
    actions: list[Action] = field(default_factory=list)


class FaultInjector:
    def __init__(
        self,
        config: LabConfig,
        runner: Runner = subprocess_runner,
        http: Http = urllib_http,
        clock: Callable[[], datetime] = _utcnow,
        dry_run: bool = False,
        record_path: str | Path | None = None,
        runtime_dir: str | Path = ".lab-runtime",
    ) -> None:
        self.config = config
        self.runner = runner
        self.http = http
        self.clock = clock
        self.dry_run = dry_run
        self.record_path = Path(record_path) if record_path else None
        self.runtime_dir = Path(runtime_dir)
        self.actions: list[Action] = []

    # -- recording ----------------------------------------------------------------------

    def _do(self, action: Action, fn: Callable[[], Any] | None) -> Any:
        action.at = _iso(self.clock())
        result = None
        if self.dry_run or fn is None:
            action.outcome = "planned"
        else:
            try:
                result = fn()
            except Exception as e:
                action.outcome, action.error = "failed", str(e)[:500]
                self._record(action)
                raise
            action.outcome = "done"
        self._record(action)
        return result

    def _record(self, action: Action) -> None:
        self.actions.append(action)
        if self.record_path is not None:
            self.record_path.parent.mkdir(parents=True, exist_ok=True)
            with self.record_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"dry_run": self.dry_run, **asdict(action)}) + "\n")

    def _run(self, kind: str, description: str, args: list[str], undo=None, undo_of=None) -> str:
        action = Action(kind, description, command=args, undo=undo, undo_of=undo_of)
        return self._do(action, lambda: self.runner(args)) or ""

    def note(self, kind: str, description: str) -> Action:
        """Record something observed (a symptom check, a wait) without acting."""
        action = Action(kind, description, at=_iso(self.clock()), outcome="done")
        self._record(action)
        return action

    # -- safety -------------------------------------------------------------------------

    def container_for(self, service: str) -> str:
        """The container id of ``service`` in the lab's Compose project. Refuses anything
        that isn't labelled with that project."""
        project = self.config.compose_project
        if self.dry_run:
            return f"<{project}/{service}>"
        out = self.runner(
            [
                self.config.container_cli, "ps", "-a",
                "--filter", f"label=com.docker.compose.project={project}",
                "--filter", f"label=com.docker.compose.service={service}",
                "--format", '{{.ID}} {{.Label "com.docker.compose.project"}}',
            ]
        )  # fmt: skip
        rows = [line.split() for line in out.splitlines() if line.strip()]
        rows = [r for r in rows if len(r) == 2 and r[1] == project]
        if not rows:
            raise LabError(f"no container for service {service!r} in Compose project {project!r}")
        if len(rows) > 1:
            raise LabError(f"service {service!r} has {len(rows)} containers; scale it to one")
        return rows[0][0]

    # -- flags --------------------------------------------------------------------------

    def set_flag(self, flag: str, variant: Any, why: str, undo_of: str | None = None) -> Action:
        path = self.config.flagd_file
        if path is None:
            raise LabError("flag faults need flagd_file in the lab config")
        if self.dry_run and not path.is_file():
            action = Action("flag", f"{why}: flag {flag} -> {variant} (flagd file not checked)")
            self._do(action, None)
            return action
        data = json.loads(path.read_text(encoding="utf-8"))
        spec = (data.get("flags") or {}).get(flag)
        if spec is None:
            raise LabError(f"flag {flag!r} not in {path.name}")
        variant = str(variant) if not isinstance(variant, bool) else ("on" if variant else "off")
        if variant not in (spec.get("variants") or {}):
            raise LabError(f"flag {flag!r} has no variant {variant!r}")
        previous = spec.get("defaultVariant")

        def write() -> None:
            spec["defaultVariant"] = variant
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            tmp.replace(path)

        action = Action(
            "flag",
            f"{why}: flag {flag} {previous} -> {variant}",
            undo=None if undo_of else {"kind": "flag", "flag": flag, "variant": previous},
            undo_of=undo_of,
        )
        self._do(action, write)
        return action

    # -- docker -------------------------------------------------------------------------

    def docker_action(self, service: str, action: str, limit: str | None, why: str) -> Action:
        cli = self.config.container_cli
        cid = self.container_for(service)
        undo: dict[str, Any] | None = None
        if action == "stop":
            args, undo = (
                [cli, "stop", cid],
                {"kind": "docker", "args": [cli, "start", cid]},
            )
        elif action == "pause":
            args, undo = (
                [cli, "pause", cid],
                {"kind": "docker", "args": [cli, "unpause", cid]},
            )
        elif action == "restart":
            args = [cli, "restart", cid]
        elif action in ("cpu_limit", "memory_limit"):
            if not limit:
                raise LabError(f"{action} needs a limit")
            undo = self._limits_undo(cid)
            if action == "cpu_limit":
                args = [cli, "update", "--cpus", limit, cid]
            else:
                args = [cli, "update", "--memory", limit, "--memory-swap", limit, cid]
        else:
            raise LabError(f"unknown docker action {action!r}")
        self._run("docker", f"{why}: {action} {service}", args, undo)
        return self.actions[-1]

    def _limits_undo(self, cid: str) -> dict[str, Any] | None:
        cli = self.config.container_cli
        if self.dry_run:
            return {"kind": "docker", "args": [cli, "update", "<previous limits>", cid]}
        raw = self.runner([cli, "inspect", "--format", "{{json .HostConfig}}", cid])
        host = json.loads(raw or "{}")
        cpus = (host.get("NanoCpus") or 0) / 1e9
        mem = host.get("Memory") or 0
        args = [cli, "update", "--cpus", f"{cpus:g}" if cpus else "0"]
        if mem:
            args += ["--memory", str(mem), "--memory-swap", str(host.get("MemorySwap") or mem)]
        return {"kind": "docker", "args": [*args, cid]}

    # -- config redeploy ----------------------------------------------------------------

    def redeploy(self, service: str, env: dict[str, str], why: str) -> Action:
        if not self.config.compose_files:
            raise LabError("config faults need compose_files in the lab config")
        override = self.runtime_dir / f"override-{service}.yaml"
        content = {"services": {service: {"environment": dict(sorted(env.items()))}}}
        base = [*self.config.compose_command, "-p", self.config.compose_project]
        for f in self.config.compose_files:
            base += ["-f", f]
        args = [*base, "-f", str(override), "up", "-d", "--no-deps", "--force-recreate", service]
        undo_args = [*base, "up", "-d", "--no-deps", "--force-recreate", service]

        def go() -> str:
            self.runtime_dir.mkdir(parents=True, exist_ok=True)
            override.write_text(yaml.safe_dump(content, sort_keys=True), encoding="utf-8")
            return self.runner(args)

        action = Action(
            "config",
            f"{why}: recreate {service} with {', '.join(sorted(env)) or 'no'} overrides",
            command=args,
            undo={"kind": "docker", "args": undo_args},
        )
        self._do(action, go)
        return action

    # -- annotations --------------------------------------------------------------------

    def annotate(self, at: datetime, service: str, change_type: str, text: str) -> Action:
        if not self.config.annotations:
            action = Action("annotation", f"change on {service}: {text} (annotations off)")
            action.at = _iso(self.clock())
            action.outcome = "skipped"
            self._record(action)
            return action
        if not self.config.grafana_url:
            raise LabError("changes are written as Grafana annotations: set grafana_url")
        url = f"{self.config.grafana_url}/api/annotations"
        body = {
            "time": int(at.timestamp() * 1000),
            "tags": [ANNOTATION_TAG, f"service:{service}", f"type:{change_type}"],
            "text": text,
        }
        headers = {"Content-Type": "application/json"}
        if self.config.grafana_token:
            headers["Authorization"] = f"Bearer {self.config.grafana_token}"
        action = Action(
            "annotation",
            f"change on {service}: {text}",
            request={"method": "POST", "url": url, "body": body},
        )
        self._do(action, lambda: self.http("POST", url, body, headers))
        return action

    # -- scenario steps -----------------------------------------------------------------

    def inject_fault(self, scenario: Scenario) -> InjectionResult:
        """Inject the scenario's fault now, plus its change-log annotation if it has one."""
        f = scenario.fault
        start = len(self.actions)
        at = self.clock()
        if f["kind"] == "flag":
            self.set_flag(f["flag"], f.get("variant", "on"), "fault")
        elif f["kind"] == "docker":
            self.docker_action(f["target"], f["action"], f.get("limit"), "fault")
        else:
            self.redeploy(f["target"], f.get("env") or {}, "fault")
        if "change" in f:
            self.annotate(at, f["target"], f["change"]["type"], f["change"]["description"])
        return InjectionResult(at, self.actions[start:])

    def apply_decoy(self, decoy: dict[str, Any]) -> InjectionResult:
        """A decoy: always an annotation; a harmless flag flip if the decoy names one."""
        start = len(self.actions)
        at = self.clock()
        if "flag" in decoy:
            self.set_flag(decoy["flag"], decoy.get("variant", "on"), "decoy")
        self.annotate(at, decoy["service"], decoy["type"], decoy["description"])
        return InjectionResult(at, self.actions[start:])

    def undo_all(self) -> list[Action]:
        """Undo every completed action of this injector that has an undo step, newest
        first. Each is undone once."""
        todo = [a for a in self.actions if a.outcome == "done" and a.undo]
        return self._undo(todo)

    def undo_record(self, path: str | Path) -> list[Action]:
        """Undo the completed actions in a run record written by an earlier process,
        skipping any that the record shows were already undone."""
        entries = [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines()]
        live = [e for e in entries if not e.get("dry_run")]
        undone = {e["undo_of"] for e in live if e.get("undo_of") and e.get("outcome") == "done"}
        todo = []
        for e in live:
            if e.get("outcome") == "done" and e.get("undo") and e.get("at") not in undone:
                e.pop("dry_run", None)
                todo.append(Action(**e))
        return self._undo(todo)

    def _undo(self, todo: list[Action]) -> list[Action]:
        undone = []
        for action in reversed(todo):
            u = action.undo
            if u["kind"] == "flag":
                if u.get("variant") is None:
                    continue
                undone.append(self.set_flag(u["flag"], u["variant"], "undo", undo_of=action.at))
            else:
                self._run(
                    "docker", f"undo: {action.description}", list(u["args"]), undo_of=action.at
                )
                undone.append(self.actions[-1])
            if not self.dry_run:
                action.outcome = "undone"
        return undone


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

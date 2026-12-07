"""Lab stack (IRB-601b): the OpenTelemetry Demo wired to a Grafana stack, for `bench lab up/down`.

The ``stack:`` section of ``lab.yaml`` names an OpenTelemetry Demo checkout and where its
telemetry goes::

    stack:
      demo_dir: ../opentelemetry-demo     # a checkout of the demo (tested: 3.1.0)
      demo_files: [compose.yaml]          # add compose.full.yaml for Kafka, accounting, fraud-detection
      demo_version: "3.1.0"               # image tag to run (default: the checkout's .env)
      backend: bundled                    # bundled: grafana/otel-lgtm in the same project
                                          # external: a stack you run; set otlp_endpoint
      otlp_endpoint: http://lgtm:4318     # where the demo's collector sends OTLP/HTTP

Nothing in the demo checkout is edited. ``bench lab up`` writes three files into a
git-ignored runtime folder (``.lab-runtime/`` next to ``lab.yaml``):

- ``otelcol-lab.yml``: the collector's extras layer (the demo's own seam for this), adding
  one OTLP/HTTP exporter to the traces, metrics and logs pipelines;
- ``compose.lab.yaml``: a Compose overlay that mounts that file into the collector and, for
  the bundled backend, adds the ``lgtm`` service with its ports on 127.0.0.1;
- ``lab.env``: the pinned demo image tag, read after the demo's own ``.env``.

The lab config then derives ``compose_files``, ``compose_command`` (with the env files),
``flagd_file`` and, for the bundled backend, ``grafana_url`` from this section, so every
later redeploy by the injector uses exactly what ``up`` used.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

DEMO_FILES = ("compose.yaml", "compose.full.yaml")
BACKENDS = ("bundled", "external")
LGTM_IMAGE = "grafana/otel-lgtm:0.42.0"
LGTM_SERVICE = "lgtm"
LGTM_PORTS = {"grafana": 3000, "prometheus": 9090, "loki": 3100, "tempo": 3200}
EXPORTER = "otlp_http/lab"
RUNTIME_DIR = ".lab-runtime"
_KEYS = {
    "demo_dir",
    "demo_files",
    "demo_version",
    "backend",
    "otlp_endpoint",
    "lgtm_image",
    "lgtm_memory",
    "bind_address",
    "runtime_dir",
}


class StackConfigError(ValueError):
    pass


@dataclass(frozen=True)
class StackConfig:
    demo_dir: Path
    demo_files: tuple[str, ...] = ("compose.yaml",)
    demo_version: str | None = None
    backend: str = "bundled"
    otlp_endpoint: str = f"http://{LGTM_SERVICE}:4318"
    lgtm_image: str = LGTM_IMAGE
    lgtm_memory: str = "2g"
    bind_address: str = "127.0.0.1"
    runtime_dir: Path = field(default=Path(RUNTIME_DIR))

    @classmethod
    def from_mapping(cls, data: Any, base_dir: Path) -> StackConfig:
        if not isinstance(data, dict):
            raise StackConfigError("stack must be a mapping")
        unknown = set(data) - _KEYS
        if unknown:
            raise StackConfigError(f"unknown stack keys {sorted(unknown)}")
        demo = data.get("demo_dir")
        if not isinstance(demo, str) or not demo.strip():
            raise StackConfigError("stack.demo_dir is required: an OpenTelemetry Demo checkout")
        files = data.get("demo_files", ["compose.yaml"])
        if (
            not isinstance(files, list)
            or "compose.yaml" not in files
            or not set(files) <= set(DEMO_FILES)
            or len(set(files)) != len(files)
        ):
            raise StackConfigError(
                f"stack.demo_files must include compose.yaml and may add only {DEMO_FILES[1:]}"
                " (the demo's observability file replaces the exporters the lab adds)"
            )
        files = sorted(files, key=DEMO_FILES.index)
        version = data.get("demo_version")
        if version is not None and (not isinstance(version, str | int | float) or not version):
            raise StackConfigError("stack.demo_version must be an image tag such as '3.1.0'")
        backend = data.get("backend", "bundled")
        if backend not in BACKENDS:
            raise StackConfigError(f"stack.backend must be one of {list(BACKENDS)}")
        endpoint = data.get("otlp_endpoint")
        if backend == "external" and not endpoint:
            raise StackConfigError(
                "stack.otlp_endpoint is required with backend: external (your collector's "
                "OTLP/HTTP endpoint, reachable from the demo's containers)"
            )
        endpoint = endpoint or f"http://{LGTM_SERVICE}:4318"
        if not str(endpoint).startswith(("http://", "https://")):
            raise StackConfigError("stack.otlp_endpoint must be an http(s) URL")
        for key in ("lgtm_image", "lgtm_memory", "bind_address", "runtime_dir"):
            if key in data and (not isinstance(data[key], str) or not data[key].strip()):
                raise StackConfigError(f"stack.{key} must be a non-empty string")
        return cls(
            demo_dir=_resolve(base_dir, demo),
            demo_files=tuple(files),
            demo_version=str(version) if version is not None else None,
            backend=backend,
            otlp_endpoint=str(endpoint).rstrip("/"),
            lgtm_image=data.get("lgtm_image", LGTM_IMAGE),
            lgtm_memory=data.get("lgtm_memory", "2g"),
            bind_address=data.get("bind_address", "127.0.0.1"),
            runtime_dir=_resolve(base_dir, data.get("runtime_dir", RUNTIME_DIR)),
        )

    # -- derived paths -----------------------------------------------------------------

    @property
    def overlay_file(self) -> Path:
        return self.runtime_dir / "compose.lab.yaml"

    @property
    def collector_file(self) -> Path:
        return self.runtime_dir / "otelcol-lab.yml"

    @property
    def env_file(self) -> Path:
        return self.runtime_dir / "lab.env"

    @property
    def flagd_file(self) -> Path:
        return self.demo_dir / "src" / "flagd" / "demo.flagd.json"

    def compose_files(self) -> tuple[str, ...]:
        return (*(str(self.demo_dir / f) for f in self.demo_files), str(self.overlay_file))

    def env_files(self) -> tuple[str, ...]:
        """The demo's env files in its own order, then ours (later files win)."""
        demo = [self.demo_dir / ".env", self.demo_dir / ".env.override"]
        return (*(str(p) for p in demo if p.is_file()), str(self.env_file))

    def compose_command(self, base: Sequence[str]) -> tuple[str, ...]:
        args = [*base]
        for f in self.env_files():
            args += ["--env-file", f]
        return tuple(args)

    def urls(self) -> dict[str, str]:
        """Host URLs of the bundled backend (empty for an external one)."""
        if self.backend != "bundled":
            return {}
        return {k: f"http://{self.bind_address}:{p}" for k, p in LGTM_PORTS.items()}

    # -- rendered files ----------------------------------------------------------------

    def render(self) -> dict[Path, str]:
        """The files ``up`` writes, path to text. Deterministic for a given config."""
        return {
            self.collector_file: _dump(self.collector_extras(), "the demo collector's extras"),
            self.overlay_file: _dump(self.overlay(), "the Compose overlay"),
            self.env_file: self.env_text(),
        }

    def collector_extras(self) -> dict[str, Any]:
        # The collector merges config files but replaces lists, so each pipeline's exporters
        # are given in full: the demo's base only has `debug` (and span_metrics for traces).
        # `debug` is dropped so the collector's own log stays readable.
        return {
            "exporters": {EXPORTER: {"endpoint": self.otlp_endpoint}},
            "service": {
                "pipelines": {
                    "traces": {"exporters": ["span_metrics", EXPORTER]},
                    "metrics": {"exporters": [EXPORTER]},
                    "logs": {"exporters": [EXPORTER]},
                }
            },
        }

    def overlay(self) -> dict[str, Any]:
        collector: dict[str, Any] = {
            "volumes": [f"{self.collector_file}:/etc/otelcol-config-extras.yml:ro"]
        }
        doc: dict[str, Any] = {"services": {"otel-collector": collector}}
        if self.backend == "bundled":
            collector["depends_on"] = {LGTM_SERVICE: {"condition": "service_started"}}
            doc["services"][LGTM_SERVICE] = {
                "image": self.lgtm_image,
                "restart": "unless-stopped",
                "ports": [f"{self.bind_address}:{p}:{p}" for p in LGTM_PORTS.values()],
                "volumes": ["lgtm-data:/data"],
                "deploy": {"resources": {"limits": {"memory": self.lgtm_memory}}},
            }
            doc["volumes"] = {"lgtm-data": {}}
        return doc

    def env_text(self) -> str:
        lines = ["# Written by bench lab up. Read after the demo's own .env."]
        if self.demo_version:
            # The image tag only. The demo's .env has already expanded IMAGE_VERSION into
            # OTEL_RESOURCE_ATTRIBUTES, so overriding it here would change nothing visible.
            lines.append(f"DEMO_VERSION={self.demo_version}")
        return "\n".join(lines) + "\n"

    def problems(self) -> list[str]:
        """What is missing from the demo checkout for ``up`` to work."""
        out = []
        if not self.demo_dir.is_dir():
            return [f"stack.demo_dir {self.demo_dir} is not a folder"]
        for f in (*self.demo_files, ".env"):
            if not (self.demo_dir / f).is_file():
                out.append(f"{self.demo_dir / f} is missing: is demo_dir a demo checkout?")
        if not self.flagd_file.is_file():
            out.append(f"{self.flagd_file} is missing: flag faults need it")
        return out


def _resolve(base: Path, value: str) -> Path:
    p = Path(value).expanduser()
    return (p if p.is_absolute() else base / p).resolve()


def _dump(doc: dict[str, Any], what: str) -> str:
    head = f"# {what}, written by bench lab up from lab.yaml's stack section. Don't edit.\n"
    return head + yaml.safe_dump(doc, sort_keys=False)


# -- up / down ---------------------------------------------------------------------------

Runner = Callable[[Sequence[str]], int]


def stream_runner(args: Sequence[str]) -> int:
    """Run a command with its output going to the terminal (image pulls take minutes)."""
    return subprocess.run(list(args), check=False).returncode


@dataclass
class StackPlan:
    files: dict[Path, str]
    commands: list[list[str]]


def compose_base(compose_command: Sequence[str], project: str, files: Sequence[str]) -> list[str]:
    args = [*compose_command, "-p", project]
    for f in files:
        args += ["-f", f]
    return args


def plan_up(lab: Any) -> StackPlan:
    stack = _stack_of(lab)
    base = compose_base(lab.compose_command, lab.compose_project, lab.compose_files)
    return StackPlan(files=stack.render(), commands=[[*base, "up", "-d"]])


def plan_down(lab: Any, volumes: bool = False) -> StackPlan:
    _stack_of(lab)
    base = compose_base(lab.compose_command, lab.compose_project, lab.compose_files)
    return StackPlan(files={}, commands=[[*base, "down", *(["--volumes"] if volumes else [])]])


def execute(plan: StackPlan, runner: Runner = stream_runner) -> int:
    """Write the plan's files, then run its commands; stop at the first failure."""
    for path, text in plan.files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    for cmd in plan.commands:
        code = runner(cmd)
        if code != 0:
            return code
    return 0


def _stack_of(lab: Any) -> StackConfig:
    if getattr(lab, "stack", None) is None:
        raise StackConfigError(
            "bench lab up/down need a stack section in the lab config (docs/LAB-GUIDE.md); "
            "start an existing stack with its own tooling"
        )
    return lab.stack

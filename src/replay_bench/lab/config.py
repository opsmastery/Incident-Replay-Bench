"""Lab configuration: which Compose project the lab may touch, and where its stack is.

Read from a YAML file (no secrets) plus environment variables for credentials::

    # lab.yaml
    compose_project: otel-demo          # the ONLY project the lab may act on
    compose_files: [/path/to/opentelemetry-demo/docker-compose.yml]
    flagd_file: /path/to/opentelemetry-demo/src/flagd/demo.flagd.json
    grafana_url: http://mac-mini.local:3000
    container_cli: docker               # or podman (default docker)
    compose_command: [docker, compose]  # or [podman, compose]
    annotations: true                   # false: don't write changes to Grafana (read-only
                                        # token); the pack's changes.json comes from the scenario
    stack: {demo_dir: ../opentelemetry-demo}   # optional: bench lab up/down (lab/stack.py);
                                        # compose_files, flagd_file and grafana_url then come
                                        # from it

    GRAFANA_TOKEN=...   # service account token, env only (never in a file or a pack)
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .stack import StackConfig, StackConfigError

_KEYS = {
    "compose_project",
    "compose_files",
    "flagd_file",
    "grafana_url",
    "container_cli",
    "compose_command",
    "annotations",
    "stack",
}
CLIS = ("docker", "podman")
TOKEN_ENV = "GRAFANA_TOKEN"


class LabConfigError(ValueError):
    pass


@dataclass(frozen=True)
class LabConfig:
    compose_project: str
    compose_files: tuple[str, ...] = ()
    flagd_file: Path | None = None
    grafana_url: str | None = None
    grafana_token: str | None = field(default=None, repr=False)  # never printed or recorded
    container_cli: str = "docker"
    compose_command: tuple[str, ...] = ("docker", "compose")
    annotations: bool = True
    stack: StackConfig | None = None

    @classmethod
    def from_mapping(
        cls,
        data: dict[str, Any],
        env: dict[str, str] | None = None,
        base_dir: str | Path | None = None,
    ) -> LabConfig:
        """``base_dir`` resolves relative paths in ``stack`` (default: the working folder)."""
        env = os.environ if env is None else env
        if not isinstance(data, dict):
            raise LabConfigError("lab config must be a mapping")
        if any(w in str(k).lower() for k in data for w in ("token", "password", "secret", "key")):
            raise LabConfigError(f"credentials go in the {TOKEN_ENV} environment variable")
        unknown = set(data) - _KEYS
        if unknown:
            raise LabConfigError(f"unknown lab config keys {sorted(unknown)}")
        project = data.get("compose_project")
        if not isinstance(project, str) or not project.strip():
            raise LabConfigError("compose_project is required: the lab acts on nothing else")
        files = data.get("compose_files") or []
        if not isinstance(files, list) or not all(isinstance(f, str) for f in files):
            raise LabConfigError("compose_files must be a list of paths")
        url = data.get("grafana_url")
        if url is not None and not str(url).startswith(("http://", "https://")):
            raise LabConfigError("grafana_url must be an http(s) URL")
        flagd = data.get("flagd_file")
        cli = data.get("container_cli", "docker")
        if cli not in CLIS:
            raise LabConfigError(f"container_cli must be one of {list(CLIS)}")
        compose = data.get("compose_command", [cli, "compose"])
        if (
            not isinstance(compose, list)
            or not compose
            or not all(isinstance(c, str) and c for c in compose)
            or compose[0] not in (*CLIS, "docker-compose", "podman-compose")
        ):
            raise LabConfigError(
                "compose_command must be a list starting with docker, podman, docker-compose "
                "or podman-compose"
            )
        annotations = data.get("annotations", True)
        if not isinstance(annotations, bool):
            raise LabConfigError("annotations must be true or false")
        stack = None
        if data.get("stack") is not None:
            if files:
                raise LabConfigError(
                    "compose_files comes from the stack section; leave it out of the lab config"
                )
            try:
                stack = StackConfig.from_mapping(data["stack"], Path(base_dir or "."))
            except StackConfigError as e:
                raise LabConfigError(str(e)) from None
            files = list(stack.compose_files())
            compose = list(stack.compose_command(compose))
            flagd = flagd or str(stack.flagd_file)
            if url is None and stack.backend == "bundled":
                url = stack.urls()["grafana"]
        return cls(
            compose_project=project.strip(),
            compose_files=tuple(files),
            flagd_file=Path(flagd) if flagd else None,
            grafana_url=str(url).rstrip("/") if url else None,
            grafana_token=env.get(TOKEN_ENV) or None,
            container_cli=cli,
            compose_command=tuple(compose),
            annotations=annotations,
            stack=stack,
        )

    @classmethod
    def load(cls, path: str | Path, env: dict[str, str] | None = None) -> LabConfig:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        return cls.from_mapping(data, env, base_dir=Path(path).resolve().parent)

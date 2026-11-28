"""Lab configuration: which Compose project the lab may touch, and where its stack is.

Read from a YAML file (no secrets) plus environment variables for credentials::

    # lab.yaml
    compose_project: otel-demo          # the ONLY project the lab may act on
    compose_files: [/path/to/opentelemetry-demo/docker-compose.yml]
    flagd_file: /path/to/opentelemetry-demo/src/flagd/demo.flagd.json
    grafana_url: http://mac-mini.local:3000

    GRAFANA_TOKEN=...   # service account token, env only (never in a file or a pack)
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

_KEYS = {"compose_project", "compose_files", "flagd_file", "grafana_url"}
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

    @classmethod
    def from_mapping(cls, data: dict[str, Any], env: dict[str, str] | None = None) -> LabConfig:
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
        return cls(
            compose_project=project.strip(),
            compose_files=tuple(files),
            flagd_file=Path(flagd) if flagd else None,
            grafana_url=str(url).rstrip("/") if url else None,
            grafana_token=env.get(TOKEN_ENV) or None,
        )

    @classmethod
    def load(cls, path: str | Path, env: dict[str, str] | None = None) -> LabConfig:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        return cls.from_mapping(data, env)

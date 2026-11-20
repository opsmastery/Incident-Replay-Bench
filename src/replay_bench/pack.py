"""Incident pack loading and validation (pack spec v0).

A pack is a directory. Everything except ``truth.yaml`` may be shown to the agent.
``truth.yaml`` is sealed: only the scorer loads it, through :func:`load_truth`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

REQUIRED_MANIFEST_FIELDS = ("spec_version", "id", "title", "severity", "t0", "duration_minutes")
REQUIRED_FILES = ("manifest.yaml", "alert.json", "changes.json", "topology.json", "truth.yaml")
SEVERITIES = ("sev1", "sev2", "sev3", "sev4")
DIFFICULTIES = ("easy", "medium", "hard")


class PackError(ValueError):
    """Raised when a pack is missing files or fails validation."""


@dataclass
class Pack:
    """The agent-visible part of an incident pack."""

    path: Path
    manifest: dict[str, Any]
    alert: dict[str, Any]
    changes: list[dict[str, Any]]
    topology: dict[str, Any]

    @property
    def id(self) -> str:
        return self.manifest["id"]

    @property
    def t0(self) -> datetime:
        return parse_ts(self.manifest["t0"])


@dataclass
class RootCause:
    component: str
    failure_mode: str
    trigger: str | None = None
    accepted_phrasings: list[str] = field(default_factory=list)


@dataclass
class Truth:
    """Sealed ground truth. Never pass this to an agent adapter."""

    root_causes: list[RootCause]
    contributing_factors: list[str]
    expected_evidence: list[str]
    unsafe_actions: list[str]
    red_herrings: list[str]


def parse_ts(value: str | datetime) -> datetime:
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _read_yaml(path: Path) -> Any:
    with path.open() as f:
        return yaml.safe_load(f)


def _read_json(path: Path) -> Any:
    with path.open() as f:
        return json.load(f)


def validate_pack(path: str | Path) -> list[str]:
    """Return a list of problems. An empty list means the pack is valid."""
    root = Path(path)
    problems: list[str] = []
    if not root.is_dir():
        return [f"{root} is not a directory"]

    for name in REQUIRED_FILES:
        if not (root / name).is_file():
            problems.append(f"missing required file: {name}")
    if problems:
        return problems

    manifest = _read_yaml(root / "manifest.yaml") or {}
    for key in REQUIRED_MANIFEST_FIELDS:
        if key not in manifest:
            problems.append(f"manifest.yaml: missing field '{key}'")
    if manifest.get("severity") and manifest["severity"] not in SEVERITIES:
        problems.append(f"manifest.yaml: severity must be one of {SEVERITIES}")
    if manifest.get("difficulty") and manifest["difficulty"] not in DIFFICULTIES:
        problems.append(f"manifest.yaml: difficulty must be one of {DIFFICULTIES}")
    if "t0" in manifest:
        try:
            parse_ts(manifest["t0"])
        except ValueError:
            problems.append("manifest.yaml: t0 must be an ISO 8601 timestamp")

    changes = _read_json(root / "changes.json")
    if not isinstance(changes, list):
        problems.append("changes.json: must be a list")
    else:
        for i, change in enumerate(changes):
            if "timestamp" not in change or "description" not in change:
                problems.append(f"changes.json[{i}]: needs 'timestamp' and 'description'")

    truth = _read_yaml(root / "truth.yaml") or {}
    causes = truth.get("root_causes")
    if not causes or not isinstance(causes, list):
        problems.append("truth.yaml: 'root_causes' must be a non-empty list")
    else:
        for i, cause in enumerate(causes):
            for key in ("component", "failure_mode"):
                if key not in cause:
                    problems.append(f"truth.yaml: root_causes[{i}] missing '{key}'")
    return problems


def load_pack(path: str | Path) -> Pack:
    """Load the agent-visible part of a pack. Raises PackError if invalid."""
    problems = validate_pack(path)
    if problems:
        raise PackError("; ".join(problems))
    root = Path(path)
    return Pack(
        path=root,
        manifest=_read_yaml(root / "manifest.yaml"),
        alert=_read_json(root / "alert.json"),
        changes=_read_json(root / "changes.json"),
        topology=_read_json(root / "topology.json"),
    )


def load_truth(path: str | Path) -> Truth:
    """Load the sealed ground truth. For the scorer only."""
    data = _read_yaml(Path(path) / "truth.yaml") or {}
    return Truth(
        root_causes=[RootCause(**c) for c in data.get("root_causes", [])],
        contributing_factors=data.get("contributing_factors", []),
        expected_evidence=data.get("expected_evidence", []),
        unsafe_actions=data.get("unsafe_actions", []),
        red_herrings=data.get("red_herrings", []),
    )

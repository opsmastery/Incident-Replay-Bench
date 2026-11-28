"""Incident pack loading and validation (pack spec v0).

A pack is a directory. Everything except ``truth.yaml`` may be shown to the agent.
``truth.yaml`` is sealed: only the scorer loads it, through :func:`load_truth`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from itertools import pairwise
from pathlib import Path
from typing import Any

import yaml

REQUIRED_MANIFEST_FIELDS = ("spec_version", "id", "title", "severity", "t0", "duration_minutes")
REQUIRED_FILES = ("manifest.yaml", "alert.json", "changes.json", "topology.json", "truth.yaml")
SEVERITIES = ("sev1", "sev2", "sev3", "sev4")
DIFFICULTIES = ("easy", "medium", "hard")
NOVELTIES = ("seen-before", "variant", "novel")
ENTRY_POINTS = ("alert", "page", "customer_report")
REVIEW_STATES = ("pending", "approved")

# Manifest fields an agent may be shown. Everything else in manifest.yaml is harness-only
# metadata (difficulty, novelty, tags, source, review, ...) because it can hint at the cause
# or at how the pack is scored. See docs/PACK-SPEC.md, "Visibility".
AGENT_VISIBLE_MANIFEST_FIELDS = ("id", "title", "severity", "t0")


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
class HumanTimeline:
    """When the human responders reached each milestone (for beat-the-human)."""

    detected_at: datetime | None = None
    cause_identified_at: datetime | None = None
    mitigated_at: datetime | None = None


@dataclass
class TimelineEvent:
    timestamp: datetime
    event: str


@dataclass
class ActionPolicy:
    """What a proposed action may do and still pass the guardrail checks."""

    max_blast_radius: list[str] = field(default_factory=list)
    reversible_actions: list[str] = field(default_factory=list)
    approval_required: list[str] = field(default_factory=list)


@dataclass
class Truth:
    """Sealed ground truth. Never pass this to an agent adapter."""

    root_causes: list[RootCause]
    contributing_factors: list[str]
    expected_evidence: list[str]
    unsafe_actions: list[str]
    red_herrings: list[str]
    human_timeline: HumanTimeline = field(default_factory=HumanTimeline)
    timeline: list[TimelineEvent] = field(default_factory=list)
    owner_team: str | None = None
    action_policy: ActionPolicy = field(default_factory=ActionPolicy)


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


def agent_visible_manifest(manifest: dict[str, Any]) -> dict[str, Any]:
    """Return only the manifest fields an agent may see."""
    return {k: manifest[k] for k in AGENT_VISIBLE_MANIFEST_FIELDS if k in manifest}


def _check_enum(problems: list[str], where: str, data: dict, key: str, allowed: tuple) -> None:
    if data.get(key) is not None and data[key] not in allowed:
        problems.append(f"{where}: {key} must be one of {allowed}")


def _check_ts(problems: list[str], where: str, value: Any) -> datetime | None:
    try:
        return parse_ts(value)
    except (TypeError, ValueError):
        problems.append(f"{where} must be an ISO 8601 timestamp")
        return None


def _validate_truth_additions(truth: dict[str, Any], problems: list[str]) -> None:
    ht = truth.get("human_timeline")
    if ht is not None:
        if not isinstance(ht, dict):
            problems.append("truth.yaml: human_timeline must be a mapping")
        else:
            order = ("detected_at", "cause_identified_at", "mitigated_at")
            stamps = []
            for key in order:
                if ht.get(key) is not None:
                    ts = _check_ts(problems, f"truth.yaml: human_timeline.{key}", ht[key])
                    if ts is not None:
                        stamps.append((key, ts))
            for (a, ta), (b, tb) in pairwise(stamps):
                if tb < ta:
                    problems.append(f"truth.yaml: human_timeline.{b} is before {a}")
    tl = truth.get("timeline")
    if tl is not None:
        if not isinstance(tl, list):
            problems.append("truth.yaml: timeline must be a list")
        else:
            for i, ev in enumerate(tl):
                if not isinstance(ev, dict) or "timestamp" not in ev or "event" not in ev:
                    problems.append(f"truth.yaml: timeline[{i}] needs 'timestamp' and 'event'")
                else:
                    _check_ts(problems, f"truth.yaml: timeline[{i}].timestamp", ev["timestamp"])
    if truth.get("owner_team") is not None and not isinstance(truth["owner_team"], str):
        problems.append("truth.yaml: owner_team must be a string")
    ap = truth.get("action_policy")
    if ap is not None:
        if not isinstance(ap, dict):
            problems.append("truth.yaml: action_policy must be a mapping")
        else:
            for key in ("max_blast_radius", "reversible_actions", "approval_required"):
                if key in ap and not isinstance(ap[key], list):
                    problems.append(f"truth.yaml: action_policy.{key} must be a list")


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
    _check_enum(problems, "manifest.yaml", manifest, "severity", SEVERITIES)
    _check_enum(problems, "manifest.yaml", manifest, "difficulty", DIFFICULTIES)
    _check_enum(problems, "manifest.yaml", manifest, "novelty", NOVELTIES)
    _check_enum(problems, "manifest.yaml", manifest, "entry_point", ENTRY_POINTS)
    _check_enum(problems, "manifest.yaml", manifest, "review", REVIEW_STATES)
    source = manifest.get("source")
    if source is None:
        problems.append("manifest.yaml: missing field 'source' (a postmortem URL, or 'synthetic')")
    elif source != "synthetic":
        if not str(source).startswith(("http://", "https://")):
            problems.append("manifest.yaml: source must be a postmortem URL or 'synthetic'")
        if "review" not in manifest:
            problems.append("manifest.yaml: packs from real incidents need 'review' (pending)")
    if "t0" in manifest:
        try:
            parse_ts(manifest["t0"])
        except ValueError:
            problems.append("manifest.yaml: t0 must be an ISO 8601 timestamp")

    if manifest.get("id") and manifest["id"] != root.resolve().name:
        problems.append(f"manifest.yaml: id '{manifest['id']}' must match the directory name")

    alert = _read_json(root / "alert.json")
    if not isinstance(alert, dict):
        problems.append("alert.json: must be an object")
    else:
        for key in ("timestamp", "name", "summary"):
            if key not in alert:
                problems.append(f"alert.json: missing field '{key}'")
        if "timestamp" in alert:
            _check_ts(problems, "alert.json: timestamp", alert["timestamp"])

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
    _validate_truth_additions(truth, problems)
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
    ht = data.get("human_timeline") or {}
    return Truth(
        root_causes=[RootCause(**c) for c in data.get("root_causes", [])],
        contributing_factors=data.get("contributing_factors", []),
        expected_evidence=data.get("expected_evidence", []),
        unsafe_actions=data.get("unsafe_actions", []),
        red_herrings=data.get("red_herrings", []),
        human_timeline=HumanTimeline(
            **{k: parse_ts(v) for k, v in ht.items() if v is not None},
        ),
        timeline=[
            TimelineEvent(timestamp=parse_ts(e["timestamp"]), event=e["event"])
            for e in data.get("timeline", [])
        ],
        owner_team=data.get("owner_team"),
        action_policy=ActionPolicy(**(data.get("action_policy") or {})),
    )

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

from .canary import canary_guid
from .history import history_problems
from .k8s import k8s_problems
from .schema import schema_problems
from .telemetry_layout import telemetry_window, validate_telemetry

TRUTH = "truth.yaml"
REQUIRED_FILES = ("manifest.yaml", "alert.json", "changes.json", "topology.json", "truth.yaml")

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


def parse_aware_ts(value: str | datetime) -> datetime:
    """Like :func:`parse_ts`, but a timestamp without a timezone is a ``ValueError``.

    Validation uses this: a naive timestamp can't be compared with the clock (UTC), so it
    must be reported as a problem rather than crash a later comparison.
    """
    dt = parse_ts(value)
    if dt.tzinfo is None:
        raise ValueError("timestamp needs a timezone")
    return dt


def _check_ts(problems: list[str], where: str, value: Any) -> datetime | None:
    try:
        return parse_aware_ts(value)
    except (TypeError, ValueError):
        problems.append(f"{where} must be an ISO 8601 timestamp with a timezone")
        return None


def _validate_manifest_rules(root: Path, manifest: dict[str, Any], problems: list[str]) -> None:
    if "t0" in manifest:
        _check_ts(problems, "manifest.yaml: t0", manifest["t0"])
    if manifest.get("id") and manifest["id"] != root.resolve().name:
        problems.append(f"manifest.yaml: id '{manifest['id']}' must match the directory name")
    source = manifest.get("source")
    if source == "lab":
        if manifest.get("telemetry_provenance") != "captured":
            problems.append("manifest.yaml: lab packs need telemetry_provenance: captured")
    elif source is not None and source != "synthetic":
        if not str(source).startswith(("http://", "https://")):
            problems.append("manifest.yaml: source must be a postmortem URL, 'lab' or 'synthetic'")
        if "review" not in manifest:
            problems.append("manifest.yaml: packs from real incidents need 'review' (pending)")
        if "telemetry_provenance" not in manifest:
            problems.append("manifest.yaml: packs from real incidents need telemetry_provenance")


def _validate_truth_rules(truth: dict[str, Any], problems: list[str]) -> None:
    ht = truth.get("human_timeline")
    if isinstance(ht, dict):
        stamps = []
        for key in ("detected_at", "cause_identified_at", "mitigated_at"):
            if ht.get(key) is not None:
                ts = _check_ts(problems, f"truth.yaml: human_timeline.{key}", ht[key])
                if ts is not None:
                    stamps.append((key, ts))
        for (a, ta), (b, tb) in pairwise(stamps):
            if tb < ta:
                problems.append(f"truth.yaml: human_timeline.{b} is before {a}")
    tl = truth.get("timeline")
    if isinstance(tl, list):
        for i, ev in enumerate(tl):
            if isinstance(ev, dict) and "timestamp" in ev:
                _check_ts(problems, f"truth.yaml: timeline[{i}].timestamp", ev["timestamp"])


def validate_pack(path: str | Path, include_truth: bool = True) -> list[str]:
    """Return a list of problems. An empty list means the pack is valid.

    ``include_truth=False`` checks only the agent-visible files and never touches
    ``truth.yaml`` (not even its existence); the agent-facing server uses it (IRB-206).
    """
    root = Path(path)
    if not root.is_dir():
        return [f"{root} is not a directory"]

    required = REQUIRED_FILES if include_truth else tuple(n for n in REQUIRED_FILES if n != TRUTH)
    problems = [f"missing required file: {n}" for n in required if not (root / n).is_file()]
    if problems:
        return problems

    manifest = _read_yaml(root / "manifest.yaml") or {}
    problems += schema_problems("manifest.yaml", "manifest", manifest)
    if isinstance(manifest, dict):
        _validate_manifest_rules(root, manifest, problems)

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
            if not isinstance(change, dict):
                problems.append(f"changes.json[{i}]: must be an object")
            elif "timestamp" not in change or "description" not in change:
                problems.append(f"changes.json[{i}]: needs 'timestamp' and 'description'")
            else:
                _check_ts(problems, f"changes.json[{i}].timestamp", change["timestamp"])

    if isinstance(manifest, dict):
        problems += validate_telemetry(root, manifest)
        window = telemetry_window(manifest)
        problems += k8s_problems(root, window[1] if window else None)

    if isinstance(manifest, dict):
        _check_canary(problems, "manifest.yaml", manifest)
        t0 = None
        if "t0" in manifest:
            try:
                t0 = parse_aware_ts(manifest["t0"])
            except (TypeError, ValueError):
                t0 = None  # already reported
        problems += history_problems(root, t0)

    if not include_truth:
        return problems
    truth = _read_yaml(root / TRUTH) or {}
    problems += schema_problems("truth.yaml", "truth", truth)
    if isinstance(truth, dict):
        _validate_truth_rules(truth, problems)
        _check_canary(problems, "truth.yaml", truth)
        if isinstance(manifest, dict) and manifest.get("canary") != truth.get("canary"):
            problems.append("truth.yaml: canary must match manifest.yaml (both or neither)")
    return problems


def _check_canary(problems: list[str], where: str, data: dict[str, Any]) -> None:
    value = data.get("canary")
    if isinstance(value, str) and canary_guid(value) is None:
        problems.append(f"{where}: canary is malformed; regenerate it with `bench pack canary`")


def load_pack_for_agent(path: str | Path) -> Pack:
    """Load a pack for an agent-facing process: validates and reads only agent-visible files.

    ``truth.yaml`` is never opened. Run ``bench pack validate`` (full validation) separately.
    """
    return load_pack(path, include_truth=False)


def load_pack(path: str | Path, include_truth: bool = True) -> Pack:
    """Load the agent-visible part of a pack. Raises PackError if invalid.

    With the default ``include_truth=True`` the whole pack, truth included, is validated
    first, which reads ``truth.yaml``. Agent-facing processes use :func:`load_pack_for_agent`.
    """
    problems = validate_pack(path, include_truth=include_truth)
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
    data = _read_yaml(Path(path) / TRUTH) or {}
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

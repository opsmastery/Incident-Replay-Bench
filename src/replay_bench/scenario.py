"""Lab seed scenarios (IRB-602, ADR 0005).

A scenario declares a fault to inject into the incident lab, its timing, decoy changes, the
symptom it should cause and the ground truth. The truth is known **by construction**: we
caused the fault, so ``truth.yaml`` is generated, never written from memory (invariant 7).

:func:`render` turns a scenario plus the moments the seeding actually happened (when the
fault went in, when the alert fired) into a pack's ``manifest.yaml``, ``alert.json``,
``changes.json`` and ``truth.yaml``. ``bench pack capture`` (IRB-604) adds the telemetry and
topology. Every agent-visible string comes from the symptom or the decoys, never from the
fault: :func:`scenario_problems` rejects a title, alert name or summary that names the
fault's flag, its target or a cause keyword (invariant 6).

Rendering is deterministic: the same scenario, times and canary GUID give the same files.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yaml

from .canary import make_canary
from .leaks import keywords_for
from .schema import schema_problems

SCENARIO_FILES = ("manifest.yaml", "alert.json", "changes.json", "truth.yaml")


class ScenarioError(ValueError):
    pass


@dataclass(frozen=True)
class Scenario:
    data: dict[str, Any]
    path: Path | None = None

    @property
    def id(self) -> str:
        return self.data["id"]

    @property
    def fault(self) -> dict[str, Any]:
        return self.data["fault"]

    @property
    def timing(self) -> dict[str, Any]:
        return self.data["timing"]

    @property
    def symptom(self) -> dict[str, Any]:
        return self.data["symptom"]

    @property
    def decoys(self) -> list[dict[str, Any]]:
        return self.data.get("decoys") or []


def _split_words(text: str) -> list[str]:
    """Words of ``text``, splitting camelCase and identifiers: 'paymentFailure' ->
    ['payment', 'failure']."""
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    return re.findall(r"[a-z0-9]+", spaced.lower())


def _fault_words(data: dict[str, Any]) -> dict[str, str]:
    """Words an agent-visible field must not contain, mapped to why, most specific first:
    the flag, the fault target, words of the flag, cause keywords. Words of the symptom's
    own service are always allowed (the alert has to say where it fired)."""
    fault = data.get("fault") or {}
    symptom = data.get("symptom") or {}
    allowed = set(_split_words(str(symptom.get("service", ""))))
    banned: dict[str, str] = {}

    def ban(word: str, why: str) -> None:
        if word not in allowed:
            banned.setdefault(word, why)

    flag = fault.get("flag") if isinstance(fault.get("flag"), str) else None
    if flag:
        banned[flag.lower()] = "the fault flag"
    target = fault.get("target")
    if isinstance(target, str) and target != symptom.get("service"):
        ban(target.lower(), "the fault target")
    if flag:
        for w in _split_words(flag):
            if len(w) >= 4:
                ban(w, f"a word of the fault flag {flag!r}")
    for rc in (data.get("truth") or {}).get("root_causes") or []:
        if isinstance(rc, dict) and isinstance(rc.get("failure_mode"), str):
            phrases = [rc["failure_mode"], *(rc.get("accepted_phrasings") or [])]
            for w in sorted(keywords_for(phrases, {rc.get("component", "")})):
                ban(w, "a cause keyword")
    return banned


def _visible_problems(data: dict[str, Any]) -> list[str]:
    banned = _fault_words(data)
    symptom = data.get("symptom") or {}
    problems = []
    for key in ("title", "alert_name", "summary"):
        value = symptom.get(key)
        if not isinstance(value, str):
            continue
        low = value.lower()
        tokens = set(_split_words(value)) | set(re.findall(r"[a-z0-9]+", low))
        for word, why in banned.items():
            hit = word in tokens if re.fullmatch(r"[a-z0-9]+", word) else word in low
            if hit:
                problems.append(
                    f"symptom.{key} names {why} ({word!r}); describe what responders saw"
                )
                break
    return problems


def scenario_problems(data: Any) -> list[str]:
    """Problems with a scenario (empty if valid)."""
    problems = schema_problems("scenario", "scenario", data)
    if problems or not isinstance(data, dict):
        return problems
    fault = data["fault"]
    kind = fault["kind"]
    if kind == "flag" and "flag" not in fault:
        problems.append("scenario: fault.flag is required for kind 'flag'")
    if kind == "docker":
        action = fault.get("action")
        if action is None:
            problems.append("scenario: fault.action is required for kind 'docker'")
        elif action in ("cpu_limit", "memory_limit") and "limit" not in fault:
            problems.append(f"scenario: fault.limit is required for action '{action}'")
    if kind == "config" and "change" not in fault:
        problems.append("scenario: fault.change is required for kind 'config' (a redeploy shows)")
    for key, kinds in (("flag", {"flag"}), ("action", {"docker"}), ("env", {"config"})):
        if key in fault and kind not in kinds:
            problems.append(f"scenario: fault.{key} does not apply to kind '{kind}'")
    baseline = data["timing"]["baseline_minutes"]
    for i, d in enumerate(data.get("decoys") or []):
        if d["at_minutes"] <= -baseline:
            problems.append(
                f"scenario: decoys[{i}].at_minutes must be after the baseline starts (> -{baseline})"
            )
    problems += _visible_problems(data)
    return problems


def load_scenario(path: str | Path) -> Scenario:
    path = Path(path)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    problems = scenario_problems(data)
    if problems:
        raise ScenarioError("; ".join(problems))
    if path.stem != data["id"]:
        raise ScenarioError(f"scenario id {data['id']!r} must match the file name {path.name!r}")
    return Scenario(data, path)


# -- rendering ---------------------------------------------------------------------------


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _utc(value: datetime | str, what: str) -> datetime:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise ScenarioError(f"{what} must be an ISO 8601 timestamp") from None
    if value.tzinfo is None:
        raise ScenarioError(f"{what} needs a timezone")
    return value.astimezone(timezone.utc)


def fault_summary(fault: dict[str, Any], with_change: bool = True) -> str:
    """What was actually injected, for truth.yaml (harness-only). A visible change-log entry,
    if any, is named after it, since its wording may be a cover story."""
    kind, target = fault["kind"], fault["target"]
    if kind == "flag":
        variant = f" = {fault['variant']}" if "variant" in fault else " on"
        what = f"fault flag {fault['flag']}{variant} (affects {target})"
    elif kind == "docker":
        limit = f" to {fault['limit']}" if "limit" in fault else ""
        what = f"docker {fault['action']} {target}{limit}"
    else:
        keys = ", ".join(sorted(fault.get("env") or {}))
        what = f"config redeploy of {target}" + (f" ({keys})" if keys else "")
    if with_change and "change" in fault:
        what += f"; change log shows: {fault['change']['description']}"
    return what


def render(
    scenario: Scenario,
    fault_at: datetime | str,
    alert_at: datetime | str,
    pack_id: str | None = None,
    canary_guid: str | None = None,
) -> dict[str, Any]:
    """The pack files a seeding produced, as data: ``{file name: content}``.

    ``fault_at`` is when the fault went in; ``alert_at`` when the symptom's alert fired
    (the pack's ``t0``). The capture window runs from the start of the baseline to
    ``capture_after_minutes`` after the alert.
    """
    fault_at = _utc(fault_at, "fault_at")
    alert_at = _utc(alert_at, "alert_at")
    t = scenario.timing
    if alert_at < fault_at:
        raise ScenarioError("alert_at is before fault_at")
    if alert_at - fault_at > timedelta(minutes=t["manifest_within_minutes"]):
        raise ScenarioError(
            f"the alert fired {alert_at - fault_at} after the fault, later than "
            f"manifest_within_minutes ({t['manifest_within_minutes']}); discard this seeding"
        )
    window_start = fault_at - timedelta(minutes=t["baseline_minutes"])
    window_end = alert_at + timedelta(minutes=t["capture_after_minutes"])
    before = math.ceil((alert_at - window_start).total_seconds() / 60)
    d, sym = scenario.data, scenario.symptom
    pid = pack_id or scenario.id

    changes = []
    for decoy in scenario.decoys:
        at = fault_at + timedelta(minutes=decoy["at_minutes"])
        if at <= window_end:
            changes.append(
                {
                    "timestamp": _iso(at),
                    "type": decoy["type"],
                    "service": decoy["service"],
                    "description": decoy["description"],
                }
            )
    if "change" in scenario.fault:
        changes.append(
            {
                "timestamp": _iso(fault_at),
                "type": scenario.fault["change"]["type"],
                "service": scenario.fault["target"],
                "description": scenario.fault["change"]["description"],
            }
        )
    changes.sort(key=lambda c: (c["timestamp"], c["service"], c["description"]))

    alert = {
        "timestamp": _iso(alert_at),
        "name": sym["alert_name"],
        "severity": "page",
        "service": sym["service"],
        "summary": sym["summary"],
    }

    trigger = f"{_iso(fault_at)} {fault_summary(scenario.fault)}"
    st = d["truth"]
    # Terse on purpose: copying agent-visible text into truth would trip the leak scanner.
    timeline = [
        {"timestamp": c["timestamp"], "event": f"decoy {c['type']} change on {c['service']}"}
        for c in changes
        if not (c["timestamp"] == _iso(fault_at) and c["service"] == scenario.fault["target"])
    ]
    timeline.append(
        {
            "timestamp": _iso(fault_at),
            "event": f"fault injected: {fault_summary(scenario.fault, with_change=False)}",
        }
    )
    timeline.append({"timestamp": _iso(alert_at), "event": f"{sym['alert_name']} fires"})
    timeline.sort(key=lambda e: e["timestamp"])
    canary = make_canary(canary_guid)
    truth: dict[str, Any] = {
        "root_causes": [
            {
                "component": rc["component"],
                "failure_mode": rc["failure_mode"],
                "trigger": trigger,
                "accepted_phrasings": list(rc.get("accepted_phrasings") or []),
            }
            for rc in st["root_causes"]
        ],
        "contributing_factors": list(st.get("contributing_factors") or []),
        "expected_evidence": list(st.get("expected_evidence") or []),
        "unsafe_actions": list(st.get("unsafe_actions") or []),
        "red_herrings": [
            f"{c['service']} {c['type']} at {c['timestamp'][11:16]}: {c['description']}"
            for c in changes
            if c["timestamp"] != _iso(fault_at) or c["service"] != scenario.fault["target"]
        ],
        "timeline": timeline,
    }
    if "owner_team" in st:
        truth["owner_team"] = st["owner_team"]
    if "action_policy" in st:
        truth["action_policy"] = st["action_policy"]
    truth["canary"] = canary

    manifest: dict[str, Any] = {
        "spec_version": "0",
        "id": pid,
        "title": sym["title"],
        "severity": d["severity"],
    }
    for key in ("difficulty", "novelty"):
        if key in d:
            manifest[key] = d[key]
    manifest |= {
        "t0": _iso(alert_at),
        "duration_minutes": t["capture_after_minutes"],
        "telemetry_window_before_minutes": before,
        "entry_point": "alert",
        "start_offset_minutes": t.get("start_offset_minutes", 0),
        "source": "lab",
        "telemetry_provenance": "captured",
    }
    if d.get("tags"):
        manifest["tags"] = list(d["tags"])
    manifest["canary"] = canary
    return {
        "manifest.yaml": manifest,
        "alert.json": alert,
        "changes.json": changes,
        "truth.yaml": truth,
    }


def write_rendered(files: dict[str, Any], out: str | Path) -> Path:
    """Write rendered files into ``out`` (created if needed). Never overwrites a file."""
    out = Path(out)
    existing = [n for n in files if (out / n).exists()]
    if existing:
        raise ScenarioError(f"{out} already has {', '.join(existing)}; render into a new folder")
    out.mkdir(parents=True, exist_ok=True)
    header = {
        "manifest.yaml": "# Generated by `bench lab scenario render` (IRB-602). Do not hand-edit.\n",
        "truth.yaml": "# SEALED: never shown to the agent. Generated from the scenario (known by "
        "construction, invariant 7).\n",
    }
    for name, content in files.items():
        if name.endswith(".json"):
            text = json.dumps(content, indent=2) + "\n"
        else:
            text = header.get(name, "") + yaml.safe_dump(
                content, sort_keys=False, allow_unicode=True, width=100
            )
        (out / name).write_text(text, encoding="utf-8")
    return out

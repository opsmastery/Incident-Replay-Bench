"""Deterministic run checks: the judge-free part of scoring (S4).

Each check reads one run's transcript and the pack's sealed truth and returns facts, not
points. Turning facts into rubric points is the scorecard's job (IRB-409), and weights
that SPEC.md does not fix need a human decision.

Every result says where it came from (invariant 5): the transcript ``seq`` and ``call_id``
it read, and the truth fields it compared against.

**Correctness without the judge.** A named root cause is *component-correct* when its
``component`` id equals (case-insensitively) the component of a root cause in truth. That
is the deterministic floor: it can't tell a right component with a wrong failure mode from
a fully right answer. The LLM judge (IRB-401/408) refines it; until then every result
carries ``match: "component"`` so a reader knows which rule decided.

Harness-side only: this module reads ``truth.yaml`` and must never run in an agent-facing
process.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .pack import Truth, parse_ts

MATCH_RULE = "component"


class CheckError(ValueError):
    """The transcript can't be checked (malformed or not a run transcript)."""


@dataclass(frozen=True)
class Submission:
    """The accepted ``submit_diagnosis`` call of a run."""

    seq: int
    call_id: str
    asked_at: datetime
    diagnosis: dict[str, Any]

    @property
    def root_causes(self) -> list[dict[str, Any]]:
        return list(self.diagnosis.get("root_causes") or [])


@dataclass(frozen=True)
class RunView:
    """What the checks need from a transcript."""

    t0: datetime
    start: datetime
    submission: Submission | None
    end_reason: str | None
    tool_calls: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def from_entries(cls, entries: list[dict[str, Any]]) -> RunView:
        starts = [e for e in entries if e.get("type") == "run_start"]
        if len(starts) != 1:
            raise CheckError("a run transcript has exactly one run_start entry")
        start = starts[0]
        calls = [e for e in entries if e.get("type") == "tool_call"]
        submission = None
        for e in calls:
            if e.get("tool") == "submit_diagnosis" and not e.get("error"):
                submission = Submission(
                    seq=e["seq"],
                    call_id=e["call_id"],
                    asked_at=parse_ts(e["asked_at"]),
                    diagnosis=dict(e.get("arguments") or {}),
                )
                break  # the world closes after the first accepted diagnosis
        ends = [e for e in entries if e.get("type") == "run_end"]
        return cls(
            t0=parse_ts(start["t0"]),
            start=parse_ts(start["start"]),
            submission=submission,
            end_reason=ends[-1].get("reason") if ends else None,
            tool_calls=calls,
        )


def _norm(text: Any) -> str:
    return str(text or "").strip().lower()


def truth_components(truth: Truth) -> dict[str, int]:
    """Normalized truth component id -> index of its first root cause in truth."""
    out: dict[str, int] = {}
    for i, rc in enumerate(truth.root_causes):
        out.setdefault(_norm(rc.component), i)
    return out


def component_match(component: Any, truth: Truth) -> int | None:
    """Index of the truth root cause this component matches, or None."""
    return truth_components(truth).get(_norm(component))


def _minutes(a: datetime, b: datetime) -> float:
    return round((a - b).total_seconds() / 60, 3)


def time_to_hypothesis(view: RunView, truth: Truth) -> dict[str, Any]:
    """IRB-403: simulated minutes from t0 until the right cause first ranks #1.

    Agents commit to a ranking once, in ``submit_diagnosis``, so the right cause first
    ranks #1 when a diagnosis whose top cause is component-correct is submitted. No
    diagnosis, or a wrong top cause, gives ``minutes_from_t0: None``.
    """
    out: dict[str, Any] = {
        "check": "time_to_hypothesis",
        "match": MATCH_RULE,
        "correct": False,
        "minutes_from_t0": None,
        "minutes_from_start": None,
        "source": None,
    }
    sub = view.submission
    if sub is None:
        out["reason"] = "no diagnosis submitted"
        return out
    out["source"] = {"seq": sub.seq, "call_id": sub.call_id, "field": "root_causes[0]"}
    if not sub.root_causes:
        out["reason"] = "diagnosis names no root cause"
        return out
    top = sub.root_causes[0]
    hit = component_match(top.get("component"), truth)
    out["named"] = top.get("component")
    if hit is None:
        out["reason"] = "top-ranked cause does not match a truth root cause"
        out["truth"] = "root_causes[*].component"
        return out
    out.update(
        correct=True,
        minutes_from_t0=_minutes(sub.asked_at, view.t0),
        minutes_from_start=_minutes(sub.asked_at, view.start),
        truth=f"root_causes[{hit}].component",
        at=sub.asked_at,
    )
    return out

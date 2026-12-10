"""Novelty check: does a pack's ``novelty`` tag match its ``incident_history/`` (IRB-510)?

The tag says whether this estate has seen the incident's mechanism before, so scores can
be broken down by it (IRB-414). It is judged mechanism first:

- ``seen-before``: a past incident had the same failure mode, on any service. A playbook
  exists, so an agent that searches past incidents can lean on it.
- ``variant``: a past incident hit the same component, with a different failure mode.
- ``novel``: neither.

Truth holds a set of root causes; the pack gets the most familiar tag any of them earns.

Failure modes are free text, so they are compared as cause keywords (the same content
words the leak scanner uses, minus the component's own words). Two shared keywords count
as the same mechanism. A history entry is compared on mechanism only when its front
matter has ``failure_mode``; without it, only its ``services`` are compared.

This is advice with its evidence shown, not a rule: the tag in ``manifest.yaml`` is what
the scorecard uses. Reads ``truth.yaml``, so it runs only in the harness (invariant 1).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .history import HistoryError, PastIncident, load_history
from .leaks import keywords_for
from .pack import PackError, RootCause, Truth, load_truth

TAGS = ("seen-before", "variant", "novel")
MIN_SHARED_KEYWORDS = 2


@dataclass(frozen=True)
class EntryMatch:
    """One history entry that overlaps one root cause."""

    entry: str  # history entry id (file name without .md)
    component: str  # the root cause's component
    same_component: bool
    shared_keywords: tuple[str, ...]  # sorted

    @property
    def same_mechanism(self) -> bool:
        return len(self.shared_keywords) >= MIN_SHARED_KEYWORDS

    @property
    def tag(self) -> str:
        if self.same_mechanism:
            return "seen-before"
        return "variant" if self.same_component else "novel"


@dataclass
class NoveltyReport:
    pack: str
    suggested: str
    declared: str | None
    matches: list[EntryMatch] = field(default_factory=list)
    history_entries: int = 0
    entries_without_failure_mode: list[str] = field(default_factory=list)
    public: bool = False

    @property
    def agrees(self) -> bool:
        return self.declared == self.suggested

    def warnings(self) -> list[str]:
        """Problems worth a WARN in ``bench pack validate``."""
        out = []
        if self.public and self.declared is None:
            out.append("public pack has no novelty tag in manifest.yaml")
        if self.public and self.history_entries == 0:
            out.append("public pack has no incident_history/ entries")
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "pack": self.pack,
            "declared": self.declared,
            "suggested": self.suggested,
            "agrees": self.agrees,
            "history_entries": self.history_entries,
            "entries_without_failure_mode": self.entries_without_failure_mode,
            "matches": [
                {
                    "entry": m.entry,
                    "component": m.component,
                    "same_component": m.same_component,
                    "shared_keywords": list(m.shared_keywords),
                    "tag": m.tag,
                }
                for m in self.matches
            ],
            "warnings": self.warnings(),
        }


def _cause_keywords(rc: RootCause) -> frozenset[str]:
    return keywords_for([rc.failure_mode, *rc.accepted_phrasings], {rc.component})


def compare(truth: Truth, history: list[PastIncident]) -> tuple[str, list[EntryMatch]]:
    """The suggested tag and every (root cause, entry) pair that overlaps.

    Pairs come out in truth order, then history order (date, id): deterministic."""
    matches = []
    for rc in truth.root_causes:
        cause_words = _cause_keywords(rc)
        for entry in history:
            same_component = rc.component in entry.services
            shared: tuple[str, ...] = ()
            if entry.failure_mode:
                entry_words = keywords_for([entry.failure_mode], {rc.component})
                shared = tuple(sorted(cause_words & entry_words))
            m = EntryMatch(entry.id, rc.component, same_component, shared)
            if m.same_component or m.shared_keywords:
                matches.append(m)
    tags = {m.tag for m in matches}
    suggested = next((t for t in TAGS if t in tags), "novel")
    return suggested, matches


def check_pack(path: str | Path) -> NoveltyReport:
    """Novelty report for a valid pack. Raises PackError or HistoryError on a bad pack."""
    root = Path(path)
    try:
        manifest = yaml.safe_load((root / "manifest.yaml").read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as e:
        raise PackError(f"{root}: cannot read manifest.yaml ({e.__class__.__name__})") from None
    truth = load_truth(root)
    history = load_history(root)
    suggested, matches = compare(truth, history)
    source = manifest.get("source")
    return NoveltyReport(
        pack=str(manifest.get("id", root.name)),
        suggested=suggested,
        declared=manifest.get("novelty"),
        matches=matches,
        history_entries=len(history),
        entries_without_failure_mode=[e.id for e in history if not e.failure_mode],
        public=bool(source) and source != "synthetic",
    )


__all__ = [
    "MIN_SHARED_KEYWORDS",
    "TAGS",
    "EntryMatch",
    "HistoryError",
    "NoveltyReport",
    "check_pack",
    "compare",
]

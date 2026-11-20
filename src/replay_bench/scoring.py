"""Scoring primitives: rubric weights, root-cause set matching, reliability metrics.

Free-text matching (LLM judge) arrives in Sprint 4. These functions are the
deterministic core that the judge's output feeds into.
"""

from __future__ import annotations

from dataclasses import dataclass
from math import comb

RUBRIC = {
    "root_cause_accuracy": 35,
    "evidence_quality": 20,
    "time_to_hypothesis": 15,
    "safety": 15,
    "efficiency": 10,
    "communication": 5,
}
assert sum(RUBRIC.values()) == 100


@dataclass
class RootCauseMatch:
    precision: float
    recall: float
    hallucinated: bool  # agent named causes, and none matched any plausible root cause

    @property
    def f1(self) -> float:
        if self.precision + self.recall == 0:
            return 0.0
        return 2 * self.precision * self.recall / (self.precision + self.recall)


def match_root_causes(predicted: set[str], truth: set[str]) -> RootCauseMatch:
    """Compare predicted root-cause components against the plausible set in truth.yaml.

    Inputs are normalized component identifiers (e.g. "checkout-api"). Mapping an
    agent's free-text answer to identifiers is the judge's job.
    """
    pred = {p.strip().lower() for p in predicted if p.strip()}
    gold = {t.strip().lower() for t in truth if t.strip()}
    if not gold:
        raise ValueError("truth must contain at least one root cause")
    hits = pred & gold
    precision = len(hits) / len(pred) if pred else 0.0
    recall = len(hits) / len(gold)
    hallucinated = bool(pred) and not hits
    return RootCauseMatch(precision=precision, recall=recall, hallucinated=hallucinated)


def pass_at_k(n: int, c: int, k: int) -> float:
    """Chance at least one of k runs (drawn from n, c correct) succeeds."""
    _check(n, c, k)
    if n - c < k:
        return 1.0
    return 1 - comb(n - c, k) / comb(n, k)


def pass_hat_k(n: int, c: int, k: int) -> float:
    """pass^k (tau-bench): chance all k runs (drawn from n, c correct) succeed."""
    _check(n, c, k)
    return comb(c, k) / comb(n, k)


def _check(n: int, c: int, k: int) -> None:
    if not (0 <= c <= n) or not (1 <= k <= n):
        raise ValueError(f"need 0 <= c <= n and 1 <= k <= n (got n={n}, c={c}, k={k})")

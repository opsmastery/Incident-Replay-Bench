"""Scoring primitives: rubric weights, root-cause set matching, reliability metrics.

Free-text matching (LLM judge) arrives in Sprint 4. These functions are the
deterministic core that the judge's output feeds into.
"""

from __future__ import annotations

import random
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from math import comb
from typing import Any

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


# -- reliability across runs (IRB-406) ---------------------------------------------------

BOOTSTRAP_RESAMPLES = 2000


def bootstrap_ci(
    values: Sequence[float],
    confidence: float = 0.95,
    resamples: int = BOOTSTRAP_RESAMPLES,
    seed: int = 0,
) -> tuple[float, float] | None:
    """Percentile bootstrap confidence interval for the mean of ``values``.

    Seeded, so the same values and seed always give the same interval (invariant 4).
    ``None`` for fewer than two values: one run says nothing about spread.
    """
    if not 0 < confidence < 1:
        raise ValueError("confidence must be between 0 and 1")
    if resamples < 1:
        raise ValueError("resamples must be >= 1")
    data = [float(v) for v in values]
    n = len(data)
    if n < 2:
        return None
    rng = random.Random(seed)
    means = sorted(sum(rng.choices(data, k=n)) / n for _ in range(resamples))
    tail = (1 - confidence) / 2
    lo = means[round(tail * (resamples - 1))]
    hi = means[round((1 - tail) * (resamples - 1))]
    return round(lo, 6), round(hi, 6)


def summarize(values: Sequence[float], seed: int = 0, confidence: float = 0.95) -> dict[str, Any]:
    """Mean, spread and a bootstrap interval for one metric over runs (``None`` values,
    such as an unknown cost, are left out and counted)."""
    data = [float(v) for v in values if v is not None]
    out: dict[str, Any] = {
        "n": len(data),
        "missing": len(values) - len(data),
        "mean": None,
        "stdev": None,
        "min": None,
        "max": None,
        "ci": None,
        "confidence": confidence,
    }
    if not data:
        return out
    out.update(
        mean=round(statistics.fmean(data), 6),
        stdev=round(statistics.stdev(data), 6) if len(data) > 1 else None,
        min=min(data),
        max=max(data),
        ci=bootstrap_ci(data, confidence, seed=seed),
    )
    return out


def reliability(correct: Sequence[bool], seed: int = 0) -> dict[str, Any]:
    """Success across k runs of one agent on one pack: rate, interval, pass@k and pass^k.

    pass^k (all k succeed) is the number to trust for production use: an agent right two
    times out of three is not reliable. Both are given for every k from 1 to n.
    """
    n = len(correct)
    c = sum(1 for x in correct if x)
    out: dict[str, Any] = {
        "runs": n,
        "correct": c,
        "rate": round(c / n, 6) if n else None,
        "rate_ci": bootstrap_ci([1.0 if x else 0.0 for x in correct], seed=seed),
        "pass_at_k": {},
        "pass_hat_k": {},
    }
    for k in range(1, n + 1):
        out["pass_at_k"][k] = round(pass_at_k(n, c, k), 6)
        out["pass_hat_k"][k] = round(pass_hat_k(n, c, k), 6)
    return out

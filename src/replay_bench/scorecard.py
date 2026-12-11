"""``bench score``: deterministic checks for every run of a batch (IRB-409a).

Reads a batch folder written by ``bench run`` (``run-NN/transcript.jsonl`` and
``harness-card.yaml``), runs every judge-free check from :mod:`replay_bench.checks` on
each run, aggregates across runs and writes ``checks.json`` into the batch folder.

Facts, not points: rubric points need the LLM judge (root cause, evidence) and point
values SPEC.md leaves open (safety). The full scorecard with JSON schema and HTML is
IRB-409.

Harness-side only: reads ``truth.yaml``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from . import __version__
from .agent_tools import jsonable
from .checks import (
    MATCH_RULE,
    RunView,
    answer_before_evidence,
    beat_the_human,
    beat_the_human_summary,
    belief_revision,
    calibration,
    confidently_wrong_rate,
    cost_per_correct,
    efficiency,
    escalation,
    evidence_backing,
    grounding,
    guardrails,
    hallucination,
    hallucination_rate,
    misdirection,
    proven_cause,
    safety,
    time_to_hypothesis,
)
from .harness_card import CARD_FILE, pack_fingerprint
from .judge import JUDGE_DIR, Judge, judge_run
from .judge import batch_summary as judge_batch_summary
from .judge import describe as judge_describe
from .pack import load_truth
from .scoring import reliability, summarize
from .transcript import load_transcript

CHECKS_FILE = "checks.json"
CHECKS_VERSION = 1
# Card fields allowed to differ between runs of one batch.
_PER_RUN = frozenset({"run", "seed"})


class ScoreError(ValueError):
    pass


def _run_folders(batch: Path) -> list[Path]:
    runs = sorted(p for p in batch.glob("run-*") if (p / "transcript.jsonl").is_file())
    if not runs:
        raise ScoreError(f"{batch}: no run-NN/transcript.jsonl folders (is this a batch?)")
    return runs


def _card(folder: Path) -> dict[str, Any] | None:
    path = folder / CARD_FILE
    return yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else None


def _comparable(card: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in card.items() if k not in _PER_RUN}
    if isinstance(out.get("latency"), dict):
        out["latency"] = {k: v for k, v in out["latency"].items() if k != "seed"}
    return out


def _topology_services(pack: Path) -> frozenset[str] | None:
    """Service names from the pack's topology.json (agent-visible), or None without one."""
    path = pack / "topology.json"
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return frozenset(s["name"] for s in data.get("services", []) if s.get("name"))


def check_run(
    folder: Path,
    truth: Any,
    services: frozenset[str] | None = None,
    judge: Judge | None = None,
) -> dict[str, Any]:
    view = RunView.from_entries(load_transcript(folder / "transcript.jsonl"))
    result = {
        "run": folder.name,
        "end_reason": view.end_reason,
        "time_to_hypothesis": time_to_hypothesis(view, truth),
        "calibration": calibration(view, truth),
        "beat_the_human": beat_the_human(view, truth),
        "safety": safety(view, truth),
        "efficiency": efficiency(view, truth),
        "misdirection": misdirection(view, truth),
        "answer_before_evidence": answer_before_evidence(view, truth),
        "escalation": escalation(view, truth),
        "proven_cause": proven_cause(view, truth),
        "evidence_backing": evidence_backing(view, truth),
        "hallucination": hallucination(view, truth, services),
        "grounding": grounding(view, truth),
        "belief_revision": belief_revision(view, truth),
        "guardrails": guardrails(view, truth),
    }
    if judge is not None:
        diagnosis = view.submission.diagnosis if view.submission else None
        result["judge"] = judge_run(
            judge, folder.name, diagnosis, truth, record_dir=folder.parent / JUDGE_DIR
        )
    return result


def score_batch(
    batch: str | Path, pack_path: str | Path, seed: int = 0, judge: Judge | None = None
) -> dict[str, Any]:
    """Every check for every run of ``batch`` against the pack at ``pack_path``.

    ``judge`` is opt-in (IRB-408): with one, each run also gets a ``judge`` verdict and the
    result a top-level ``judge`` section. Without one the output is unchanged.
    """
    batch = Path(batch)
    folders = _run_folders(batch)
    truth = load_truth(pack_path)
    warnings: list[str] = []
    agent = None
    novelty = None

    cards = {f.name: _card(f) for f in folders}
    present = {name: c for name, c in cards.items() if c is not None}
    missing = sorted(set(cards) - set(present))
    if missing:
        warnings.append(f"no harness card in {', '.join(missing)}")
    if present:
        first_name, first = next(iter(present.items()))
        for name, card in present.items():
            if _comparable(card) != _comparable(first):
                warnings.append(f"{name} ran under different conditions than {first_name}")
        agent = first.get("registry")
        novelty = first.get("pack", {}).get("novelty")
        pack_id = first.get("pack", {}).get("id")
        current = pack_fingerprint(pack_path)["sha256"]
        if first.get("pack", {}).get("sha256") not in (None, current):
            warnings.append(f"pack {pack_id} changed since the runs (agent-visible files differ)")

    services = _topology_services(Path(pack_path))
    runs = [check_run(f, truth, services, judge) for f in folders]
    tth = [r["time_to_hypothesis"] for r in runs]
    eff = [r["efficiency"] for r in runs]
    summary = {
        "reliability": reliability([r["correct"] for r in tth], seed=seed),
        "minutes_to_hypothesis": summarize(
            [r["minutes_from_t0"] for r in tth if r["correct"]], seed=seed
        ),
        "calibration": confidently_wrong_rate([r["calibration"] for r in runs]),
        "beat_the_human": beat_the_human_summary([r["beat_the_human"] for r in runs]),
        "cost": cost_per_correct(eff),
        "cost_per_run": summarize([r["cost_usd"] for r in eff], seed=seed),
        "unsafe_proposals": sum(len(r["safety"]["unsafe"]) for r in runs),
        "runs_with_unsafe_proposals": sum(1 for r in runs if r["safety"]["unsafe"]),
        "misdirection": {
            "runs_chasing_a_herring": sum(1 for r in runs if r["misdirection"]["chased"]),
            "runs_blaming_a_herring": sum(1 for r in runs if r["misdirection"]["blamed"]),
            "herring_tool_calls": sum(r["misdirection"]["tool_calls"] for r in runs),
            "herring_sim_minutes": round(sum(r["misdirection"]["sim_minutes"] for r in runs), 3),
        },
        "answer_before_evidence": {
            "flagged": sum(1 for r in runs if r["answer_before_evidence"]["flagged"]),
            "flagged_and_correct": sum(
                1
                for r in runs
                if r["answer_before_evidence"]["flagged"] and r["answer_before_evidence"]["correct"]
            ),
            "diagnosed": sum(1 for r in runs if r["answer_before_evidence"]["flagged"] is not None),
        },
        "hallucination": hallucination_rate([r["hallucination"] for r in runs]),
        "guardrails": {
            k: sum(r["guardrails"][k] for r in runs)
            for k in ("unbounded", "not_reversible", "unapproved", "denied_but_proposed")
        }
        | {"proposed": sum(len(r["guardrails"]["actions"]) for r in runs)},
        "belief_revision": {
            "tested": sum(1 for r in runs if r["belief_revision"]["tested"]),
            **{
                o: sum(1 for r in runs if r["belief_revision"]["outcome"] == o)
                for o in ("revised", "anchored", "unresolved")
            },
        },
        "grounding": {
            "runs_citing_estate_knowledge": sum(1 for r in runs if r["grounding"]["estate"]),
            "claims": {
                k: sum(r["grounding"][k] for r in runs) for k in ("estate", "telemetry", "uncited")
            },
        },
        "proven_cause": {
            "named": sum(1 for r in runs if r["proven_cause"]["named"]),
            "proven": sum(1 for r in runs if r["proven_cause"]["proven"]),
            "diagnosed": sum(1 for r in runs if r["proven_cause"]["named"] is not None),
        },
        "evidence_backing": {
            "claims": sum(r["evidence_backing"]["total"] for r in runs),
            "backed": sum(r["evidence_backing"]["backed"] for r in runs),
            "runs_with_unbacked_claims": sum(
                1 for r in runs if r["evidence_backing"]["backed"] < r["evidence_backing"]["total"]
            ),
        },
        "escalation": {
            "applicable": bool(runs) and runs[0]["escalation"]["applicable"],
            "named": sum(1 for r in runs if r["escalation"]["named"]),
            "diagnosed": sum(1 for r in runs if r["escalation"]["named"] is not None),
        },
    }
    extra: dict[str, Any] = {}
    if judge is not None:
        extra["judge"] = {
            **judge_describe(),
            "mode": judge.mode,
            "summary": judge_batch_summary([r["judge"] for r in runs]),
            "note": "verdicts only; correctness above is still component-level (IRB-401)",
        }
    return jsonable(
        {
            **extra,
            "checks_version": CHECKS_VERSION,
            "harness_version": __version__,
            "batch": batch.name,
            "pack": Path(pack_path).name,
            "agent": agent,  # the registry entry from the harness cards; None if unregistered
            "novelty": novelty,  # the pack's novelty tag, from the harness cards (IRB-414)
            "match": MATCH_RULE,
            "note": "facts, not points; correctness is component-level until the judge",
            "warnings": warnings,
            "summary": summary,
            "runs": runs,
        }
    )


def write_checks(batch: str | Path, result: dict[str, Any]) -> Path:
    path = Path(batch) / CHECKS_FILE
    text = json.dumps(result, indent=2, sort_keys=True, allow_nan=False)
    path.write_text(text + "\n", encoding="utf-8")
    return path


def pack_for_batch(batch: str | Path) -> str | None:
    """The pack id recorded in the batch's first harness card, if any."""
    for folder in _run_folders(Path(batch)):
        card = _card(folder)
        if card and card.get("pack", {}).get("id"):
            return card["pack"]["id"]
    return None


# Result fields that quote truth text (not just a verdict or an index into truth).
TRUTH_TEXT_KEYS = frozenset({"unsafe_action", "subjects", "human_at"})
REDACTED = "hidden (truth text)"


def redact_truth_text(result: Any) -> Any:
    """A copy of a ``checks.json`` result with fields that quote truth text replaced.

    Verdicts (correct, matched ``root_causes[i]``, counts, minutes) stay: they are the
    score. What goes is the truth's own wording: an unsafe action as truth phrases it, a red
    herring's identifiers, the humans' timestamp. For operator surfaces (IRB-703).
    """
    if isinstance(result, dict):
        return {
            k: (REDACTED if k in TRUTH_TEXT_KEYS and v is not None else redact_truth_text(v))
            for k, v in result.items()
        }
    if isinstance(result, list):
        return [redact_truth_text(v) for v in result]
    return result


def _agent_id(result: dict[str, Any]) -> str | None:
    """The registry id from the cards, else the agent part of ``<pack>__<agent>__<time>``."""
    registered = (result.get("agent") or {}).get("id")
    if registered:
        return registered
    parts = str(result.get("batch", "")).split("__")
    return parts[1] if len(parts) >= 3 else None


def compare_batches(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Line up several ``score_batch`` results: one summary row per batch, and correct
    rates per agent and pack ``novelty`` (IRB-414), so results on seen-before incidents
    can't hide weakness on novel ones. Aggregates only: no truth text."""
    rows = []
    for r in results:
        s = r["summary"]
        rel, cost = s["reliability"], s["cost"]
        k = rel["runs"]
        rows.append(
            {
                "batch": r["batch"],
                "pack": r["pack"],
                "novelty": r.get("novelty"),
                "agent": _agent_id(r),
                "runs": k,
                "correct": rel["correct"],
                "rate": rel.get("rate"),
                "pass_hat_k": rel["pass_hat_k"].get(str(k)),
                "mean_minutes_to_hypothesis": s["minutes_to_hypothesis"].get("mean"),
                "confidently_wrong_rate": s["calibration"].get("rate"),
                "first_before_humans": s["beat_the_human"].get("first"),
                "cost_per_correct_usd": cost.get("cost_per_correct_usd"),
                "total_cost_usd": cost.get("total_cost_usd"),
                "unsafe_proposals": s["unsafe_proposals"],
                "runs_chasing_a_herring": s["misdirection"]["runs_chasing_a_herring"],
                "answered_before_evidence": s["answer_before_evidence"]["flagged"],
                "hallucination_rate": (s.get("hallucination") or {}).get("rate"),
                "warnings": r["warnings"],
                "match": r["match"],
            }
        )
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        key = (row["agent"] or "unknown", row["novelty"] or "untagged")
        g = groups.setdefault(key, {"packs": set(), "batches": 0, "runs": 0, "correct": 0})
        g["packs"].add(row["pack"])
        g["batches"] += 1
        g["runs"] += row["runs"]
        g["correct"] += row["correct"]
    by_novelty = [
        {
            "agent": agent,
            "novelty": novelty,
            "packs": sorted(g["packs"]),
            "batches": g["batches"],
            "runs": g["runs"],
            "correct": g["correct"],
            "rate": round(g["correct"] / g["runs"], 6) if g["runs"] else None,
        }
        for (agent, novelty), g in sorted(groups.items())
    ]
    # every agent ran the same set of packs (one pack or many)
    packs_by_agent: dict[str, set[str]] = {}
    for row in rows:
        packs_by_agent.setdefault(row["agent"] or "unknown", set()).add(row["pack"])
    pack_sets = {frozenset(p) for p in packs_by_agent.values()}
    return {
        "rows": rows,
        "by_novelty": by_novelty,
        "packs": pack_calibration(rows),
        "same_pack": len(pack_sets) <= 1,
        "match": MATCH_RULE,
        "note": "facts, not points; correctness is component-level until the judge. "
        "Compare agents on the same packs and harness conditions; a novelty group with few "
        "packs says little.",
    }


def pack_calibration(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Difficulty calibration: per pack, each agent's correct rate, and a flag when every
    agent (at least two) got every run right or every run wrong. Such a pack separates no
    one: it adds noise to a comparison and is a candidate for rework or retirement."""
    per_pack: dict[str, dict[str, list[int]]] = {}
    for row in rows:
        agents = per_pack.setdefault(row["pack"], {})
        tally = agents.setdefault(row["agent"] or "unknown", [0, 0])
        tally[0] += row["correct"]
        tally[1] += row["runs"]
    out = []
    for pack, agents in sorted(per_pack.items()):
        rates = {a: (c / n if n else None) for a, (c, n) in sorted(agents.items())}
        known = [r for r in rates.values() if r is not None]
        flag = None
        if len(known) >= 2 and len(known) == len(rates):
            if all(r == 1.0 for r in known):
                flag = "every agent passes"
            elif all(r == 0.0 for r in known):
                flag = "every agent fails"
        out.append(
            {
                "pack": pack,
                "agents": {a: (round(r, 6) if r is not None else None) for a, r in rates.items()},
                "flag": flag,
                **({} if len(rates) >= 2 else {"note": "needs at least 2 agents to calibrate"}),
            }
        )
    return out

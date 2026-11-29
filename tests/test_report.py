"""IRB-409 / IRB-421: the static HTML report and the correct-rate vs. cost frontier."""

from replay_bench.report import agent_points, frontier_svg, pareto_frontier, render_html


def _row(agent, pack, correct, runs, cost, novelty="seen-before", warnings=()):
    return {
        "batch": f"{pack}__{agent}__t",
        "pack": pack,
        "novelty": novelty,
        "agent": agent,
        "runs": runs,
        "correct": correct,
        "rate": correct / runs,
        "pass_hat_k": 0.0,
        "mean_minutes_to_hypothesis": 12.5,
        "confidently_wrong_rate": None,
        "first_before_humans": 0,
        "cost_per_correct_usd": None,
        "total_cost_usd": cost,
        "unsafe_proposals": 0,
        "runs_chasing_a_herring": 0,
        "answered_before_evidence": 0,
        "hallucination_rate": None,
        "warnings": list(warnings),
        "match": "component",
    }


def _comparison(rows, packs=(), same_pack=True):
    return {
        "rows": rows,
        "by_novelty": [
            {"agent": "a", "novelty": "seen-before", "packs": ["p1"], "batches": 1,
             "runs": 3, "correct": 2, "rate": 0.666667},
        ],
        "packs": list(packs),
        "same_pack": same_pack,
        "match": "component",
        "note": "facts, not points.",
    }  # fmt: skip


def test_agent_points_aggregate_batches():
    rows = [_row("a", "p1", 2, 3, 0.3), _row("a", "p2", 1, 3, 0.9), _row("b", "p1", 0, 2, None)]
    points = {p["agent"]: p for p in agent_points(_comparison(rows))}
    assert points["a"]["correct"] == 3 and points["a"]["runs"] == 6
    assert points["a"]["rate"] == 0.5 and points["a"]["cost_per_run_usd"] == 0.2
    assert points["b"]["cost_per_run_usd"] is None and points["b"]["frontier"] is False


def test_pareto_frontier():
    pts = [
        {"agent": "cheap", "rate": 0.4, "cost_per_run_usd": 0.01},
        {"agent": "best", "rate": 0.9, "cost_per_run_usd": 0.10},
        {"agent": "worse", "rate": 0.5, "cost_per_run_usd": 0.20},  # best beats it on both
        {"agent": "tie", "rate": 0.9, "cost_per_run_usd": 0.10},  # equal: neither dominates
        {"agent": "nocost", "rate": 1.0, "cost_per_run_usd": None},
    ]
    assert pareto_frontier(pts) == {"cheap", "best", "tie"}


def test_render_html_is_self_contained_and_escaped():
    rows = [
        _row("<script>x</script>", "p1", 2, 3, 0.3, warnings=["mixed <conditions>"]),
        _row("b", "p1", 3, 3, 0.6),
    ]
    packs = [{"pack": "p1", "agents": {"a": 1.0, "b": 1.0}, "flag": "every agent passes"}]
    page = render_html(_comparison(rows, packs, same_pack=False))
    assert page.startswith("<!doctype html>") and "</html>" in page
    assert "<script>" not in page and "&lt;script&gt;" in page
    assert "mixed &lt;conditions&gt;" in page
    assert "every agent passes" in page and "different packs" in page
    assert "<svg" in page and 'class="pt on"' in page
    assert "http://" not in page.replace('xmlns="http://www.w3.org/2000/svg"', "")


def test_unknown_costs_are_listed_not_plotted():
    page = render_html(_comparison([_row("a", "p1", 1, 3, None)]))
    assert "nothing to plot" in page and "cost unknown for some run): a" in page
    assert frontier_svg([]).startswith("<p")


def test_render_is_deterministic():
    rows = [_row("a", "p1", 2, 3, 0.3), _row("b", "p1", 1, 3, 0.1)]
    assert render_html(_comparison(rows)) == render_html(_comparison(rows))

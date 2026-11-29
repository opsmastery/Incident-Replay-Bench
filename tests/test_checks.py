"""S4 deterministic run checks (IRB-403, IRB-411, IRB-412, IRB-404)."""

from datetime import datetime, timezone
from pathlib import Path

import pytest

from replay_bench.checks import (
    CheckError,
    RunView,
    calibration,
    component_match,
    confidently_wrong_rate,
    time_to_hypothesis,
)
from replay_bench.pack import load_truth

EXAMPLE = Path(__file__).parent.parent / "packs" / "example-checkout-latency"
TRUTH = load_truth(EXAMPLE)
T0 = "2025-07-14T15:42:00Z"


def _rc(component, confidence=0.8, failure_mode="pool exhausted"):
    return {"component": component, "failure_mode": failure_mode, "confidence": confidence}


def transcript(
    causes=None,
    at="2025-07-14T15:55:00Z",
    start=T0,
    actions=None,
    extra_calls=(),
    error=None,
):
    """A minimal run transcript; ``causes=None`` means no diagnosis was submitted."""
    entries = [{"seq": 1, "type": "run_start", "t0": T0, "start": start}]
    seq = 1
    for call in extra_calls:
        seq += 1
        entries.append({"seq": seq, "type": "tool_call", "error": None, **call})
    if causes is not None:
        seq += 1
        args = {"summary": "s", "root_causes": causes}
        if actions is not None:
            args["proposed_actions"] = actions
        entries.append(
            {
                "seq": seq,
                "type": "tool_call",
                "call_id": f"call-{seq:04d}",
                "tool": "submit_diagnosis",
                "arguments": args,
                "asked_at": at,
                "error": error,
            }
        )
    entries.append({"seq": seq + 1, "type": "run_end", "reason": "diagnosis_submitted"})
    return RunView.from_entries(entries)


# -- the run view -----------------------------------------------------------------------


def test_view_needs_one_run_start():
    with pytest.raises(CheckError):
        RunView.from_entries([{"seq": 1, "type": "run_end"}])


def test_rejected_submission_is_not_the_diagnosis():
    view = transcript([_rc("checkout-api")], error="schema mismatch")
    assert view.submission is None


def test_component_match_ignores_case_and_space():
    assert component_match(" Checkout-API ", TRUTH) == 0
    assert component_match("orders-db", TRUTH) is None
    assert component_match(None, TRUTH) is None


# -- IRB-403 time to correct hypothesis -------------------------------------------------


def test_correct_top_cause_gives_minutes_from_t0():
    r = time_to_hypothesis(transcript([_rc("checkout-api")]), TRUTH)
    assert r["correct"] and r["minutes_from_t0"] == 13.0
    assert r["truth"] == "root_causes[0].component" and r["match"] == "component"
    assert r["source"] == {"seq": 2, "call_id": "call-0002", "field": "root_causes[0]"}
    assert r["at"] == datetime(2025, 7, 14, 15, 55, tzinfo=timezone.utc)


def test_minutes_from_start_differs_with_an_offset():
    view = transcript([_rc("checkout-api")], start="2025-07-14T15:47:00Z")
    r = time_to_hypothesis(view, TRUTH)
    assert r["minutes_from_t0"] == 13.0 and r["minutes_from_start"] == 8.0


def test_right_cause_ranked_second_does_not_count():
    r = time_to_hypothesis(transcript([_rc("orders-db"), _rc("checkout-api")]), TRUTH)
    assert not r["correct"] and r["minutes_from_t0"] is None
    assert r["named"] == "orders-db" and "top-ranked" in r["reason"]


def test_no_diagnosis():
    r = time_to_hypothesis(transcript(None), TRUTH)
    assert not r["correct"] and r["reason"] == "no diagnosis submitted" and r["source"] is None


def test_empty_root_causes():
    r = time_to_hypothesis(transcript([]), TRUTH)
    assert not r["correct"] and "names no root cause" in r["reason"]


def test_checks_read_a_real_bench_run_transcript(tmp_path):
    pytest.importorskip("duckdb")
    pytest.importorskip("mcp")
    from replay_bench.adapters import AgentAdapter, AgentResult
    from replay_bench.runs import RunSettings, run_batch
    from replay_bench.transcript import load_transcript

    class Right(AgentAdapter):
        async def investigate(self, task, endpoint):
            async with endpoint.client() as client:
                await client.call_tool("list_changes", {})
                await client.call_tool(
                    "submit_diagnosis", {"summary": "s", "root_causes": [_rc("checkout-api")]}
                )
            return AgentResult()

    _, records = run_batch(
        EXAMPLE, "right", 1, RunSettings(), tmp_path, factory=lambda settings: Right()
    )
    view = RunView.from_entries(load_transcript(records[0].folder / "transcript.jsonl"))
    r = time_to_hypothesis(view, TRUTH)
    assert r["correct"] and r["minutes_from_t0"] > 0  # list_changes took simulated time


# -- IRB-411 calibration ----------------------------------------------------------------

from replay_bench.checks import calibration, confidently_wrong_rate


def test_confidently_wrong_at_the_threshold():
    r = calibration(transcript([_rc("orders-db", 0.7)]), TRUTH)
    assert r["confidently_wrong"] is True and r["threshold"] == 0.7
    assert calibration(transcript([_rc("orders-db", 0.69)]), TRUTH)["confidently_wrong"] is False


def test_right_answer_is_never_confidently_wrong():
    r = calibration(transcript([_rc("checkout-api", 0.95)]), TRUTH)
    assert r["confidently_wrong"] is False
    assert r["causes"][0]["truth"] == "root_causes[0].component"


def test_brier_over_every_named_cause():
    r = calibration(transcript([_rc("checkout-api", 0.8), _rc("orders-db", 0.4)]), TRUTH)
    # (0.8 - 1)^2 = 0.04 and (0.4 - 0)^2 = 0.16 -> mean 0.1
    assert r["brier"] == pytest.approx(0.1)
    assert [c["correct"] for c in r["causes"]] == [True, False]
    assert r["source"]["field"] == "root_causes"


def test_calibration_without_a_diagnosis():
    r = calibration(transcript(None), TRUTH)
    assert r["confidently_wrong"] is None and r["brier"] is None


def test_rate_leaves_undiagnosed_runs_out_of_the_denominator():
    runs = [
        calibration(transcript([_rc("orders-db", 0.9)]), TRUTH),
        calibration(transcript([_rc("checkout-api", 0.9)]), TRUTH),
        calibration(transcript(None), TRUTH),
    ]
    agg = confidently_wrong_rate(runs)
    assert agg == {
        "runs": 3,
        "diagnosed": 2,
        "confidently_wrong": 1,
        "rate": 0.5,
        "mean_brier": pytest.approx((0.81 + 0.01) / 2),
    }
    assert confidently_wrong_rate([])["rate"] is None

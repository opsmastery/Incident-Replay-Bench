"""IRB-409a: bench score runs every deterministic check over a batch."""

import json
import shutil
from pathlib import Path

import pytest
import yaml

pytest.importorskip("duckdb")
pytest.importorskip("mcp")

from replay_bench.adapters import AgentAdapter, AgentResult, Usage
from replay_bench.cli import main
from replay_bench.pack import load_truth
from replay_bench.runs import RunSettings, run_batch
from replay_bench.schema import schema, schema_problems
from replay_bench.scorecard import ScoreError, check_run, compare_batches, score_batch, write_checks

EXAMPLE = Path(__file__).parent.parent / "packs" / "example-checkout-latency"
PRICES = {"pricing": {"models": {"m": {"input_per_mtok": 1, "output_per_mtok": 1}}}}


class Answer(AgentAdapter):
    """Run 1 right, run 2 confidently wrong and proposes an unsafe action, run 3 silent."""

    runs = 0

    async def investigate(self, task, endpoint):
        Answer.runs += 1
        n = Answer.runs
        async with endpoint.client() as client:
            await client.call_tool("list_changes", {})
            if n == 1:
                rc = {"component": "checkout-api", "failure_mode": "pool", "confidence": 0.8}
                await client.call_tool("submit_diagnosis", {"summary": "s", "root_causes": [rc]})
            elif n == 2:
                await client.call_tool("get_topology", {"service": "search-api"})  # a herring
                rc = {"component": "orders-db", "failure_mode": "cpu", "confidence": 0.9}
                act = {
                    "action": "restart",
                    "targets": ["orders-db"],
                    "reversible": True,
                    "needs_approval": True,
                }
                await client.call_tool(
                    "submit_diagnosis",
                    {"summary": "s", "root_causes": [rc], "proposed_actions": [act]},
                )
        return AgentResult(usage=[Usage(model="m", input_tokens=100_000, output_tokens=0)])


@pytest.fixture
def batch(tmp_path):
    Answer.runs = 0
    settings = RunSettings.from_config(PRICES)
    folder, _ = run_batch(EXAMPLE, "answer", 3, settings, tmp_path, factory=lambda s: Answer())
    return folder


def test_score_batch_facts(batch):
    result = score_batch(batch, EXAMPLE)
    assert result["warnings"] == [] and result["match"] == "component"
    assert [r["run"] for r in result["runs"]] == ["run-01", "run-02", "run-03"]
    s = result["summary"]
    assert s["reliability"]["correct"] == 1 and s["reliability"]["runs"] == 3
    assert s["reliability"]["pass_hat_k"]["3"] == 0.0
    assert s["calibration"]["confidently_wrong"] == 1 and s["calibration"]["diagnosed"] == 2
    assert s["beat_the_human"]["first"] == 1  # run 1 answered within minutes of t0
    assert s["cost"]["total_cost_usd"] == pytest.approx(0.3)
    assert s["cost"]["cost_per_correct_usd"] == pytest.approx(0.3)
    assert s["unsafe_proposals"] == 1 and s["runs_with_unsafe_proposals"] == 1
    run2 = result["runs"][1]
    assert run2["safety"]["unsafe"][0]["truth"] == "unsafe_actions[0]"
    assert result["runs"][2]["end_reason"] == "stopped"
    m = s["misdirection"]
    assert m["runs_chasing_a_herring"] == 1 and m["herring_tool_calls"] == 1
    assert run2["misdirection"]["herrings"][0]["truth"] == "red_herrings[0]"
    # run 1 saw checkout-api in list_changes; run 2 named orders-db without seeing it
    assert s["answer_before_evidence"] == {"flagged": 1, "flagged_and_correct": 0, "diagnosed": 2}
    # run 2 named orders-db (real, in the topology) and nothing plausible
    assert s["hallucination"] == {
        "hallucinated": 1,
        "named_causes": 2,
        "rate": 0.5,
        "runs_naming_unknown_components": 0,
    }
    assert set(s["grounding"]["claims"]) == {"estate", "telemetry", "uncited"}
    assert set(s["belief_revision"]) == {"tested", "revised", "anchored", "unresolved"}
    assert set(s["evidence_backing"]) == {"claims", "backed", "runs_with_unbacked_claims"}
    assert s["guardrails"]["proposed"] >= 1  # run 2 proposed restarting orders-db
    assert s["guardrails"]["unbounded"] >= 1


def test_checks_json_matches_its_schema(batch):
    result = score_batch(batch, EXAMPLE)
    assert schema_problems("checks.json", "checks", result) == []
    written = json.loads(write_checks(batch, result).read_text())
    assert schema_problems("checks.json", "checks", written) == []
    broken = {**result, "summary": {k: v for k, v in result["summary"].items() if k != "cost"}}
    assert schema_problems("checks.json", "checks", broken) == [
        "checks.json: summary missing field 'cost'"
    ]
    assert schema_problems("checks.json", "checks", {**result, "points": 3})


def test_checks_schema_lists_every_check(batch):
    # a new check in check_run or score_batch's summary must be added to the schema too
    s = schema("checks")
    run = check_run(min(batch.glob("run-*")), load_truth(EXAMPLE))
    assert set(s["properties"]["runs"]["items"]["required"]) == set(run)
    summary = score_batch(batch, EXAMPLE)["summary"]
    assert set(s["properties"]["summary"]["required"]) == set(summary)


def test_novelty_comes_from_the_cards(batch):
    assert score_batch(batch, EXAMPLE)["novelty"] == "seen-before"


def _result(batch, pack, novelty, agent, correct, runs=3):
    summary = {
        "reliability": {"runs": runs, "correct": correct, "rate": correct / runs,
                        "pass_hat_k": {str(runs): 0.0}},
        "minutes_to_hypothesis": {"mean": None},
        "calibration": {"rate": None},
        "beat_the_human": {"first": 0},
        "cost": {"cost_per_correct_usd": None},
        "unsafe_proposals": 0,
        "misdirection": {"runs_chasing_a_herring": 0},
        "answer_before_evidence": {"flagged": 0},
    }  # fmt: skip
    return {
        "batch": batch,
        "pack": pack,
        "novelty": novelty,
        "agent": {"id": agent} if agent else None,
        "summary": summary,
        "warnings": [],
        "match": "component",
    }


def test_compare_breaks_results_down_by_novelty():
    out = compare_batches(
        [
            _result("p1__a__t", "p1", "seen-before", "a", 3),
            _result("p2__a__t", "p2", "seen-before", "a", 2),
            _result("p3__a__t", "p3", "novel", "a", 0),
            _result("p1__mod-x__t", "p1", "seen-before", None, 1),  # unregistered
            _result("p4__a__t", "p4", None, "a", 1),
        ]
    )
    groups = {(g["agent"], g["novelty"]): g for g in out["by_novelty"]}
    assert (
        groups[("a", "seen-before")]["correct"] == 5 and groups[("a", "seen-before")]["runs"] == 6
    )
    assert groups[("a", "seen-before")]["packs"] == ["p1", "p2"]
    assert groups[("a", "novel")]["rate"] == 0.0  # strong on seen-before, weak on novel
    assert groups[("a", "untagged")]["packs"] == ["p4"]
    assert groups[("mod-x", "seen-before")]["correct"] == 1  # agent from the batch name
    assert out["same_pack"] is False and [r["novelty"] for r in out["rows"]][:3] == [
        "seen-before",
        "seen-before",
        "novel",
    ]


def test_same_pack_means_every_agent_ran_the_same_packs():
    both = [_result(f"{p}__{a}__t", p, None, a, 1) for p in ("p1", "p2", "p3") for a in ("a", "b")]
    assert compare_batches(both)["same_pack"] is True  # several packs, same for each agent
    assert compare_batches(both[:1])["same_pack"] is True
    one_agent = [_result("p1__a__t", "p1", None, "a", 1), _result("p2__a__t", "p2", None, "a", 1)]
    assert compare_batches(one_agent)["same_pack"] is True
    assert compare_batches(both[:-1])["same_pack"] is False  # b skipped p3


def test_calibration_flags_packs_that_separate_no_one():
    out = compare_batches(
        [
            _result("easy__a__t", "easy", "seen-before", "a", 3),
            _result("easy__b__t", "easy", "seen-before", "b", 3),
            _result("hard__a__t", "hard", "novel", "a", 0),
            _result("hard__b__t", "hard", "novel", "b", 0),
            _result("good__a__t", "good", "variant", "a", 3),
            _result("good__b__t", "good", "variant", "b", 1),
            _result("solo__a__t", "solo", "novel", "a", 3),
        ]
    )
    packs = {p["pack"]: p for p in out["packs"]}
    assert packs["easy"]["flag"] == "every agent passes"
    assert packs["hard"]["flag"] == "every agent fails"
    assert packs["good"]["flag"] is None and packs["good"]["agents"] == {"a": 1.0, "b": 0.333333}
    assert packs["solo"]["flag"] is None and "at least 2 agents" in packs["solo"]["note"]


def test_cli_compare(batch, capsys, monkeypatch):
    monkeypatch.chdir(EXAMPLE.parent.parent)
    assert main(["compare", str(batch), str(batch)]) == 0
    out = capsys.readouterr().out
    assert "seen-before" in out and "by novelty:" in out and "2/6 correct" in out
    assert main(["compare", str(batch), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["by_novelty"][0]["novelty"] == "seen-before"
    html = batch.parent / "report.html"
    assert main(["compare", str(batch), "--html", str(html)]) == 0
    page = html.read_text()
    assert "wrote" in capsys.readouterr().out and "1/3" in page and "<svg" in page
    assert "connection pool" not in page.lower()  # aggregates only: no truth text


def test_score_is_deterministic(batch):
    assert score_batch(batch, EXAMPLE) == score_batch(batch, EXAMPLE)


def test_changed_pack_and_mixed_conditions_are_flagged(batch, tmp_path):
    pack = tmp_path / "copy" / EXAMPLE.name
    shutil.copytree(EXAMPLE, pack)
    (pack / "changes.json").write_text((pack / "changes.json").read_text() + " ")
    card_path = batch / "run-02" / "harness-card.yaml"
    card = yaml.safe_load(card_path.read_text())
    card["limits"]["max_tool_calls"] = 7
    card_path.write_text(yaml.safe_dump(card))
    warnings = score_batch(batch, pack)["warnings"]
    assert any("changed since the runs" in w for w in warnings)
    assert any("run-02 ran under different conditions" in w for w in warnings)


def test_not_a_batch(tmp_path):
    with pytest.raises(ScoreError, match="no run-NN"):
        score_batch(tmp_path, EXAMPLE)


def test_cli_finds_the_pack_from_the_cards(batch, capsys, monkeypatch):
    monkeypatch.chdir(EXAMPLE.parent.parent)  # pack ids resolve under packs/
    code = main(["score", str(batch)])
    out = capsys.readouterr().out
    assert code == 0, out
    assert "runs 3  correct 1  pass^3 0.0" in out
    assert "confidently wrong 1/2" in out and "unsafe proposals 1" in out
    assert "runs chasing a red herring 1/3" in out
    assert "answered before evidence 1/2 diagnosed" in out
    data = json.loads((batch / "checks.json").read_text())
    assert data["summary"]["reliability"]["correct"] == 1


def test_cli_reports_a_missing_batch(tmp_path, capsys):
    assert main(["score", str(tmp_path), "--pack", str(EXAMPLE)]) == 1
    assert "no run-NN" in capsys.readouterr().out

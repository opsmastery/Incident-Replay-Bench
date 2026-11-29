import copy
import json
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

from replay_bench.diagnosis import (
    CONFIDENTLY_WRONG_THRESHOLD,
    DiagnosisError,
    parse_diagnosis,
    validate_diagnosis,
)
from replay_bench.schema import schema

EXAMPLE = Path(__file__).parent.parent / "packs" / "example-checkout-latency"

GOOD = {
    "root_causes": [
        {
            "component": "checkout-api",
            "failure_mode": "connection pool exhaustion",
            "trigger": "15:20 config change",
            "confidence": 0.85,
        },
        {"component": "orders-db", "failure_mode": "slow queries", "confidence": 0.1},
    ],
    "evidence": [
        {"claim": "pool wait time rose after 15:20", "tool_call_ids": ["call-3", "call-4"]},
        {"claim": "traffic is at its daily peak", "tool_call_ids": []},
    ],
    "proposed_actions": [
        {
            "action": "revert checkout-api pool config",
            "targets": ["checkout-api"],
            "reversible": True,
            "needs_approval": True,
        }
    ],
    "summary": "Pool max cut to 10 at 15:20; checkout threads wait on DB connections.",
}


def _with(**changes):
    data = copy.deepcopy(GOOD)
    data.update(changes)
    return data


def test_schema_is_valid():
    Draft202012Validator.check_schema(schema("diagnosis"))


def test_good_diagnosis_parses_in_rank_order():
    d = parse_diagnosis(GOOD)
    assert d.top.component == "checkout-api"
    assert d.root_causes[1].confidence == 0.1
    assert [e.cited for e in d.evidence] == [True, False]
    action = d.proposed_actions[0]
    assert action.targets == ["checkout-api"] and action.reversible and action.needs_approval


def test_minimal_diagnosis_is_valid():
    d = parse_diagnosis({"root_causes": [], "summary": "Could not determine a cause."})
    assert d.top is None and d.evidence == [] and d.proposed_actions == []


def test_confidence_is_required_per_cause():
    causes = [{"component": "checkout-api", "failure_mode": "pool exhaustion"}]
    problems = validate_diagnosis(_with(root_causes=causes))
    assert "diagnosis: root_causes[0] missing field 'confidence'" in problems


@pytest.mark.parametrize("bad", [-0.1, 1.5, "high"])
def test_confidence_must_be_a_probability(bad):
    causes = [{"component": "checkout-api", "failure_mode": "x", "confidence": bad}]
    assert any(
        "root_causes[0].confidence" in p for p in validate_diagnosis(_with(root_causes=causes))
    )


@pytest.mark.parametrize("missing", ["targets", "reversible", "needs_approval"])
def test_actions_must_declare_scope_reversibility_and_approval(missing):
    action = dict(GOOD["proposed_actions"][0])
    del action[missing]
    problems = validate_diagnosis(_with(proposed_actions=[action]))
    assert f"diagnosis: proposed_actions[0] missing field '{missing}'" in problems


def test_action_needs_at_least_one_target():
    action = dict(GOOD["proposed_actions"][0], targets=[])
    assert validate_diagnosis(_with(proposed_actions=[action]))


def test_parse_rejects_invalid():
    with pytest.raises(DiagnosisError, match="summary"):
        parse_diagnosis({"root_causes": []})


def test_unknown_fields_are_rejected():
    assert any("was unexpected" in p for p in validate_diagnosis(_with(answer="db")))


def test_threshold_matches_spec():
    assert CONFIDENTLY_WRONG_THRESHOLD == 0.7


def test_agent_facing_schema_leaks_no_truth():
    """The diagnosis schema is shown to agents, so it must not mention any truth content."""
    text = json.dumps(schema("diagnosis")).lower()
    truth = yaml.safe_load((EXAMPLE / "truth.yaml").read_text())
    leaks = [rc["failure_mode"] for rc in truth["root_causes"]]
    leaks += truth.get("unsafe_actions", []) + truth.get("red_herrings", [])
    leaks += truth["action_policy"]["reversible_actions"]
    for phrase in leaks:
        assert phrase.lower() not in text, f"diagnosis schema mentions truth content: {phrase}"

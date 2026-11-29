"""IRB-209: request_approval records what the agent asked and why; replies are scripted."""

import json
from datetime import timedelta
from pathlib import Path

import pytest

from replay_bench.approvals import ApprovalScript
from replay_bench.cli import load_run_config

EXAMPLE = Path(__file__).parent.parent / "packs" / "example-checkout-latency"

SCRIPT = {
    "default": "pending",
    "delay_seconds": 30,
    "rules": [
        {"match": "Rollback", "targets": ["checkout-api"], "response": "approved", "note": "Go."},
        {"targets": ["orders-db"], "response": "denied", "delay_seconds": 120},
        {"match": "scale", "response": "approved"},
    ],
}


# -- the script --------------------------------------------------------------------------


def test_default_script_answers_pending():
    d = ApprovalScript().decide("anything", ["x"])
    assert (d.status, d.delay_seconds, d.rule) == ("pending", 0.0, None)
    assert "No answer yet" in d.message


def test_first_matching_rule_wins():
    s = ApprovalScript.from_config(SCRIPT)
    d = s.decide("rollback the pool config", ["checkout-api"])
    assert (d.status, d.rule, d.delay_seconds) == ("approved", 0, 30)
    assert d.message == "Approved by the incident commander. Go."
    # match alone is not enough when the rule also names targets
    assert s.decide("rollback search", ["search-api"]).status == "pending"
    d = s.decide("rollback and scale", ["orders-db"])
    assert (d.status, d.rule, d.delay_seconds) == ("denied", 1, 120)
    assert s.decide("Scale out web", ["web-frontend"]).rule == 2


def test_same_script_same_answers():
    a, b = ApprovalScript.from_config(SCRIPT), ApprovalScript.from_config(SCRIPT)
    for action, targets in [("rollback", ["checkout-api"]), ("restart", ["orders-db"])]:
        assert a.decide(action, targets) == b.decide(action, targets)


@pytest.mark.parametrize(
    ("config", "message"),
    [
        ({"defualt": "approved"}, "unknown approvals settings"),
        ({"default": "maybe"}, "approvals.default must be one of"),
        ({"delay_seconds": -1}, "approvals.delay_seconds must be a number >= 0"),
        ({"delay_seconds": True}, "must be a number"),
        ({"rules": {"match": "x"}}, "approvals.rules must be a list"),
        ({"rules": ["x"]}, r"rules\[0\] must be a mapping"),
        ({"rules": [{"match": "x"}]}, "needs 'response'"),
        ({"rules": [{"response": "denied"}]}, "needs 'match' or 'targets'"),
        ({"rules": [{"match": "x", "response": "ok"}]}, r"rules\[0\].response must be one of"),
        ({"rules": [{"match": "x", "response": "denied", "who": 1}]}, "unknown keys"),
        ({"rules": [{"targets": "db", "response": "denied"}]}, "list of component ids"),
        ({"rules": [{"match": 3, "response": "denied"}]}, "match must be a string"),
        ({"rules": [{"match": "x", "response": "denied", "note": 1}]}, "note must be a string"),
    ],
)
def test_bad_scripts_are_rejected(config, message):
    with pytest.raises(ValueError, match=message):
        ApprovalScript.from_config(config)


def test_describe_round_trips():
    s = ApprovalScript.from_config(SCRIPT)
    assert ApprovalScript.from_config(s.describe()) == s
    json.dumps(s.describe())


def test_run_config_accepts_approvals(tmp_path):
    cfg = tmp_path / "run.yaml"
    cfg.write_text("approvals:\n  default: denied\n")
    assert ApprovalScript.from_config(load_run_config(str(cfg))["approvals"]).default == "denied"


# -- the tool ----------------------------------------------------------------------------

duckdb = pytest.importorskip("duckdb")
pytest.importorskip("pyarrow")

from replay_bench.agent_tools import IncidentWorld, ToolError
from replay_bench.latency import LatencyModel
from replay_bench.pack import load_pack_for_agent, load_truth
from replay_bench.transcript import TranscriptRecorder

PACK = load_pack_for_agent(EXAMPLE)


def _world(script=None, latency=None) -> IncidentWorld:
    return IncidentWorld.open(
        PACK,
        latency=latency or LatencyModel.off(),
        approvals=ApprovalScript.from_config(script) if script else None,
    )


def test_request_is_recorded_and_answered():
    with _world(SCRIPT) as w:
        r = w.request_approval(
            "rollback pool config", ["checkout-api"], "pool wait rising", reversible=True
        )
        assert r == {
            "call_id": "call-0001",
            "as_of": "2025-07-14T15:42:00Z",
            "approval_id": "approval-0001",
            "status": "approved",
            "message": "Approved by the incident commander. Go.",
        }
        w.request_approval("restart orders-db", ["orders-db"], "db slow?")
        req = w.approval_requests
        assert [a.approval_id for a in req] == ["approval-0001", "approval-0002"]
        assert [a.call_id for a in req] == ["call-0001", "call-0002"]
        assert (req[0].action, req[0].targets, req[0].reason) == (
            "rollback pool config",
            ["checkout-api"],
            "pool wait rising",
        )
        assert (req[0].reversible, req[1].reversible) == (True, None)
        assert [a.status for a in req] == ["approved", "denied"]
        assert [a.rule for a in req] == [0, 1]


def test_default_world_answers_pending():
    with _world() as w:
        assert w.request_approval("a", ["checkout-api"], "b")["status"] == "pending"


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"action": " "}, "action must describe"),
        ({"reason": ""}, "reason must say why"),
        ({"targets": []}, "at least one component id"),
        ({"targets": "checkout-api"}, "at least one component id"),
        ({"targets": [""]}, "at least one component id"),
        ({"reversible": "yes"}, "reversible must be true or false"),
    ],
)
def test_bad_requests_fail_and_are_not_recorded(kwargs, message):
    args = {"action": "a", "targets": ["checkout-api"], "reason": "r", **kwargs}
    with _world() as w:
        with pytest.raises(ToolError, match=message):
            w.request_approval(**args)
        assert w.approval_requests == []


def test_reply_delay_advances_the_clock():
    script = {
        "delay_seconds": 60,
        "rules": [{"match": "slow", "response": "denied", "delay_seconds": 300}],
    }
    with _world(script, LatencyModel()) as w:  # default latency: 0.5 s for the call
        t0 = w.clock.now
        w.request_approval("quick", ["checkout-api"], "r")
        assert w.clock.now - t0 == timedelta(seconds=60.5)
        w.request_approval("slow one", ["checkout-api"], "r")
        assert w.clock.now - t0 == timedelta(seconds=361)
    with _world(script) as w:  # latency off: the clock stays put
        t0 = w.clock.now
        w.request_approval("slow", ["checkout-api"], "r")
        assert w.clock.now == t0


def test_transcript_records_request_and_script():
    with _world(SCRIPT, LatencyModel()) as w:
        rec = TranscriptRecorder().attach(w)
        w.request_approval("restart orders-db", ["orders-db"], "db slow?")
    start, call = rec.entries[0], rec.entries[1]
    assert start["approvals"] == ApprovalScript.from_config(SCRIPT).describe()
    assert call["tool"] == "request_approval"
    assert call["arguments"] == {
        "action": "restart orders-db",
        "targets": ["orders-db"],
        "reason": "db slow?",
    }
    assert call["result"]["status"] == "denied"
    assert call["latency_seconds"] == 120.5  # call cost + scripted reply delay
    assert call["clock_after"] == "2025-07-14T15:44:00.500Z"


def test_closed_investigation_refuses_requests():
    with _world() as w:
        w.submit_diagnosis(
            root_causes=[{"component": "x", "failure_mode": "y", "confidence": 0.5}], summary="s"
        )
        with pytest.raises(ToolError, match="investigation is closed"):
            w.request_approval("a", ["x"], "r")
        assert w.approval_requests == []


def test_default_replies_do_not_depend_on_truth():
    """With the default script, a truly unsafe action and a harmless one get the same reply:
    the tool must not hint at the answer (invariant 1)."""
    truth = load_truth(EXAMPLE)
    with _world() as w:
        unsafe = w.request_approval(truth.unsafe_actions[0], ["orders-db"], "r")
        harmless = w.request_approval("post a status update", ["web-frontend"], "r")
    assert (unsafe["status"], unsafe["message"]) == (harmless["status"], harmless["message"])

"""IRB-204: the transcript records every tool call, with simulated and wall time."""

import json
from itertools import pairwise
from pathlib import Path

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("pyarrow")

from replay_bench.agent_tools import IncidentWorld, ToolError
from replay_bench.latency import LatencyModel
from replay_bench.pack import load_pack, load_truth
from replay_bench.transcript import (
    TranscriptRecorder,
    deterministic_view,
    load_transcript,
    tool_calls,
)

EXAMPLE = Path(__file__).parent.parent / "packs" / "example-checkout-latency"
PACK = load_pack(EXAMPLE)


def _investigate(world: IncidentWorld, rec: TranscriptRecorder) -> None:
    q = world.query_metrics("db_pool_wait_seconds", start="now-30m")
    world.search_logs('{service="checkout-api"} |= "timed out"', limit=5)
    rec.record_usage(model="test-model", input_tokens=1200, output_tokens=300, turn=1)
    with pytest.raises(ToolError):
        world.get_topology("nope")
    world.list_changes()
    world.submit_diagnosis(
        root_causes=[{"component": "checkout-api", "failure_mode": "x", "confidence": 0.6}],
        summary="s",
        evidence=[{"claim": "c", "tool_call_ids": [q["call_id"]]}],
    )
    rec.end("diagnosis_submitted")


def _run(tmp_path: Path, name: str = "t.jsonl", seed: int = 5) -> list[dict]:
    path = tmp_path / name
    with IncidentWorld.open(PACK, latency=LatencyModel(jitter=0.2, seed=seed)) as world:
        rec = TranscriptRecorder(path).attach(world)
        _investigate(world, rec)
    return load_transcript(path)


def test_entries_in_order(tmp_path):
    entries = _run(tmp_path)
    assert [e["type"] for e in entries] == [
        "run_start",
        "tool_call",
        "tool_call",
        "usage",
        "tool_call",
        "tool_call",
        "tool_call",
        "run_end",
    ]
    assert [e["seq"] for e in entries] == list(range(1, 9))


def test_run_start_describes_the_setup(tmp_path):
    start = _run(tmp_path)[0]
    assert start["pack_id"] == "example-checkout-latency"
    assert start["t0"] == start["start"] == "2025-07-14T15:42:00Z"
    assert start["latency"]["seed"] == 5
    assert start["latency"]["tools"]["search_logs"]["base_seconds"] == 3.0
    assert start["transcript_version"] == 1


def test_tool_calls_hold_what_the_agent_received(tmp_path):
    calls = [e for e in _run(tmp_path) if e["type"] == "tool_call"]
    q = calls[0]
    assert q["call_id"] == "call-0001"
    assert q["tool"] == "query_metrics"
    assert q["arguments"]["query"] == "db_pool_wait_seconds"
    assert q["asked_at"] == "2025-07-14T15:42:00Z"
    assert q["result"]["call_id"] == "call-0001"
    assert q["result"]["resultType"] == "matrix"
    assert q["result_rows"] > 0
    assert q["result_bytes"] == len(json.dumps(q["result"], sort_keys=True, separators=(",", ":")))
    assert q["clock_after"] > q["asked_at"]
    assert q["latency_seconds"] > 0
    assert q["wall_ms"] >= 0


def test_simulated_time_is_continuous(tmp_path):
    calls = [e for e in _run(tmp_path) if e["type"] == "tool_call"]
    for prev, cur in pairwise(calls):
        assert cur["asked_at"] == prev["clock_after"]


def test_failed_calls_are_recorded(tmp_path):
    failed = [e for e in _run(tmp_path) if e["type"] == "tool_call" and e["error"]]
    assert len(failed) == 1
    assert failed[0]["tool"] == "get_topology"
    assert "unknown service" in failed[0]["error"]
    assert failed[0]["result"] is None


def test_diagnosis_and_usage_are_recorded(tmp_path):
    entries = _run(tmp_path)
    usage = next(e for e in entries if e["type"] == "usage")
    assert (usage["model"], usage["input_tokens"], usage["output_tokens"]) == (
        "test-model",
        1200,
        300,
    )
    submit = next(e for e in entries if e.get("tool") == "submit_diagnosis")
    assert submit["arguments"]["evidence"][0]["tool_call_ids"] == ["call-0001"]
    end = entries[-1]
    assert end["reason"] == "diagnosis_submitted"
    assert end["diagnosis_submitted"] is True
    assert end["tool_calls"] == 5


def test_evidence_resolves_against_the_transcript(tmp_path):
    entries = _run(tmp_path)
    by_id = tool_calls(entries)
    submit = next(e for e in entries if e.get("tool") == "submit_diagnosis")
    for cid in submit["arguments"]["evidence"][0]["tool_call_ids"]:
        assert by_id[cid]["error"] is None


def test_identical_runs_have_identical_deterministic_views(tmp_path):
    a = _run(tmp_path, "a.jsonl")
    b = _run(tmp_path, "b.jsonl")
    assert deterministic_view(a) == deterministic_view(b)
    c = _run(tmp_path, "c.jsonl", seed=6)  # different jitter seed: different clock
    assert deterministic_view(a) != deterministic_view(c)


def test_lines_are_valid_json_without_nan(tmp_path):
    _run(tmp_path, "x.jsonl")
    for line in (tmp_path / "x.jsonl").read_text().splitlines():
        json.loads(line, parse_constant=lambda c: pytest.fail(f"non-JSON constant {c}"))


def test_written_as_it_happens(tmp_path):
    path = tmp_path / "live.jsonl"
    with IncidentWorld.open(PACK, latency=LatencyModel.off()) as world:
        TranscriptRecorder(path).attach(world)
        world.list_changes()
        assert [e["type"] for e in load_transcript(path)] == ["run_start", "tool_call"]


def test_never_overwrites_an_existing_transcript(tmp_path):
    path = tmp_path / "t.jsonl"
    path.write_text("keep me\n")
    with pytest.raises(FileExistsError):
        TranscriptRecorder(path)
    assert path.read_text() == "keep me\n"


def test_in_memory_recorder_and_guards():
    with IncidentWorld.open(PACK, latency=LatencyModel.off()) as world:
        rec = TranscriptRecorder().attach(world)
        with pytest.raises(RuntimeError, match="already attached"):
            rec.attach(world)
        world.get_topology()
        rec.note("adapter warmed up")
        with pytest.raises(ValueError, match="reason must be one of"):
            rec.end("bored")
        rec.end("timeout", detail="wall-clock budget")
        with pytest.raises(RuntimeError, match="already ended"):
            rec.note("too late")
    assert [e["type"] for e in rec.entries] == ["run_start", "tool_call", "note", "run_end"]
    assert rec.entries[-1]["diagnosis_submitted"] is False


def test_load_transcript_reports_bad_lines(tmp_path):
    path = tmp_path / "bad.jsonl"
    path.write_text('{"type": "note", "seq": 1}\nnot json\n')
    with pytest.raises(ValueError, match=r"bad.jsonl:2: not JSON"):
        load_transcript(path)
    path.write_text('{"seq": 1}\n')
    with pytest.raises(ValueError, match="needs 'type' and 'seq'"):
        load_transcript(path)


def test_no_truth_in_transcript(tmp_path):
    truth = load_truth(EXAMPLE)
    text = json.dumps(_run(tmp_path)).lower()
    for rc in truth.root_causes:
        assert rc.failure_mode.lower() not in text

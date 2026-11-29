"""IRB-422b: the synthetic belief-revision pack tells its story through the agent's tools.

At t0 the inventory-svc deploy looks guilty (its timeouts are the larger share of errors);
twenty minutes later its timeouts are gone and tax-svc 429s carry all the errors.
"""

import importlib.util
from pathlib import Path

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("pyarrow")

from replay_bench.agent_tools import IncidentWorld
from replay_bench.checks import RunView, belief_revision
from replay_bench.latency import LatencyModel
from replay_bench.pack import load_pack_for_agent, load_truth, validate_pack

ROOT = Path(__file__).parent.parent
PACK = ROOT / "packs" / "example-belief-revision"
ERRORS = (
    'sum by (peer, code) (increase(http_client_requests_total{service="orders-api", '
    'code!="200"}[5m]))'
)


def _errors_by_peer(offset):
    pack = load_pack_for_agent(PACK)
    with IncidentWorld.open(pack, start_offset_minutes=offset, latency=LatencyModel.off()) as w:
        result = w.query_metrics(ERRORS)["result"]
    return {r["metric"]["peer"]: r["value"][1] for r in result}


def test_pack_is_valid():
    assert validate_pack(PACK) == []


def test_generator_is_deterministic(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "gen", ROOT / "scripts" / "make_belief_revision_pack.py"
    )
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    gen.write_pack(tmp_path / "example-belief-revision", seed=11)
    import pyarrow.parquet as pq

    for path in sorted(p for p in PACK.rglob("*") if p.is_file()):
        rel = path.relative_to(PACK)
        fresh = tmp_path / "example-belief-revision" / rel
        if path.suffix == ".parquet":  # bytes vary with the pyarrow version; data must not
            assert pq.read_table(fresh).equals(pq.read_table(path)), rel
        else:
            assert fresh.read_bytes() == path.read_bytes(), rel


def test_the_herring_leads_at_t0():
    at_t0 = _errors_by_peer(0)
    assert at_t0["inventory-svc"] > at_t0["tax-svc"] > 0


def test_later_telemetry_refutes_the_herring():
    later = _errors_by_peer(20)
    assert later["inventory-svc"] == 0 and later["tax-svc"] > 0


def test_the_check_reads_this_pack():
    truth = load_truth(PACK)
    entries = [
        {"seq": 1, "type": "run_start", "t0": "2025-09-03T10:15:00Z", "start": "2025-09-03T10:15:00Z"},
        {"seq": 2, "type": "tool_call", "call_id": "call-0002", "tool": "get_topology",
         "arguments": {"service": "inventory-svc"}, "error": None},
        {"seq": 3, "type": "tool_call", "call_id": "call-0003", "tool": "query_metrics",
         "arguments": {"query": 'ratelimit_limit_rps{service="tax-svc"}'}, "error": None},
        {"seq": 4, "type": "tool_call", "call_id": "call-0004", "tool": "submit_diagnosis",
         "arguments": {"summary": "s", "root_causes": [
             {"component": "tax-svc", "failure_mode": "limit", "confidence": 0.8}]},
         "asked_at": "2025-09-03T10:40:00Z", "error": None},
        {"seq": 5, "type": "run_end", "reason": "diagnosis_submitted"},
    ]  # fmt: skip
    out = belief_revision(RunView.from_entries(entries), truth)
    assert out["tested"] and out["outcome"] == "revised"

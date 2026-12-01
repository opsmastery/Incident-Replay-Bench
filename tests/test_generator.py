"""Scenario-to-telemetry generator (IRB-109): `bench pack generate`."""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

pytest.importorskip("pyarrow")
pytest.importorskip("duckdb")

from replay_bench.cli import main
from replay_bench.clock import SimulatedClock
from replay_bench.generator import (
    Effect,
    GeneratorError,
    duration,
    generate,
    make_telemetry,
    parse_scenario,
    resolve_time,
)
from replay_bench.pack import load_pack_for_agent, validate_pack
from replay_bench.store import TelemetryStore

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_SCENARIO = ROOT / "examples" / "scenarios" / "checkout-pool-exhaustion.yaml"
EXAMPLE_PACK = ROOT / "packs" / "example-checkout-latency"
T0 = datetime(2025, 7, 14, 15, 42, tzinfo=timezone.utc)


def at(hh: int, mm: int) -> datetime:
    return datetime(2025, 7, 14, hh, mm, tzinfo=timezone.utc)


def small() -> dict:
    """A two-service scenario: api calls db; db slows down for 10 minutes."""
    return {
        "spec_version": "0",
        "seed": 3,
        "t0": "2025-07-14T15:42:00Z",
        "window": {"before_minutes": 30, "after_minutes": 10},
        "services": [
            {
                "name": "api",
                "rps": 10,
                "latency_ms": 20,
                "calls": ["db"],
                "traces_per_step": 2,
                "gauges": [{"metric": "queue_depth", "baseline": 1, "integer": True}],
            },
            {"name": "db", "latency_ms": 5, "span_kind": "client", "cpu": None},
        ],
        "effects": [
            {
                "service": "db",
                "at": "-10m",
                "until": "+5m",
                "latency_x": 40,
                "error_ratio": 0.5,
                "span_error": "lock wait timeout",
                "logs": [{"body": "lock wait timeout exceeded", "every": "30s"}],
            },
            {"service": "api", "at": "-10m", "until": "+5m", "set": {"queue_depth": 9}},
        ],
        "background_logs": [{"service": "*", "body": "health check ok", "every": "5m"}],
        "logs": [{"at": "-12m", "service": "db", "body": "vacuum started"}],
        "events": [{"at": "-10m", "source": "kubernetes", "message": "Pod rescheduled"}],
        "alerts": [{"at": "0m", "name": "ApiLatencyHigh", "service": "api", "resolved": "+8m"}],
    }


def test_durations_and_times():
    assert duration("90s") == timedelta(seconds=90)
    assert duration("1.5h") == timedelta(minutes=90)
    with pytest.raises(GeneratorError):
        duration("5 minutes")
    assert resolve_time("-22m", T0) == at(15, 20)
    assert resolve_time("+28m", T0) == at(16, 10)
    assert resolve_time("0m", T0) == T0
    assert resolve_time("2025-07-14T14:05:00Z", T0) == at(14, 5)
    with pytest.raises(GeneratorError, match="bad time"):
        resolve_time("2025-07-14T14:05:00", T0)  # no zone


def test_effect_strength_ramps_holds_and_recovers():
    e = Effect("api", at(15, 0), at(15, 30), timedelta(minutes=10), timedelta(minutes=4), {})
    assert e.strength(at(14, 59)) == 0
    assert e.strength(at(15, 5)) == pytest.approx(0.5)
    assert e.strength(at(15, 20)) == 1
    assert e.strength(at(15, 32)) == pytest.approx(0.5)
    assert e.strength(at(15, 34)) == 0
    assert e.active(at(15, 0)) and e.active(at(15, 29)) and not e.active(at(15, 30))


@pytest.mark.parametrize(
    "change, message",
    [
        (lambda d: d["services"][0].update(calls=["nope"]), "calls unknown service 'nope'"),
        (lambda d: d["services"][1].update(calls=["api"]), "cycle: api -> db -> api"),
        (lambda d: d["effects"][1].update(set={"missing": 1}), "has no gauge 'missing'"),
        (lambda d: d["effects"][0].update(at="+9m"), "until must be after at"),
        (lambda d: d["effects"][0].update(service="ghost"), "unknown service 'ghost'"),
        (lambda d: d["logs"][0].update(at="yesterday"), "bad time"),
        (lambda d: d.update(t0="-5m"), "t0 must be an absolute"),
        (lambda d: d["services"].append({"name": "api"}), "listed twice"),
        (lambda d: d.update(colour="red"), "colour"),
    ],
)
def test_invalid_scenarios_are_refused(change, message):
    data = small()
    change(data)
    with pytest.raises(GeneratorError, match=message):
        parse_scenario(data)


def test_generated_rows_follow_the_scenario():
    rows = make_telemetry(parse_scenario(small()))
    m = rows["metrics"]
    names = {r["metric"] for r in m}
    assert "http_server_request_duration_seconds_bucket" in names
    assert not any(r["service"] == "db" and r["metric"].startswith("http_") for r in m)  # rps 0
    assert not any(r["service"] == "db" and r["metric"] == "process_cpu_utilization" for r in m)
    depth = {r["timestamp"]: r["value"] for r in m if r["metric"] == "queue_depth"}
    assert depth[at(15, 31)] == 1 and depth[at(15, 32)] == 9 and depth[at(15, 47)] == 1

    spans = rows["traces"]
    before = [s for s in spans if s["service"] == "api" and s["start_time"] < at(15, 30)]
    during = [s for s in spans if s["service"] == "api" and at(15, 35) <= s["start_time"]]
    during = [s for s in during if s["start_time"] < at(15, 47)]
    avg = lambda xs: sum(s["duration_ms"] for s in xs) / len(xs)
    assert avg(during) > 5 * avg(before)  # the db slowdown shows up in the caller
    db_errors = {
        s["status_message"] for s in spans if s["service"] == "db" and s["status_code"] == "error"
    }
    assert db_errors == {"lock wait timeout"}
    api_errors = {
        s["status_message"] for s in spans if s["service"] == "api" and s["status_code"] == "error"
    }
    assert "db: upstream error" in api_errors
    assert all(s["end_time"] <= at(15, 52) for s in spans)

    logs = rows["logs"]
    assert [r["timestamp"] for r in logs] == sorted(r["timestamp"] for r in logs)
    timeouts = [r for r in logs if r["body"] == "lock wait timeout exceeded"]
    assert timeouts and all(at(15, 32) <= r["timestamp"] <= at(15, 48) for r in timeouts)
    assert {r["service"] for r in logs if r["body"] == "health check ok"} == {"api", "db"}

    events = rows["events"]
    assert [e["message"] for e in events] == [
        "Pod rescheduled",
        "ApiLatencyHigh firing",
        "ApiLatencyHigh resolved",
    ]
    assert events[1] == {
        "timestamp": "2025-07-14T15:42:00Z",
        "message": "ApiLatencyHigh firing",
        "source": "alarm",
        "type": "Alert",
        "service": "api",
        "severity": "page",
    }


def _scenario_file(tmp_path: Path, data: dict) -> Path:
    path = tmp_path / "scenario.yaml"
    path.write_text(yaml.safe_dump(data))
    return path


def test_same_seed_gives_identical_files(tmp_path):
    scenario = _scenario_file(tmp_path, small())
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    generate(scenario, a)
    generate(scenario, b)
    generate(scenario, c, seed=99)
    for name in ("metrics.parquet", "logs.parquet", "traces.parquet", "events.json"):
        assert (a / "telemetry" / name).read_bytes() == (b / "telemetry" / name).read_bytes()
    assert (a / "telemetry" / "metrics.parquet").read_bytes() != (
        c / "telemetry" / "metrics.parquet"
    ).read_bytes()


def test_writes_only_telemetry_and_refuses_unsafe_locations(tmp_path):
    out = tmp_path / "pack"
    inside = out / "scenario.yaml"
    out.mkdir()
    inside.write_text(yaml.safe_dump(small()))
    with pytest.raises(GeneratorError, match="agent-visible"):
        generate(inside, out)
    inside.unlink()

    scenario = _scenario_file(tmp_path, small())
    generate(scenario, out)
    assert sorted(p.name for p in out.iterdir()) == ["telemetry"]  # no truth, no manifest
    with pytest.raises(GeneratorError, match="--force"):
        generate(scenario, out)
    generate(scenario, out, force=True)


def _example_copy(tmp_path: Path) -> Path:
    pack = tmp_path / "example-checkout-latency"
    shutil.copytree(EXAMPLE_PACK, pack)
    for name in ("metrics.parquet", "logs.parquet", "traces.parquet", "events.json"):
        (pack / "telemetry" / name).unlink()
    return pack


def test_example_scenario_builds_a_valid_example_pack(tmp_path):
    pack = _example_copy(tmp_path)
    report = generate(EXAMPLE_SCENARIO, pack)
    assert report.t0 == T0 and report.start == at(9, 42) and report.end == at(17, 42)
    assert validate_pack(pack) == []

    rows = make_telemetry(parse_scenario(yaml.safe_load(EXAMPLE_SCENARIO.read_text())))
    m = rows["metrics"]
    pool_max = {r["timestamp"]: r["value"] for r in m if r["metric"] == "db_pool_max_connections"}
    small_pool = sorted(t for t, v in pool_max.items() if v == 10)
    assert small_pool[0] == at(15, 20) and small_pool[-1] == at(16, 9)
    wait = {r["timestamp"]: r["value"] for r in m if r["metric"] == "db_pool_wait_seconds"}
    assert wait[at(15, 55)] > 100 * wait[at(15, 0)]
    assert wait[at(16, 20)] < 0.01  # recovered
    query = [r["value"] for r in m if r["metric"] == "db_query_duration_seconds"]
    assert max(query) < 0.01  # the database stays healthy: it is not the cause


def test_generated_pack_is_gated_by_the_clock(tmp_path):
    pack = _example_copy(tmp_path)
    generate(EXAMPLE_SCENARIO, pack)
    agent_pack = load_pack_for_agent(pack)
    store = TelemetryStore(agent_pack, SimulatedClock.starting_at(agent_pack.t0, 0))
    try:
        assert all(r["timestamp"] <= T0 for r in store.metrics(limit=100000))
        assert all(r["end_time"] <= T0 for r in store.spans(limit=100000))
        assert all(e["timestamp"] <= "2025-07-14T15:42:00Z" for e in store.events())
        assert not any("resolved" in e["message"] for e in store.events())
    finally:
        store.close()


def test_cli_generate(tmp_path, capsys):
    pack = _example_copy(tmp_path)
    assert main(["pack", "generate", str(EXAMPLE_SCENARIO), "--out", str(pack)]) == 0
    out = capsys.readouterr().out
    assert "OK    metrics:" in out and "window 2025-07-14T09:42:00Z..2025-07-14T17:42:00Z" in out

    assert main(["pack", "generate", str(EXAMPLE_SCENARIO), "--out", str(pack)]) == 1
    assert "--force" in capsys.readouterr().out

    data = yaml.safe_load(EXAMPLE_SCENARIO.read_text())
    data["window"]["after_minutes"] = 60
    other = _scenario_file(tmp_path, data)
    before = (pack / "telemetry" / "metrics.parquet").read_bytes()
    assert main(["pack", "generate", str(other), "--out", str(pack), "--force"]) == 1
    assert "differs from the scenario" in capsys.readouterr().out
    assert (pack / "telemetry" / "metrics.parquet").read_bytes() == before  # nothing written

    bare = tmp_path / "bare"
    assert main(["pack", "generate", str(EXAMPLE_SCENARIO), "--out", str(bare)]) == 0
    assert "no manifest.yaml yet" in capsys.readouterr().out
    events = json.loads((bare / "telemetry" / "events.json").read_text())
    assert [e["message"] for e in events if e["source"] == "alarm"] == [
        "CheckoutLatencyP99High firing",
        "CheckoutLatencyP99High resolved",
    ]

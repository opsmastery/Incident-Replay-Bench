"""IRB-605: bench lab seed runs reset check, baseline, inject, manifestation check, capture,
validate and undo, recording every step.

No lab: a fake clock that only moves when the seeder sleeps, a fake Prometheus for the
symptom check and for capture, the flagd file in a temp folder and a fake Grafana.
"""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("pyarrow")

from replay_bench.cli import main
from replay_bench.lab.capture import CaptureConfig, CaptureError, Capturer
from replay_bench.lab.config import LabConfig
from replay_bench.lab.injector import FaultInjector, LabError
from replay_bench.lab.seed import Seeder, check_holds, plan, prometheus_query
from replay_bench.pack import load_truth
from replay_bench.scenario import load_scenario

ROOT = Path(__file__).parent.parent
SCENARIO_PATH = ROOT / "lab" / "scenarios" / "example-payment-flag.yaml"
SCENARIO = load_scenario(SCENARIO_PATH)
START = datetime(2026, 1, 10, 13, 30, tzinfo=timezone.utc)
FAULT = START + timedelta(minutes=30)  # baseline_minutes
FLAGD = {
    "flags": {
        "paymentFailure": {
            "state": "ENABLED",
            "variants": {"50%": 0.5, "off": 0},
            "defaultVariant": "off",
        }
    }
}


class Clock:
    def __init__(self):
        self.t = START
        self.sleeps = []

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        assert seconds > 0
        self.sleeps.append(seconds)
        self.t += timedelta(seconds=seconds)


class Http:
    def __init__(self):
        self.calls = []

    def __call__(self, method, url, body, headers):
        self.calls.append(body)
        return {"id": len(self.calls)}


def symptom_after(minutes, until=None):
    """A symptom check whose ratio is 0.09 from ``minutes`` after the fault (until
    ``until``), and has no value before (an empty vector, as with zero errors)."""
    seen = []

    def query(promql, at):
        assert "checkout" in promql
        seen.append(at)
        on = FAULT + timedelta(minutes=minutes)
        off = FAULT + timedelta(minutes=until) if until is not None else None
        return 0.09 if at >= on and (off is None or at < off) else None

    query.seen = seen
    return query


class FakeProm:
    """Prometheus for capture: one checkout error-rate series over the window."""

    def __call__(self, url, params, headers):
        if url.endswith("/api/v1/query_range"):
            start, end, step = float(params["start"]), float(params["end"]), int(params["step"])
            times = [start + i * step for i in range(int((end - start) // step) + 1)]
            series = {"__name__": "http_requests_total", "service_name": "checkout"}
            return {
                "status": "success",
                "data": {
                    "resultType": "matrix",
                    "result": [{"metric": series, "values": [[t, "1"] for t in times]}],
                },
            }
        if url.endswith("/api/v1/query"):
            return {
                "status": "success",
                "data": {"resultType": "vector", "result": [{"metric": {}, "value": [0, "0.5"]}]},
            }
        raise AssertionError(url)


def _setup(tmp_path, query, keep=False, validate=None, poll=30):
    flagd = tmp_path / "demo.flagd.json"
    flagd.write_text(json.dumps(FLAGD))
    lab = LabConfig.from_mapping(
        {"compose_project": "lab", "flagd_file": str(flagd), "grafana_url": "http://g.test"},
        env={},
    )
    clock, http = Clock(), Http()
    inj = FaultInjector(
        lab,
        runner=lambda args: "",
        http=http,
        clock=clock,
        record_path=tmp_path / "record.jsonl",
        runtime_dir=tmp_path / "runtime",
    )
    capturer = Capturer(
        CaptureConfig.from_mapping(
            {"prometheus_url": "http://prom.test", "metrics": [{"query": "up"}], "step_seconds": 60}
        ),
        get=FakeProm(),
        env={},
    )
    kwargs = {"validate": validate} if validate else {}
    seeder = Seeder(
        SCENARIO,
        inj,
        query,
        capturer,
        tmp_path / "packs" / "payment-seed-1",
        sleep=clock.sleep,
        poll_seconds=poll,
        keep=keep,
        **kwargs,
    )
    return seeder, clock, http, flagd


def _flag(flagd):
    return json.loads(flagd.read_text())["flags"]["paymentFailure"]["defaultVariant"]


def _record(tmp_path):
    return [json.loads(x) for x in (tmp_path / "record.jsonl").read_text().splitlines()]


def test_seeding_end_to_end(tmp_path):
    seeder, clock, http, flagd = _setup(tmp_path, symptom_after(2))
    result = seeder.run()
    assert result.ok, (result.stage, result.error, result.problems)
    assert result.stage == "done"
    assert result.fault_at == FAULT
    # the check first holds at +2 min and must hold 5 min: the alert is at +7
    assert result.alert_at == FAULT + timedelta(minutes=7)
    pack = result.pack
    assert (pack / "telemetry" / "metrics.parquet").is_file()
    truth = load_truth(pack)
    assert truth.root_causes[0].component == "payment"
    # undone afterwards: the flag is back off
    assert _flag(flagd) == "off" and result.undone
    # decoys went in at their times, before the fault, as annotations
    times = [b["time"] for b in http.calls]
    assert times[:2] == [
        int((FAULT - timedelta(minutes=14)).timestamp() * 1000),
        int((FAULT - timedelta(minutes=3)).timestamp() * 1000),
    ]
    # settled capture_after_minutes after the alert
    assert clock.t >= result.alert_at + timedelta(minutes=45)
    kinds = [e["kind"] for e in _record(tmp_path)]
    assert kinds.count("check") == len(result.checks) and "flag" in kinds


def test_symptom_already_present_stops_before_touching_the_lab(tmp_path):
    seeder, _, http, flagd = _setup(tmp_path, lambda q, at: 0.5)
    result = seeder.run()
    assert not result.ok and result.stage == "reset" and "already holds" in result.error
    assert http.calls == [] and _flag(flagd) == "off" and result.pack is None


def test_no_manifestation_discards_and_undoes(tmp_path):
    seeder, clock, _, flagd = _setup(tmp_path, symptom_after(8))  # needs +13 > +10
    result = seeder.run()
    assert not result.ok and result.stage == "manifest" and "discarded" in result.error
    assert result.pack is None and not (tmp_path / "packs").exists()
    assert _flag(flagd) == "off" and result.undone
    assert clock.t <= FAULT + timedelta(minutes=10, seconds=30)


def test_flapping_symptom_restarts_the_hold(tmp_path):
    def query(promql, at):
        m = (at - FAULT).total_seconds() / 60
        return 0.09 if (1 <= m < 3) or m >= 4 else None  # breaks at +3, back at +4

    seeder, *_ = _setup(tmp_path, query)
    result = seeder.run()
    assert result.ok and result.alert_at == FAULT + timedelta(minutes=9)


def test_keep_leaves_the_fault_in(tmp_path):
    seeder, _, _, flagd = _setup(tmp_path, symptom_after(1), keep=True)
    result = seeder.run()
    assert result.ok and _flag(flagd) == "50%" and result.undone == []


def test_invalid_pack_is_reported_and_undone(tmp_path):
    seeder, _, _, flagd = _setup(tmp_path, symptom_after(1), validate=lambda p: ["bad"])
    result = seeder.run()
    assert not result.ok and result.stage == "validate" and result.problems == ["bad"]
    assert result.pack is not None and _flag(flagd) == "off"


def test_existing_output_folder_is_refused(tmp_path):
    seeder, _, http, _ = _setup(tmp_path, symptom_after(1))
    seeder.out.mkdir(parents=True)
    result = seeder.run()
    assert not result.ok and "already exists" in result.error and http.calls == []


def test_query_failure_is_reported_and_undone(tmp_path):
    def query(promql, at):
        if at > FAULT:
            raise CaptureError("prometheus down")

    seeder, _, _, flagd = _setup(tmp_path, query)
    result = seeder.run()
    assert not result.ok and result.stage == "manifest" and "prometheus down" in result.error
    assert _flag(flagd) == "off"


def test_seeder_refuses_dry_run_injector(tmp_path):
    seeder, *_ = _setup(tmp_path, symptom_after(1))
    seeder.inj.dry_run = True
    with pytest.raises(LabError, match="dry run"):
        Seeder(SCENARIO, seeder.inj, seeder.query, seeder.capturer, tmp_path / "x")


@pytest.mark.parametrize(
    "check, value, holds",
    [
        ({"above": 0.02}, 0.03, True),
        ({"above": 0.02}, 0.02, False),
        ({"above": 0.02}, None, False),
        ({"below": 5}, 1, True),
        ({"above": 1, "below": 5}, 6, False),
    ],
)
def test_check_holds(check, value, holds):
    assert check_holds(check, value) is holds


def test_prometheus_query_reads_vectors_and_scalars():
    def get(url, params, headers):
        assert url == "http://prom.test/api/v1/query" and params["query"] == "q"
        return responses.pop(0)

    responses = [
        {"status": "success", "data": {"resultType": "vector", "result": []}},
        {
            "status": "success",
            "data": {
                "resultType": "vector",
                "result": [{"value": [0, "0.1"]}, {"value": [0, "0.4"]}, {"value": [0, "NaN"]}],
            },
        },
        {"status": "success", "data": {"resultType": "scalar", "result": [0, "2"]}},
        {"status": "error", "error": "bad query"},
    ]
    query = prometheus_query(
        Capturer(CaptureConfig.from_mapping({"prometheus_url": "http://prom.test"}), get=get)
    )
    at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert query("q", at) is None
    assert query("q", at) == 0.4
    assert query("q", at) == 2.0
    with pytest.raises(CaptureError, match="failed"):
        query("q", at)


def test_plan_orders_the_timeline():
    steps = plan(SCENARIO)
    assert [s.minutes for s in steps] == sorted(s.minutes for s in steps)
    assert steps[0].what.startswith("reset check")
    assert any(s.minutes == 30 and s.what.startswith("inject fault") for s in steps)


def test_cli_plans_by_default(capsys):
    assert main(["lab", "seed", str(SCENARIO_PATH)]) == 0
    out = capsys.readouterr().out
    assert "inject fault" in out and "nothing changed" in out


def test_cli_execute_needs_configs(capsys):
    assert main(["lab", "seed", str(SCENARIO_PATH), "--execute"]) == 1
    assert "--config, --capture-config, --out" in capsys.readouterr().out

"""IRB-701: operator tools (`bench mcp`): packs and the incident lab.

No real Docker, Grafana or Prometheus: the fakes from the injector and capture tests stand in.
"""

import asyncio
import json
import shutil
import threading
from datetime import timedelta
from pathlib import Path

import pytest
import yaml
from test_lab_capture import ALERT_AT, CONFIG, FAULT_AT, FakeStack
from test_lab_injector import FLAGD, FakeDocker, FakeHttp, _clock

from replay_bench.cli import build_parser, main
from replay_bench.lab.capture import CaptureConfig, Capturer
from replay_bench.lab.config import LabConfig
from replay_bench.lab.injector import FaultInjector
from replay_bench.operator import HIDDEN, OperatorError, OperatorTools
from replay_bench.pack import load_truth

ROOT = Path(__file__).parent.parent
PACKS = ROOT / "packs"
SCENARIOS = ROOT / "lab" / "scenarios"
EXAMPLE = PACKS / "example-checkout-latency"
TRUTH = load_truth(EXAMPLE)
SECRETS = [rc.failure_mode for rc in TRUTH.root_causes]


class LabDocker(FakeDocker):
    """FakeDocker plus the project-wide `docker ps` that lab_status runs."""

    def __call__(self, args):
        args = list(args)
        if args[:3] == ["docker", "ps", "-a"] and not any("compose.service=" in a for a in args):
            self.calls.append(args)
            return "payment\trunning\tUp 5 minutes\ncart\texited\tExited (1)\n"
        return super().__call__(args)


def _lab(tmp_path):
    flagd = tmp_path / "demo.flagd.json"
    flagd.write_text(json.dumps(FLAGD))
    return LabConfig.from_mapping(
        {"compose_project": "lab", "flagd_file": str(flagd), "grafana_url": "http://grafana.test"},
        env={"GRAFANA_TOKEN": "tok"},
    )


def _tools(tmp_path, show_truth=False, packs=PACKS, lab=True, capture=False, clock=None):
    docker, http = LabDocker(), FakeHttp()
    clock = clock or _clock()

    def make_injector(config, dry_run, record_path):
        return FaultInjector(
            config,
            runner=docker,
            http=http,
            clock=clock,
            dry_run=dry_run,
            record_path=record_path,
            runtime_dir=tmp_path / "runtime",
        )

    stack = FakeStack()
    tools = OperatorTools(
        packs_dir=packs,
        scenarios_dir=SCENARIOS,
        lab_config=_lab(tmp_path) if lab else None,
        capture_config=CaptureConfig.from_mapping(CONFIG) if capture else None,
        runs_dir=tmp_path / "runs",
        show_truth=show_truth,
        make_injector=make_injector,
        make_capturer=lambda cfg: Capturer(cfg, get=stack, env={}),
        clock=clock,
        sleep=getattr(clock, "sleep", None) or (lambda s: None),
    )
    return tools, docker, http


def _no_truth(obj):
    text = json.dumps(obj, default=str)
    for secret in SECRETS:
        assert secret not in text


# -- packs -------------------------------------------------------------------------------


def test_list_packs(tmp_path):
    tools, *_ = _tools(tmp_path)
    out = tools.list_packs()
    ids = [p["id"] for p in out["packs"]]
    assert "example-checkout-latency" in ids and out["count"] == len(ids)
    _no_truth(out)


def test_validate_pack_hides_truth_details_by_default(tmp_path):
    tools, *_ = _tools(tmp_path)
    out = tools.validate_pack("example-checkout-latency")
    assert out["valid"] and out["problems"] == []
    assert out["allowlisted"] == 4 and out["unused_allowlist"] == []
    assert all(w["detail"] == HIDDEN for w in out["leak_warnings"])
    _no_truth(out)


def test_invalid_truth_is_redacted_unless_show_truth(tmp_path):
    packs = tmp_path / "packs"
    shutil.copytree(EXAMPLE, packs / "broken")
    truth = yaml.safe_load((packs / "broken" / "truth.yaml").read_text())
    truth["root_causes"][0]["confidence_note"] = SECRETS[0]
    truth["root_causes"][0]["failure_mode"] = 7
    (packs / "broken" / "truth.yaml").write_text(yaml.safe_dump(truth))

    tools, *_ = _tools(tmp_path, packs=packs)
    out = tools.validate_pack("broken")
    assert not out["valid"]
    truth_problems = [p for p in out["problems"] if p.startswith("truth.yaml")]
    assert truth_problems and all(HIDDEN in p for p in truth_problems)
    _no_truth(out)

    shown, *_ = _tools(tmp_path, packs=packs, show_truth=True)
    assert not any(HIDDEN in p for p in shown.validate_pack("broken")["problems"])


def test_pack_info_never_shows_truth(tmp_path):
    tools, *_ = _tools(tmp_path)
    info = tools.pack_info("example-checkout-latency")
    assert info["has_truth"] and "truth_summary" not in info
    assert "checkout-api" in info["services"] and info["past_incidents"] == 2
    assert info["k8s"] == {"versions": 0, "objects": 0, "kinds": []}  # no k8s/ in the example
    assert "canary" not in info["manifest"] and "leak_allowlist" not in info["manifest"]
    _no_truth(info)

    shown, *_ = _tools(tmp_path, show_truth=True)
    summary = shown.pack_info("example-checkout-latency")["truth_summary"]
    assert [rc["failure_mode"] for rc in summary["root_causes"]] == SECRETS


@pytest.mark.parametrize(
    "bad", ["../packs/example-checkout-latency", "/etc", "example/../x", "Example", "", None]
)
def test_pack_ids_cannot_escape_the_packs_dir(tmp_path, bad):
    tools, *_ = _tools(tmp_path)
    for fn in (tools.validate_pack, tools.pack_info):
        with pytest.raises(OperatorError):
            fn(bad)


def test_unknown_pack(tmp_path):
    tools, *_ = _tools(tmp_path)
    with pytest.raises(OperatorError, match="no pack"):
        tools.pack_info("no-such-pack")


# -- lab ---------------------------------------------------------------------------------


def test_list_scenarios_hides_the_fault(tmp_path):
    tools, *_ = _tools(tmp_path)
    out = tools.list_scenarios()
    ex = next(s for s in out["scenarios"] if s["id"] == "example-payment-flag")
    assert ex["valid"] and ex["fault"] == HIDDEN and ex["decoys"] == 2
    assert "paymentFailure" not in json.dumps(out)

    shown, *_ = _tools(tmp_path, show_truth=True)
    ex = next(s for s in shown.list_scenarios()["scenarios"] if s["id"] == "example-payment-flag")
    assert ex["fault"]["flag"] == "paymentFailure"


def test_seed_dry_run_changes_nothing(tmp_path):
    tools, docker, http = _tools(tmp_path)
    out = tools.seed_incident("example-payment-flag")
    assert out["ok"] and out["dry_run"] and out["record"] is None
    assert out["timeline"][0]["what"].startswith("reset check")
    assert any(st["what"].startswith("inject fault") for st in out["timeline"])
    assert all(a["outcome"] == "planned" for a in out["actions"])
    kinds = [(a["kind"], a["description"]) for a in out["actions"]]
    # decoys before the fault in time order, then the fault and its cover-story annotation
    assert "ad" in kinds[0][1] and "recommendation" in kinds[1][1]
    assert kinds[2][0] == "flag" and "paymentFailure" in kinds[2][1]
    assert docker.mutating() == [] and http.calls == []
    assert json.loads((tmp_path / "demo.flagd.json").read_text()) == FLAGD
    assert not (tmp_path / "runs").exists()


class SleepClock:
    """Moves only when the seeding sleeps."""

    def __init__(self):
        self.t = FAULT_AT - timedelta(minutes=30)  # the scenario's baseline

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.t += timedelta(seconds=seconds)


def _seeding(tmp_path, holds_from_minute=2):
    packs = tmp_path / "packs"
    packs.mkdir()
    tools, docker, http = _tools(tmp_path, packs=packs, capture=True, clock=SleepClock())
    on = FAULT_AT + timedelta(minutes=holds_from_minute)
    tools.symptom_query = lambda promql, at: 0.09 if at >= on else None
    return tools, docker, http


def _wait(tools, job):
    tools._jobs[job].thread.join(timeout=60)
    return tools.run_status(job)


def test_seed_runs_in_the_background_and_cleans_up(tmp_path):
    tools, _, http = _seeding(tmp_path)
    started = tools.seed_incident("example-payment-flag", dry_run=False, pack_id="lab-seed-1")
    assert started["ok"] and started["kind"] == "seed" and started["job"] == "seed-1"
    status = _wait(tools, started["job"])
    assert status["state"] == "done", status
    assert status["valid"] and status["problems"] == []
    assert status["fault_at"] == FAULT_AT.isoformat()
    assert status["alert_at"] == (FAULT_AT + timedelta(minutes=7)).isoformat()
    assert status["undone"] >= 1 and status["capture"]["counts"]["metrics"] > 0
    flags = json.loads((tmp_path / "demo.flagd.json").read_text())["flags"]
    assert flags["paymentFailure"]["defaultVariant"] == "off"  # undone
    assert len(http.calls) == 3  # two decoy annotations and the cover story
    assert tools.validate_pack("lab-seed-1")["valid"]
    assert status["record"] in tools.lab_status()["records"]
    assert tools.reset_lab(status["record"], dry_run=False)["next"] == "nothing to undo"
    assert [j["job"] for j in tools.run_status()["jobs"]] == ["seed-1"]


def test_seed_without_a_symptom_is_discarded(tmp_path):
    tools, *_ = _seeding(tmp_path, holds_from_minute=20)
    started = tools.seed_incident("example-payment-flag", dry_run=False, pack_id="lab-seed-2")
    status = _wait(tools, started["job"])
    assert status["state"] == "discarded" and "no alert" in status["error"]
    assert not status["valid"] and not (tmp_path / "packs" / "lab-seed-2").exists()
    flags = json.loads((tmp_path / "demo.flagd.json").read_text())["flags"]
    assert flags["paymentFailure"]["defaultVariant"] == "off"


def test_seed_failure_reports_the_stage(tmp_path):
    tools, *_ = _seeding(tmp_path)
    (tmp_path / "demo.flagd.json").write_text(json.dumps({"flags": {}}))
    started = tools.seed_incident("example-payment-flag", dry_run=False, pack_id="lab-seed-3")
    status = _wait(tools, started["job"])
    assert status["state"] == "failed" and status["stage"] == "inject"
    assert "paymentFailure" in status["error"]


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({}, "pack_id"),
        ({"pack_id": "../x"}, "pack_id"),
        ({"pack_id": "ok-id", "poll_seconds": 0}, "poll_seconds"),
    ],
)
def test_seed_rejects_bad_requests(tmp_path, kwargs, message):
    tools, *_ = _seeding(tmp_path)
    with pytest.raises(OperatorError, match=message):
        tools.seed_incident("example-payment-flag", dry_run=False, **kwargs)


def test_seed_needs_capture_config_and_a_new_pack(tmp_path):
    tools, *_ = _tools(tmp_path)
    with pytest.raises(OperatorError, match="capture-config"):
        tools.seed_incident("example-payment-flag", dry_run=False, pack_id="p")
    (tmp_path / "b").mkdir()
    tools, *_ = _seeding(tmp_path / "b")
    (tools.packs_dir / "taken").mkdir()
    with pytest.raises(OperatorError, match="already exists"):
        tools.seed_incident("example-payment-flag", dry_run=False, pack_id="taken")


def test_one_seeding_at_a_time(tmp_path):
    tools, *_ = _seeding(tmp_path)
    gate = threading.Event()
    advance = tools.sleep

    def gated(seconds):  # hold the seeding until the second request was refused
        gate.wait(5)
        advance(seconds)

    tools.sleep = gated
    started = tools.seed_incident("example-payment-flag", dry_run=False, pack_id="lab-a")
    try:
        with pytest.raises(OperatorError, match="one seeding at a time"):
            tools.seed_incident("example-payment-flag", dry_run=False, pack_id="lab-b")
        assert tools.run_status(started["job"])["state"] == "running"
    finally:
        gate.set()
        tools._jobs[started["job"]].thread.join(timeout=60)


@pytest.mark.parametrize("bad", ["../x.jsonl", "/tmp/r.jsonl", "r.txt", "sub/r.jsonl"])
def test_reset_record_names_cannot_escape(tmp_path, bad):
    tools, *_ = _tools(tmp_path)
    with pytest.raises(OperatorError):
        tools.reset_lab(bad)


def test_lab_status(tmp_path):
    tools, docker, _ = _tools(tmp_path)
    out = tools.lab_status()
    assert out["project"] == "lab" and out["docker_error"] is None
    assert out["containers"][0] == {"service": "cart", "state": "exited", "status": "Exited (1)"}
    assert out["flags"] == {"adHighCpu": "off", "paymentFailure": "off"}
    assert "label=com.docker.compose.project=lab" in docker.calls[-1]


def test_lab_tools_need_a_lab_config(tmp_path):
    tools, *_ = _tools(tmp_path, lab=False)
    for fn, kw in (
        (tools.seed_incident, {"scenario_id": "example-payment-flag"}),
        (tools.lab_status, {}),
        (tools.reset_lab, {"record": "r.jsonl"}),
    ):
        with pytest.raises(OperatorError):
            fn(**kw)


def test_capture_pack(tmp_path):
    packs = tmp_path / "packs"
    packs.mkdir()
    tools, *_ = _tools(tmp_path, packs=packs, capture=True)
    out = tools.capture_pack(
        "example-payment-flag", FAULT_AT.isoformat(), ALERT_AT.isoformat(), "lab-seeded-1"
    )
    assert out["valid"], out["problems"]
    assert out["counts"]["spans"] == 4
    assert "truth.yaml" in out["written"] and "telemetry/metrics.parquet" in out["written"]
    with pytest.raises(OperatorError, match="already exists"):
        tools.capture_pack(
            "example-payment-flag", FAULT_AT.isoformat(), ALERT_AT.isoformat(), "lab-seeded-1"
        )


def test_capture_needs_config(tmp_path):
    tools, *_ = _tools(tmp_path)
    with pytest.raises(OperatorError, match="capture-config"):
        tools.capture_pack("example-payment-flag", "x", "y", "p")


# -- MCP layer ---------------------------------------------------------------------------


def _session(tools, fn):
    mcp = pytest.importorskip("mcp")
    from replay_bench.operator_mcp import build_operator_server

    async def run():
        async with mcp.Client(build_operator_server(tools)) as client:
            return await fn(client)

    return asyncio.run(run())


def test_mcp_lists_the_operator_tools_and_warns(tmp_path):
    from replay_bench.operator_mcp import TOOL_NAMES

    tools, *_ = _tools(tmp_path)

    async def fn(client):
        return await client.list_tools(), client.instructions

    listed, instructions = _session(tools, fn)
    assert sorted(t.name for t in listed.tools) == sorted(TOOL_NAMES)
    assert "OPERATOR SERVER" in instructions and "Never connect an AI agent" in instructions
    seed = next(t for t in listed.tools if t.name == "seed_incident")
    assert seed.input_schema["properties"]["dry_run"]["default"] is True


def test_mcp_calls_and_errors(tmp_path):
    tools, docker, _ = _tools(tmp_path)

    async def fn(client):
        ok = await client.call_tool("validate_pack", {"pack_id": "example-checkout-latency"})
        bad = await client.call_tool("pack_info", {"pack_id": "../secrets"})
        seed = await client.call_tool("seed_incident", {"scenario_id": "example-payment-flag"})
        return ok, bad, seed

    ok, bad, seed = _session(tools, fn)
    assert not ok.is_error and ok.structured_content["valid"]
    assert bad.is_error and "kebab-case" in bad.content[0].text
    assert seed.structured_content["dry_run"] is True and docker.mutating() == []
    raw = (EXAMPLE / "truth.yaml").read_text()
    for result in (ok, seed):
        assert raw not in json.dumps(result.structured_content)
        _no_truth(result.structured_content)


# -- CLI ---------------------------------------------------------------------------------


def test_cli_parses_mcp():
    args = build_parser().parse_args(["mcp", "--show-truth", "--lab-config", "lab.yaml"])
    assert args.show_truth and args.lab_config == "lab.yaml" and args.packs_dir == "packs"


def test_cli_mcp_rejects_missing_dirs(tmp_path, capsys):
    assert main(["mcp", "--packs-dir", str(tmp_path / "nope")]) == 1
    assert "is not a directory" in capsys.readouterr().err

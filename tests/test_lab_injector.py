"""IRB-603: the fault injector acts only on the lab's Compose project and records everything.

No real Docker or Grafana: a fake runner and a fake HTTP client stand in for both.
"""

import copy
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml

from replay_bench.cli import main
from replay_bench.lab.config import LabConfig, LabConfigError
from replay_bench.lab.injector import ANNOTATION_TAG, FaultInjector, LabError
from replay_bench.scenario import Scenario, load_scenario

ROOT = Path(__file__).parent.parent
EXAMPLE = load_scenario(ROOT / "lab" / "scenarios" / "example-payment-flag.yaml")
T = datetime(2026, 1, 10, 14, 0, tzinfo=timezone.utc)
FLAGD = {
    "flags": {
        "paymentFailure": {
            "state": "ENABLED",
            "variants": {"100%": 1, "50%": 0.5, "off": 0},
            "defaultVariant": "off",
        },
        "adHighCpu": {
            "state": "ENABLED",
            "variants": {"on": True, "off": False},
            "defaultVariant": "off",
        },
    }
}


class FakeDocker:
    """Answers `docker ps` lookups from a table of (id, project, service) and records the
    rest. Containers of other projects exist, so a missing project filter would show."""

    def __init__(self, containers=None, inspect=None):
        self.containers = containers or [
            ("c-pay", "lab", "payment"),
            ("c-other", "prod", "payment"),
        ]
        self.inspect = inspect or {"NanoCpus": 2_000_000_000, "Memory": 0}
        self.calls: list[list[str]] = []

    def __call__(self, args):
        args = list(args)
        self.calls.append(args)
        if args[:3] == ["docker", "ps", "-a"]:
            filters = [args[i + 1] for i, a in enumerate(args) if a == "--filter"]
            project = next(f.rsplit("=", 1)[1] for f in filters if "compose.project" in f)
            service = next(f.rsplit("=", 1)[1] for f in filters if "compose.service" in f)
            rows = [f"{c} {p}" for c, p, s in self.containers if p == project and s == service]
            return "\n".join(rows) + "\n"
        if args[:2] == ["docker", "inspect"]:
            return json.dumps(self.inspect)
        return ""

    def mutating(self):
        return [c for c in self.calls if c[1] not in ("ps", "inspect")]


class FakeHttp:
    def __init__(self):
        self.calls = []

    def __call__(self, method, url, body, headers):
        self.calls.append((method, url, body, headers))
        return {"id": len(self.calls)}


def _clock():
    state = {"t": T}

    def tick():
        state["t"] += timedelta(seconds=1)
        return state["t"]

    return tick


def _config(tmp_path, **over):
    flagd = tmp_path / "demo.flagd.json"
    if not flagd.exists():
        flagd.write_text(json.dumps(FLAGD))
    data = {
        "compose_project": "lab",
        "compose_files": ["/demo/docker-compose.yml"],
        "flagd_file": str(flagd),
        "grafana_url": "http://grafana.test:3000/",
        **over,
    }
    return LabConfig.from_mapping(data, env={"GRAFANA_TOKEN": "s3cret-token"})


def _injector(tmp_path, dry_run=False, docker=None, http=None, **over):
    return FaultInjector(
        _config(tmp_path, **over),
        runner=docker or FakeDocker(),
        http=http or FakeHttp(),
        clock=_clock(),
        dry_run=dry_run,
        record_path=tmp_path / "record.jsonl",
        runtime_dir=tmp_path / "runtime",
    )


def _scenario(**fault):
    data = copy.deepcopy(EXAMPLE.data)
    data["fault"] = {"target": "payment", **fault}
    return Scenario(data)


def _flag(tmp_path, name="paymentFailure"):
    return json.loads((tmp_path / "demo.flagd.json").read_text())["flags"][name]["defaultVariant"]


# -- config ------------------------------------------------------------------------------


def test_config_needs_a_project_and_keeps_secrets_out(tmp_path):
    cfg = _config(tmp_path)
    assert cfg.grafana_url == "http://grafana.test:3000"
    assert cfg.grafana_token == "s3cret-token"
    assert "s3cret" not in repr(cfg)
    for bad, msg in [
        ({}, "compose_project is required"),
        ({"compose_project": " "}, "compose_project is required"),
        ({"compose_project": "lab", "grafana_token": "x"}, "GRAFANA_TOKEN"),
        ({"compose_project": "lab", "api_key": "x"}, "GRAFANA_TOKEN"),
        ({"compose_project": "lab", "colour": 1}, "unknown lab config keys"),
        ({"compose_project": "lab", "grafana_url": "grafana:3000"}, "http"),
        ({"compose_project": "lab", "compose_files": "x.yml"}, "list of paths"),
    ]:
        with pytest.raises(LabConfigError, match=msg):
            LabConfig.from_mapping(bad, env={})


# -- safety: the lab's Compose project only ----------------------------------------------


def test_container_lookup_filters_by_project(tmp_path):
    docker = FakeDocker()
    inj = _injector(tmp_path, docker=docker)
    assert inj.container_for("payment") == "c-pay"
    assert "label=com.docker.compose.project=lab" in docker.calls[0]


def test_refuses_services_outside_the_project(tmp_path):
    docker = FakeDocker(containers=[("c-other", "prod", "checkout")])
    inj = _injector(tmp_path, docker=docker)
    with pytest.raises(
        LabError, match="no container for service 'checkout' in Compose project 'lab'"
    ):
        inj.docker_action("checkout", "stop", None, "fault")
    assert docker.mutating() == []


def test_refuses_rows_whose_label_does_not_match(tmp_path):
    """Defence in depth: even if docker returned a row from another project, it's dropped."""

    def lying_docker(args):
        return "c-evil prod\n" if args[1] == "ps" else ""

    inj = _injector(tmp_path, docker=lying_docker)
    with pytest.raises(LabError, match="no container"):
        inj.container_for("payment")


def test_refuses_scaled_services(tmp_path):
    docker = FakeDocker(containers=[("a", "lab", "payment"), ("b", "lab", "payment")])
    with pytest.raises(LabError, match="scale it to one"):
        _injector(tmp_path, docker=docker).container_for("payment")


# -- faults ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("action", "limit", "command", "undo"),
    [
        ("stop", None, ["docker", "stop", "c-pay"], ["docker", "start", "c-pay"]),
        ("pause", None, ["docker", "pause", "c-pay"], ["docker", "unpause", "c-pay"]),
        ("restart", None, ["docker", "restart", "c-pay"], None),
        (
            "cpu_limit",
            "0.2",
            ["docker", "update", "--cpus", "0.2", "c-pay"],
            ["docker", "update", "--cpus", "2", "c-pay"],
        ),
        (
            "memory_limit",
            "64m",
            ["docker", "update", "--memory", "64m", "--memory-swap", "64m", "c-pay"],
            ["docker", "update", "--cpus", "2", "c-pay"],
        ),
    ],
)
def test_docker_faults(tmp_path, action, limit, command, undo):
    docker = FakeDocker()
    fault = {"kind": "docker", "action": action}
    if limit:
        fault["limit"] = limit
    result = _injector(tmp_path, docker=docker).inject_fault(_scenario(**fault))
    assert docker.mutating() == [command]
    assert result.at == T + timedelta(seconds=1)
    act = result.actions[0]
    assert (act.outcome, act.command) == ("done", command)
    assert (act.undo or {}).get("args") == undo


def test_flag_fault_writes_flagd_and_annotates_the_change(tmp_path):
    http = FakeHttp()
    inj = _injector(tmp_path, http=http)
    result = inj.inject_fault(EXAMPLE)
    assert _flag(tmp_path) == "50%"
    assert [a.kind for a in result.actions] == ["flag", "annotation"]
    method, url, body, headers = http.calls[0]
    assert (method, url) == ("POST", "http://grafana.test:3000/api/annotations")
    assert body["tags"] == [ANNOTATION_TAG, "service:payment", "type:flag"]
    assert body["text"] == EXAMPLE.fault["change"]["description"]
    assert body["time"] == int(result.at.timestamp() * 1000)
    assert headers["Authorization"] == "Bearer s3cret-token"


def test_unknown_flag_or_variant(tmp_path):
    inj = _injector(tmp_path)
    with pytest.raises(LabError, match="not in demo.flagd.json"):
        inj.set_flag("nope", "on", "fault")
    with pytest.raises(LabError, match="no variant '25%'"):
        inj.set_flag("paymentFailure", "25%", "fault")
    assert _flag(tmp_path) == "off"


def test_invisible_fault_leaves_no_annotation(tmp_path):
    """A fault without a change-log entry must not reach Grafana annotations, or capture
    would put it in changes.json."""
    http = FakeHttp()
    _injector(tmp_path, http=http).inject_fault(_scenario(kind="docker", action="pause"))
    assert http.calls == []


def test_config_fault_recreates_with_an_override(tmp_path):
    docker = FakeDocker()
    s = _scenario(
        kind="config", env={"MAX_CONN": "2"}, change={"type": "config", "description": "tune pool"}
    )
    result = _injector(tmp_path, docker=docker).inject_fault(s)
    cmd = docker.mutating()[0]
    assert cmd[:4] == ["docker", "compose", "-p", "lab"]
    assert cmd[-5:] == ["up", "-d", "--no-deps", "--force-recreate", "payment"]
    override = Path(cmd[cmd.index("up") - 1])
    assert yaml.safe_load(override.read_text()) == {
        "services": {"payment": {"environment": {"MAX_CONN": "2"}}}
    }
    assert (
        "-f" in result.actions[0].undo["args"]
        and str(override) not in result.actions[0].undo["args"]
    )


def test_decoys_annotate_and_may_flip_a_harmless_flag(tmp_path):
    http = FakeHttp()
    inj = _injector(tmp_path, http=http)
    inj.apply_decoy(EXAMPLE.decoys[0])
    assert len(http.calls) == 1 and http.calls[0][2]["tags"][1] == "service:ad"
    inj.apply_decoy(
        {
            "at_minutes": -1,
            "service": "ad",
            "type": "flag",
            "description": "d",
            "flag": "adHighCpu",
            "variant": "on",
        }
    )
    assert _flag(tmp_path, "adHighCpu") == "on"


# -- dry run -----------------------------------------------------------------------------


def test_dry_run_touches_nothing(tmp_path):
    docker, http = FakeDocker(), FakeHttp()
    inj = _injector(tmp_path, dry_run=True, docker=docker, http=http)
    inj.inject_fault(EXAMPLE)
    inj.inject_fault(_scenario(kind="docker", action="cpu_limit", limit="0.1"))
    inj.apply_decoy(EXAMPLE.decoys[0])
    assert docker.calls == [] and http.calls == []
    assert _flag(tmp_path) == "off"
    assert {a.outcome for a in inj.actions} == {"planned"}
    assert any("<lab/payment>" in " ".join(a.command or []) for a in inj.actions)


def test_dry_run_without_flagd_file_plans(tmp_path):
    inj = _injector(tmp_path, dry_run=True, flagd_file=str(tmp_path / "missing.json"))
    assert inj.set_flag("paymentFailure", "50%", "fault").outcome == "planned"


# -- record and undo ---------------------------------------------------------------------


def test_record_has_every_action_and_no_token(tmp_path):
    inj = _injector(tmp_path)
    inj.inject_fault(EXAMPLE)
    inj.apply_decoy(EXAMPLE.decoys[0])
    text = (tmp_path / "record.jsonl").read_text()
    entries = [json.loads(line) for line in text.splitlines()]
    assert [e["kind"] for e in entries] == ["flag", "annotation", "annotation"]
    assert all(e["outcome"] == "done" and e["at"] for e in entries)
    assert "s3cret" not in text and "Authorization" not in text


def test_failures_are_recorded_and_raised(tmp_path):
    def broken(args):
        if args[1] == "ps":
            return "c-pay lab\n"
        raise LabError("daemon gone")

    inj = _injector(tmp_path, docker=broken)
    with pytest.raises(LabError, match="daemon gone"):
        inj.docker_action("payment", "stop", None, "fault")
    assert inj.actions[-1].outcome == "failed"
    assert json.loads((tmp_path / "record.jsonl").read_text())["error"] == "daemon gone"


def test_undo_all_once(tmp_path):
    docker = FakeDocker()
    inj = _injector(tmp_path, docker=docker)
    inj.inject_fault(EXAMPLE)
    inj.docker_action("payment", "pause", None, "fault")
    undone = inj.undo_all()
    assert [a.description.split(":")[0] for a in undone] == ["undo", "undo"]
    assert docker.mutating()[-1] == ["docker", "unpause", "c-pay"]
    assert _flag(tmp_path) == "off"
    assert inj.undo_all() == []


def test_undo_from_a_record_in_another_process(tmp_path):
    docker = FakeDocker()
    first = _injector(tmp_path, docker=docker)
    first.inject_fault(EXAMPLE)
    first.docker_action("payment", "stop", None, "fault")
    second = _injector(tmp_path, docker=docker)  # same record file
    undone = second.undo_record(tmp_path / "record.jsonl")
    assert len(undone) == 2
    assert docker.mutating()[-1] == ["docker", "start", "c-pay"]
    assert _flag(tmp_path) == "off"
    third = _injector(tmp_path, docker=docker)
    assert third.undo_record(tmp_path / "record.jsonl") == []  # already undone


# -- CLI ---------------------------------------------------------------------------------


def test_cli_plans_by_default(tmp_path, capsys):
    cfg = tmp_path / "lab.yaml"
    cfg.write_text(
        yaml.safe_dump(
            {
                "compose_project": "lab",
                "flagd_file": str(tmp_path / "f.json"),
                "grafana_url": "http://grafana.test",
            }
        )
    )
    scenario = str(ROOT / "lab" / "scenarios" / "example-payment-flag.yaml")
    assert main(["lab", "inject", scenario, "--config", str(cfg)]) == 0
    out = capsys.readouterr().out
    assert "PLANNED fault: flag paymentFailure" in out
    assert "dry run: nothing was changed" in out
    assert main(["lab", "inject", scenario, "--config", str(cfg), "--decoy", "1"]) == 0
    assert "change on recommendation" in capsys.readouterr().out
    assert main(["lab", "inject", scenario, "--config", str(cfg), "--decoy", "9"]) == 1
    bad = tmp_path / "bad.yaml"
    bad.write_text("compose_files: []\n")
    assert main(["lab", "inject", scenario, "--config", str(bad)]) == 1
    assert "compose_project is required" in capsys.readouterr().out


def test_cli_undo_dry_run(tmp_path, capsys):
    cfg = tmp_path / "lab.yaml"
    cfg.write_text(yaml.safe_dump({"compose_project": "lab"}))
    record = tmp_path / "r.jsonl"
    record.write_text("")
    assert main(["lab", "undo", "--config", str(cfg), "--from-record", str(record)]) == 0
    assert "nothing to undo" in capsys.readouterr().out


# -- podman (IRB-601) --------------------------------------------------------------------


class FakePodman(FakeDocker):
    def __call__(self, args):
        args = list(args)
        assert args[0] == "podman", args
        return super().__call__(["docker", *args[1:]])


def test_podman_cli_and_compose_command(tmp_path):
    podman = FakePodman()
    inj = _injector(
        tmp_path, docker=podman, container_cli="podman", compose_command=["podman", "compose"]
    )
    inj.docker_action("payment", "stop", None, "fault")
    inj.redeploy("payment", {"MODE": "stale"}, "fault")
    assert podman.calls[-2][1] == "stop"  # recorded as docker by the fake; real call was podman
    action = inj.actions[-1]
    assert action.command[:4] == ["podman", "compose", "-p", "lab"]
    assert action.undo["args"][:2] == ["podman", "compose"]
    assert inj.actions[0].undo["args"][0] == "podman"


def test_compose_command_defaults_to_the_cli(tmp_path):
    cfg = _config(tmp_path, container_cli="podman")
    assert cfg.compose_command == ("podman", "compose")
    assert _config(tmp_path).compose_command == ("docker", "compose")


@pytest.mark.parametrize(
    "over",
    [
        {"container_cli": "nerdctl"},
        {"compose_command": "podman compose"},
        {"compose_command": []},
        {"compose_command": ["sh", "-c", "rm -rf /"]},
    ],
)
def test_cli_settings_are_validated(tmp_path, over):
    with pytest.raises(LabConfigError):
        _config(tmp_path, **over)


def test_annotations_off_records_but_never_calls_grafana(tmp_path):
    http = FakeHttp()
    inj = _injector(tmp_path, http=http, annotations=False)
    inj.inject_fault(load_scenario(ROOT / "lab" / "scenarios" / "example-payment-flag.yaml"))
    assert http.calls == []
    note = inj.actions[-1]
    assert note.kind == "annotation" and note.outcome == "skipped"
    assert "annotations off" in note.description
    assert inj.undo_all()[0].kind == "flag"  # the fault is still undone


def test_annotations_setting_is_a_bool(tmp_path):
    with pytest.raises(LabConfigError):
        _config(tmp_path, annotations="no")

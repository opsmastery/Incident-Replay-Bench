"""IRB-601b: `bench lab up/down` wires the OpenTelemetry Demo to a Grafana stack (no Docker)."""

from pathlib import Path

import pytest
import yaml

from replay_bench.lab import stack
from replay_bench.lab.config import LabConfig, LabConfigError


@pytest.fixture
def demo(tmp_path):
    d = tmp_path / "opentelemetry-demo"
    (d / "src" / "flagd").mkdir(parents=True)
    for f in ("compose.yaml", "compose.full.yaml", ".env", ".env.override"):
        (d / f).write_text("")
    (d / "src" / "flagd" / "demo.flagd.json").write_text("{}")
    return d


def _lab(tmp_path, **stack_cfg):
    cfg = tmp_path / "lab.yaml"
    data = {
        "compose_project": "otel-demo",
        "stack": {"demo_dir": "opentelemetry-demo", **stack_cfg},
    }
    cfg.write_text(yaml.safe_dump(data))
    return LabConfig.load(cfg, env={})


def test_stack_derives_files_command_flagd_and_grafana(tmp_path, demo):
    lab = _lab(tmp_path, demo_version="3.1.0")
    runtime = tmp_path / ".lab-runtime"
    assert lab.compose_files == (str(demo / "compose.yaml"), str(runtime / "compose.lab.yaml"))
    assert lab.compose_command == (
        "docker",
        "compose",
        "--env-file",
        str(demo / ".env"),
        "--env-file",
        str(demo / ".env.override"),
        "--env-file",
        str(runtime / "lab.env"),
    )
    assert lab.flagd_file == demo / "src" / "flagd" / "demo.flagd.json"
    assert lab.grafana_url == "http://127.0.0.1:3000"
    assert lab.stack.problems() == []


def test_paths_resolve_against_the_config_file_not_the_working_folder(tmp_path, demo, monkeypatch):
    monkeypatch.chdir(demo)  # anywhere else
    lab = _lab(tmp_path)
    assert lab.stack.demo_dir == demo.resolve()


def test_bundled_overlay_adds_lgtm_on_loopback_and_mounts_the_extras(tmp_path, demo):
    lab = _lab(tmp_path)
    overlay = lab.stack.overlay()
    lgtm = overlay["services"]["lgtm"]
    assert lgtm["image"] == stack.LGTM_IMAGE
    assert all(p.startswith("127.0.0.1:") for p in lgtm["ports"])
    collector = overlay["services"]["otel-collector"]
    assert collector["volumes"] == [f"{lab.stack.collector_file}:/etc/otelcol-config-extras.yml:ro"]
    assert collector["depends_on"] == {"lgtm": {"condition": "service_started"}}


def test_collector_extras_keep_span_metrics_and_send_every_signal(tmp_path, demo):
    extras = _lab(tmp_path).stack.collector_extras()
    assert extras["exporters"] == {"otlp_http/lab": {"endpoint": "http://lgtm:4318"}}
    pipes = extras["service"]["pipelines"]
    assert pipes["traces"]["exporters"] == ["span_metrics", "otlp_http/lab"]
    assert pipes["metrics"]["exporters"] == ["otlp_http/lab"]
    assert pipes["logs"]["exporters"] == ["otlp_http/lab"]
    assert all(set(p) == {"exporters"} for p in pipes.values())  # receivers stay the demo's


def test_external_backend_needs_an_endpoint_and_adds_no_services(tmp_path, demo):
    with pytest.raises(LabConfigError, match="otlp_endpoint is required"):
        _lab(tmp_path, backend="external")
    lab = _lab(tmp_path, backend="external", otlp_endpoint="http://mini.local:4318/")
    assert set(lab.stack.overlay()["services"]) == {"otel-collector"}
    assert lab.stack.collector_extras()["exporters"]["otlp_http/lab"]["endpoint"] == (
        "http://mini.local:4318"
    )
    assert lab.grafana_url is None and lab.stack.urls() == {}


@pytest.mark.parametrize(
    ("cfg", "message"),
    [
        ({"demo_files": ["compose.full.yaml"]}, "must include compose.yaml"),
        ({"demo_files": ["compose.yaml", "compose.observability.yaml"]}, "may add only"),
        ({"backend": "cloud"}, "backend must be one of"),
        ({"otlp_endpoint": "lgtm:4318"}, "http"),
        ({"grafana": 1}, "unknown stack keys"),
    ],
)
def test_bad_stack_config_is_refused(tmp_path, demo, cfg, message):
    with pytest.raises(LabConfigError, match=message):
        _lab(tmp_path, **cfg)


def test_stack_and_compose_files_are_exclusive(tmp_path, demo):
    data = {
        "compose_project": "otel-demo",
        "compose_files": ["x.yaml"],
        "stack": {"demo_dir": str(demo)},
    }
    with pytest.raises(LabConfigError, match="comes from the stack"):
        LabConfig.from_mapping(data, env={})


def test_full_demo_files_keep_the_demo_order(tmp_path, demo):
    lab = _lab(tmp_path, demo_files=["compose.full.yaml", "compose.yaml"])
    assert [Path(f).name for f in lab.compose_files] == [
        "compose.yaml",
        "compose.full.yaml",
        "compose.lab.yaml",
    ]


def test_up_writes_then_runs_and_down_touches_only_the_project(tmp_path, demo):
    lab = _lab(tmp_path, demo_version="3.1.0")
    ran = []
    up = stack.plan_up(lab)
    assert stack.execute(up, runner=lambda c: ran.append(c) or 0) == 0
    assert (tmp_path / ".lab-runtime" / "lab.env").read_text().splitlines()[1:] == [
        "DEMO_VERSION=3.1.0"
    ]
    written = yaml.safe_load(lab.stack.overlay_file.read_text())
    assert written == lab.stack.overlay()
    assert ran[0][-2:] == ["up", "-d"] and ran[0][ran[0].index("-p") + 1] == "otel-demo"
    down = stack.plan_down(lab, volumes=True)
    assert down.files == {} and down.commands[0][-2:] == ["down", "--volumes"]


def test_a_failed_command_stops_the_plan(tmp_path, demo):
    plan = stack.StackPlan(files={}, commands=[["a"], ["b"]])
    ran = []
    assert stack.execute(plan, runner=lambda c: ran.append(c) or 3) == 3
    assert ran == [["a"]]


def test_problems_name_a_missing_checkout(tmp_path):
    lab = _lab(tmp_path)
    assert lab.stack.problems() == [
        f"stack.demo_dir {tmp_path / 'opentelemetry-demo'} is not a folder"
    ]


def test_render_is_deterministic(tmp_path, demo):
    lab = _lab(tmp_path)
    assert lab.stack.render() == lab.stack.render()


def test_cli_plans_without_acting(tmp_path, demo, capsys):
    from replay_bench.cli import main

    _lab(tmp_path)
    cfg = str(tmp_path / "lab.yaml")
    assert main(["lab", "up", "--config", cfg]) == 0
    out = capsys.readouterr().out
    assert "WRITE" in out and "up -d" in out and "dry run" in out
    assert not (tmp_path / ".lab-runtime").exists()
    assert main(["lab", "down", "--config", cfg, "--volumes"]) == 0
    assert "down --volumes" in capsys.readouterr().out


def test_cli_up_without_a_stack_section_fails(tmp_path, capsys):
    from replay_bench.cli import main

    cfg = tmp_path / "lab.yaml"
    cfg.write_text("compose_project: shop\n")
    assert main(["lab", "up", "--config", str(cfg)]) == 1
    assert "need a stack section" in capsys.readouterr().out

"""IRB-602: seed scenario format; rendering truth, changes, alert and manifest."""

import copy
import json
import shutil
from pathlib import Path

import pytest
import yaml

from replay_bench.cli import main
from replay_bench.leaks import scan_pack
from replay_bench.pack import load_truth, validate_pack
from replay_bench.scenario import (
    ScenarioError,
    fault_summary,
    load_scenario,
    render,
    scenario_problems,
    write_rendered,
)

ROOT = Path(__file__).parent.parent
SCENARIOS = sorted((ROOT / "lab" / "scenarios").glob("*.yaml"))
EXAMPLE = ROOT / "lab" / "scenarios" / "example-payment-flag.yaml"
BASE = yaml.safe_load(EXAMPLE.read_text())
FAULT_AT, ALERT_AT = "2026-01-10T14:00:00Z", "2026-01-10T14:04:30Z"
GUID = "0f8fad5b-d9cb-469f-a165-70867728950e"
TOPOLOGY = {"services": [{"name": n, "depends_on": []} for n in ("checkout", "payment", "ad")]}


def _scenario(**changes):
    data = copy.deepcopy(BASE)
    for dotted, value in changes.items():
        *parents, key = dotted.split("__")
        node = data
        for p in parents:
            node = node[p]
        if value is None:
            node.pop(key, None)
        else:
            node[key] = value
    return data


def _render_pack(tmp_path: Path, name: str = "lab-pack") -> Path:
    files = render(load_scenario(EXAMPLE), FAULT_AT, ALERT_AT, pack_id=name, canary_guid=GUID)
    out = write_rendered(files, tmp_path / name)
    (out / "topology.json").write_text(json.dumps(TOPOLOGY))
    return out


# -- the format --------------------------------------------------------------------------


@pytest.mark.parametrize("path", SCENARIOS, ids=lambda p: p.name)
def test_repo_scenarios_are_valid(path):
    assert load_scenario(path).id == path.stem


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"fault__flag": None}, "fault.flag is required for kind 'flag'"),
        ({"fault__kind": "docker", "fault__flag": None}, "fault.action is required"),
        (
            {"fault__kind": "docker", "fault__flag": None, "fault__action": "cpu_limit"},
            "fault.limit is required for action 'cpu_limit'",
        ),
        (
            {"fault__kind": "config", "fault__flag": None, "fault__change": None},
            "fault.change is required",
        ),
        ({"fault__action": "stop"}, "fault.action does not apply to kind 'flag'"),
        (
            {
                "decoys": [
                    {"at_minutes": -30, "service": "ad", "type": "deploy", "description": "d"}
                ]
            },
            "after the baseline starts",
        ),
        ({"fault__kind": "magic"}, "fault.kind"),
        ({"symptom__check": None}, "check"),
        ({"surprise": 1}, "surprise"),
    ],
)
def test_bad_scenarios(changes, message):
    problems = scenario_problems(_scenario(**changes))
    assert any(message in p for p in problems), problems


# -- titles come from the symptom, never the fault (invariant 6) --------------------------


@pytest.mark.parametrize(
    ("field", "value", "why"),
    [
        ("title", "Payment failing at checkout", "the fault target"),
        ("title", "paymentFailure fallout", "the fault flag"),
        ("title", "PAYMENTFAILURE fallout", "the fault flag"),
        ("title", "Checkout failure spike", "a word of the fault flag"),
        ("title", "Charges rejected at checkout", "a cause keyword"),
        ("alert_name", "CheckoutChargeErrors", "a cause keyword"),
        ("summary", "checkout: payment calls erroring", "the fault target"),
    ],
)
def test_agent_visible_symptom_cannot_name_the_fault(field, value, why):
    problems = scenario_problems(_scenario(**{f"symptom__{field}": value}))
    assert any(f"symptom.{field} names {why}" in p for p in problems), problems


def test_symptom_may_name_the_target_when_it_is_where_the_symptom_shows():
    data = _scenario(symptom__service="payment", symptom__title="Payment latency up")
    data["truth"]["root_causes"][0]["component"] = "payment"
    assert scenario_problems(data) == []


def test_generated_titles_never_contain_fault_words(tmp_path):
    files = render(load_scenario(EXAMPLE), FAULT_AT, ALERT_AT)
    visible = " ".join(
        [
            files["manifest.yaml"]["title"],
            files["alert.json"]["name"],
            files["alert.json"]["summary"],
        ]
    ).lower()
    for word in ("paymentfailure", "payment", "charge", "fail"):
        assert word not in visible


# -- rendering ---------------------------------------------------------------------------


def test_render_outputs():
    files = render(load_scenario(EXAMPLE), FAULT_AT, ALERT_AT, canary_guid=GUID)
    m, alert, changes, truth = (
        files[n] for n in ("manifest.yaml", "alert.json", "changes.json", "truth.yaml")
    )
    assert m["t0"] == alert["timestamp"] == ALERT_AT
    assert (m["source"], m["telemetry_provenance"]) == ("lab", "captured")
    assert m["telemetry_window_before_minutes"] == 35  # 30 baseline + 4.5 min, rounded up
    assert m["duration_minutes"] == 45
    assert m["canary"] == truth["canary"]
    assert [c["timestamp"] for c in changes] == sorted(c["timestamp"] for c in changes)
    assert [c["service"] for c in changes] == ["ad", "recommendation", "payment"]
    rc = truth["root_causes"][0]
    assert rc["component"] == "payment"
    assert rc["trigger"].startswith(f"{FAULT_AT} fault flag paymentFailure = 50%")
    assert "change log shows: Flag rollout" in rc["trigger"]
    assert len(truth["red_herrings"]) == 2  # the decoys, not the real change
    assert truth["timeline"][-1] == {"timestamp": ALERT_AT, "event": "CheckoutErrorRateHigh fires"}
    assert "human_timeline" not in truth  # no humans responded to a lab incident


def test_render_is_deterministic():
    s = load_scenario(EXAMPLE)
    assert render(s, FAULT_AT, ALERT_AT, canary_guid=GUID) == render(
        s, FAULT_AT, ALERT_AT, canary_guid=GUID
    )


def test_decoys_outside_the_capture_window_are_dropped():
    data = _scenario()
    data["decoys"].append(
        {"at_minutes": 200, "service": "ad", "type": "deploy", "description": "late"}
    )
    from replay_bench.scenario import Scenario

    changes = render(Scenario(data), FAULT_AT, ALERT_AT)["changes.json"]
    assert "late" not in [c["description"] for c in changes]


def test_invisible_faults_have_no_change_entry():
    from replay_bench.scenario import Scenario

    data = _scenario(
        fault__kind="docker",
        fault__flag=None,
        fault__variant=None,
        fault__change=None,
        fault__action="pause",
    )
    assert scenario_problems(data) == []
    files = render(Scenario(data), FAULT_AT, ALERT_AT)
    assert [c["service"] for c in files["changes.json"]] == ["ad", "recommendation"]
    assert files["truth.yaml"]["root_causes"][0]["trigger"] == f"{FAULT_AT} docker pause payment"


def test_fault_summaries():
    assert fault_summary(
        {"kind": "docker", "target": "x", "action": "memory_limit", "limit": "64m"}
    ) == ("docker memory_limit x to 64m")
    assert (
        fault_summary(
            {
                "kind": "config",
                "target": "x",
                "env": {"B": "1", "A": "2"},
                "change": {"type": "config", "description": "d"},
            }
        )
        == "config redeploy of x (A, B); change log shows: d"
    )


@pytest.mark.parametrize(
    ("fault_at", "alert_at", "message"),
    [
        (ALERT_AT, FAULT_AT, "before fault_at"),
        (FAULT_AT, "2026-01-10T14:30:00Z", "discard this seeding"),
        ("2026-01-10T14:00:00", ALERT_AT, "needs a timezone"),
        ("soon", ALERT_AT, "ISO 8601"),
    ],
)
def test_render_rejects_bad_times(fault_at, alert_at, message):
    with pytest.raises(ScenarioError, match=message):
        render(load_scenario(EXAMPLE), fault_at, alert_at)


def test_rendered_pack_validates_and_scans_clean_of_quotes(tmp_path):
    pack = _render_pack(tmp_path)
    assert validate_pack(pack) == []
    assert load_truth(pack).root_causes[0].component == "payment"
    # the real change names its component and may hit names-cause; nothing quotes truth
    assert [w for w in scan_pack(pack).warnings if w.rule == "quotes-truth"] == []
    assert "fault flag" not in (pack / "changes.json").read_text()


def test_write_rendered_never_overwrites(tmp_path):
    files = render(load_scenario(EXAMPLE), FAULT_AT, ALERT_AT)
    write_rendered(files, tmp_path / "p")
    with pytest.raises(ScenarioError, match="already has"):
        write_rendered(files, tmp_path / "p")


def test_load_scenario_checks_file_name(tmp_path):
    other = tmp_path / "renamed.yaml"
    shutil.copy(EXAMPLE, other)
    with pytest.raises(ScenarioError, match="must match the file name"):
        load_scenario(other)


# -- lab source in the pack spec ---------------------------------------------------------


def test_lab_packs_need_captured_provenance(tmp_path):
    pack = _render_pack(tmp_path)
    m = pack / "manifest.yaml"
    m.write_text(
        m.read_text().replace(
            "telemetry_provenance: captured", "telemetry_provenance: reconstructed"
        )
    )
    assert "manifest.yaml: lab packs need telemetry_provenance: captured" in validate_pack(pack)


# -- CLI ---------------------------------------------------------------------------------


def test_cli_validate_and_render(tmp_path, capsys):
    assert main(["lab", "scenario", "validate", str(EXAMPLE)]) == 0
    bad = tmp_path / "bad.yaml"
    bad.write_text("spec_version: '0'\n")
    assert main(["lab", "scenario", "validate", str(EXAMPLE), str(bad)]) == 1
    out = tmp_path / "seeded-pack"
    args = [
        "lab",
        "scenario",
        "render",
        str(EXAMPLE),
        "--fault-at",
        FAULT_AT,
        "--alert-at",
        ALERT_AT,
        "--out",
        str(out),
        "--canary-guid",
        GUID,
    ]
    assert main(args) == 0
    assert yaml.safe_load((out / "manifest.yaml").read_text())["id"] == "seeded-pack"
    assert (out / "truth.yaml").read_text().startswith("# SEALED")
    assert main(args) == 1  # refuses to overwrite
    assert "already has" in capsys.readouterr().out

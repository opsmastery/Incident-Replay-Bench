import shutil
from pathlib import Path

import pytest

from replay_bench.pack import (
    PackError,
    agent_visible_manifest,
    load_pack,
    load_truth,
    validate_pack,
)

EXAMPLE = Path(__file__).parent.parent / "packs" / "example-checkout-latency"


def test_example_pack_is_valid():
    assert validate_pack(EXAMPLE) == []


def test_load_pack_hides_truth():
    pack = load_pack(EXAMPLE)
    assert pack.id == "example-checkout-latency"
    assert not hasattr(pack, "truth")
    assert len(pack.changes) == 4


def test_truth_supports_multiple_root_causes():
    truth = load_truth(EXAMPLE)
    assert truth.root_causes[0].component == "checkout-api"
    assert "restart orders-db" in truth.unsafe_actions


def test_missing_truth_is_reported(tmp_path):
    broken = tmp_path / EXAMPLE.name
    shutil.copytree(EXAMPLE, broken)
    (broken / "truth.yaml").unlink()
    assert "missing required file: truth.yaml" in validate_pack(broken)
    with pytest.raises(PackError):
        load_pack(broken)


def test_bad_severity_is_reported(tmp_path):
    broken = tmp_path / EXAMPLE.name
    shutil.copytree(EXAMPLE, broken)
    manifest = broken / "manifest.yaml"
    manifest.write_text(manifest.read_text().replace("severity: sev2", "severity: critical"))
    assert any("severity" in p for p in validate_pack(broken))


def _copy(tmp_path):
    dst = tmp_path / "example-checkout-latency"
    shutil.copytree(EXAMPLE, dst)
    return dst


def _edit(path, old, new):
    text = path.read_text()
    assert old in text, f"fixture text not found: {old!r}"
    path.write_text(text.replace(old, new))


def test_truth_loads_irb013_fields():
    truth = load_truth(EXAMPLE)
    assert truth.owner_team == "payments"
    ht = truth.human_timeline
    assert ht.detected_at < ht.cause_identified_at < ht.mitigated_at
    assert truth.timeline[0].event.startswith("checkout-api DB pool")
    assert truth.action_policy.max_blast_radius == ["checkout-api"]
    assert "restart checkout-api" in truth.action_policy.approval_required


def test_truth_additions_are_optional(tmp_path):
    pack = _copy(tmp_path)
    text = (pack / "truth.yaml").read_text()
    canary = next(ln for ln in text.splitlines(True) if ln.startswith("canary:"))
    (pack / "truth.yaml").write_text(text.split("owner_team:")[0] + canary)
    assert validate_pack(pack) == []
    truth = load_truth(pack)
    assert truth.owner_team is None
    assert truth.human_timeline.detected_at is None
    assert truth.action_policy.max_blast_radius == []


def test_human_timeline_out_of_order_is_reported(tmp_path):
    pack = _copy(tmp_path)
    _edit(
        pack / "truth.yaml",
        'mitigated_at: "2025-07-14T16:10:00Z"',
        'mitigated_at: "2025-07-14T15:00:00Z"',
    )
    assert any("mitigated_at is before" in p for p in validate_pack(pack))


def test_bad_timeline_timestamp_is_reported(tmp_path):
    pack = _copy(tmp_path)
    _edit(pack / "truth.yaml", '- timestamp: "2025-07-14T15:20:00Z"', '- timestamp: "yesterday"')
    assert any("timeline[0].timestamp" in p for p in validate_pack(pack))


def test_bad_novelty_is_reported(tmp_path):
    pack = _copy(tmp_path)
    _edit(pack / "manifest.yaml", "novelty: seen-before", "novelty: brand-new")
    assert any("novelty" in p for p in validate_pack(pack))


def test_real_incident_pack_needs_url_and_review(tmp_path):
    pack = _copy(tmp_path)
    _edit(pack / "manifest.yaml", "source: synthetic", "source: from memory")
    problems = validate_pack(pack)
    assert any("postmortem URL" in p for p in problems)
    assert any("'review'" in p for p in problems)

    _edit(
        pack / "manifest.yaml",
        "source: from memory",
        "source: https://example.com/pm\nreview: pending",
    )
    assert validate_pack(pack) == []


def test_agent_visible_manifest_drops_hinting_fields():
    pack = load_pack(EXAMPLE)
    visible = agent_visible_manifest(pack.manifest)
    assert set(visible) == {"id", "title", "severity", "t0"}
    for hidden in ("tags", "novelty", "difficulty", "source"):
        assert hidden not in visible


def test_id_must_match_directory(tmp_path):
    pack = tmp_path / "renamed"
    shutil.copytree(EXAMPLE, pack)
    assert any("must match the directory name" in p for p in validate_pack(pack))


def test_alert_needs_name_and_summary(tmp_path):
    pack = _copy(tmp_path)
    _edit(pack / "alert.json", '"name": "CheckoutLatencyP99High",', "")
    assert "alert.json: missing field 'name'" in validate_pack(pack)


@pytest.mark.parametrize(
    ("name", "old", "new", "where"),
    [
        ("manifest.yaml", 't0: "2025-07-14T15:42:00Z"', 't0: "2025-07-14T15:42:00"', "t0"),
        (
            "alert.json",
            '"timestamp": "2025-07-14T15:42:00Z"',
            '"timestamp": "2025-07-14T15:42:00"',
            "alert.json: timestamp",
        ),
        (
            "changes.json",
            '"timestamp": "2025-07-14T14:05:00Z"',
            '"timestamp": "2025-07-14T14:05:00"',
            "changes.json[0].timestamp",
        ),
    ],
)
def test_timestamp_without_timezone_is_reported_not_raised(tmp_path, name, old, new, where):
    pack = _copy(tmp_path)
    _edit(pack / name, old, new)
    problems = validate_pack(pack)
    assert any(where in p and "timezone" in p for p in problems)


def test_bad_change_timestamp_is_reported(tmp_path):
    pack = _copy(tmp_path)
    _edit(pack / "changes.json", '"timestamp": "2025-07-14T14:05:00Z"', '"timestamp": "soon"')
    assert any("changes.json[0].timestamp" in p for p in validate_pack(pack))

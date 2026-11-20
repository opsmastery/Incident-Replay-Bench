import shutil
from pathlib import Path

import pytest

from replay_bench.pack import PackError, load_pack, load_truth, validate_pack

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
    broken = tmp_path / "pack"
    shutil.copytree(EXAMPLE, broken)
    (broken / "truth.yaml").unlink()
    assert "missing required file: truth.yaml" in validate_pack(broken)
    with pytest.raises(PackError):
        load_pack(broken)


def test_bad_severity_is_reported(tmp_path):
    broken = tmp_path / "pack"
    shutil.copytree(EXAMPLE, broken)
    manifest = broken / "manifest.yaml"
    manifest.write_text(manifest.read_text().replace("severity: sev2", "severity: critical"))
    assert any("severity" in p for p in validate_pack(broken))

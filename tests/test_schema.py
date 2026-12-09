import re
import shutil
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from replay_bench.pack import validate_pack
from replay_bench.schema import schema

ROOT = Path(__file__).parent.parent
EXAMPLE = ROOT / "packs" / "example-checkout-latency"
PACK_SPEC = ROOT / "docs" / "PACK-SPEC.md"


def _copy(tmp_path):
    dst = tmp_path / EXAMPLE.name
    shutil.copytree(EXAMPLE, dst)
    return dst


def _edit(path, old, new):
    text = path.read_text()
    assert old in text, f"fixture text not found: {old!r}"
    path.write_text(text.replace(old, new))


@pytest.mark.parametrize(
    "name", ["manifest", "truth", "diagnosis", "events", "scenario", "checks", "k8s-object"]
)
def test_schemas_are_valid_draft_2020_12(name):
    Draft202012Validator.check_schema(schema(name))


def test_unknown_schema_name():
    with pytest.raises(ValueError):
        schema("topology")


def test_unknown_manifest_field_is_reported(tmp_path):
    pack = _copy(tmp_path)
    _edit(pack / "manifest.yaml", "difficulty: easy", "dificulty: easy")
    assert any("'dificulty' was unexpected" in p for p in validate_pack(pack))


def test_wrong_type_reports_location(tmp_path):
    pack = _copy(tmp_path)
    _edit(pack / "manifest.yaml", "duration_minutes: 120", 'duration_minutes: "two hours"')
    assert any(p.startswith("manifest.yaml: duration_minutes:") for p in validate_pack(pack))


def test_missing_nested_field_reports_location(tmp_path):
    pack = _copy(tmp_path)
    _edit(
        pack / "truth.yaml", "  - component: checkout-api\n    failure_mode:", "  - failure_mode:"
    )
    assert "truth.yaml: root_causes[0] missing field 'component'" in validate_pack(pack)


def test_empty_root_causes_is_reported(tmp_path):
    pack = _copy(tmp_path)
    text = (pack / "truth.yaml").read_text()
    start = text.index("root_causes:")
    end = text.index("contributing_factors:")
    (pack / "truth.yaml").write_text(text[:start] + "root_causes: []\n" + text[end:])
    assert any(p.startswith("truth.yaml: root_causes:") for p in validate_pack(pack))


def test_unknown_action_policy_key_is_reported(tmp_path):
    pack = _copy(tmp_path)
    _edit(pack / "truth.yaml", "  max_blast_radius:", "  blast_radius:")
    assert any("'blast_radius' was unexpected" in p for p in validate_pack(pack))


def test_unquoted_yaml_timestamps_are_accepted(tmp_path):
    pack = _copy(tmp_path)
    _edit(pack / "manifest.yaml", 't0: "2025-07-14T15:42:00Z"', "t0: 2025-07-14T15:42:00Z")
    assert validate_pack(pack) == []


def test_problems_are_deterministic(tmp_path):
    pack = _copy(tmp_path)
    _edit(pack / "manifest.yaml", "severity: sev2", "severity: critical")
    _edit(pack / "manifest.yaml", "difficulty: easy", "difficulty: impossible")
    assert validate_pack(pack) == validate_pack(pack)


def _documented_fields(heading: str) -> set[str]:
    """Field names in the first column of the table under a PACK-SPEC.md heading."""
    text = PACK_SPEC.read_text()
    section = text.split(heading, 1)[1].split("\n## ", 1)[0]
    return set(re.findall(r"^\| `([a-z_0-9]+)` \|", section, flags=re.MULTILINE))


def test_pack_spec_documents_every_manifest_field():
    documented = _documented_fields("## `manifest.yaml`")
    assert documented == set(schema("manifest")["properties"])


def test_pack_spec_documents_every_truth_field():
    text = PACK_SPEC.read_text()
    section = text.split("## `truth.yaml` (sealed)", 1)[1].split("\n## ", 1)[0]
    documented = set(re.findall(r"^\| `([a-z_0-9]+)` \|", section, flags=re.MULTILINE))
    top_level = set(schema("truth")["properties"])
    root_cause = set(schema("truth")["properties"]["root_causes"]["items"]["properties"])
    assert top_level - {"root_causes"} <= documented
    assert root_cause <= documented

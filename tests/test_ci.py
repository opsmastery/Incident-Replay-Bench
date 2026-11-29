"""Guard the CI workflow so the checks CLAUDE.md requires can't silently drop out."""

from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "ci.yml"


def _job() -> dict:
    data = yaml.safe_load(WORKFLOW.read_text())
    return data["jobs"]["test"]


def test_matrix_covers_supported_pythons() -> None:
    assert _job()["strategy"]["matrix"]["python"] == ["3.10", "3.11", "3.12", "3.13"]


def test_required_checks_run() -> None:
    commands = [step.get("run", "") for step in _job()["steps"]]
    for required in (
        "ruff check .",
        "ruff format --check .",
        "pytest -q",
        "bench pack validate packs/example-checkout-latency",
    ):
        assert required in commands, f"CI no longer runs: {required}"


def test_workflow_token_is_read_only() -> None:
    data = yaml.safe_load(WORKFLOW.read_text())
    assert data["permissions"] == {"contents": "read"}

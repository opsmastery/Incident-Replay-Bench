"""Guard the local CI runner so the checks CLAUDE.md requires can't silently drop out."""

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CI_SCRIPT = ROOT / "scripts" / "ci.sh"
WORKFLOWS = ROOT / ".github" / "workflows"


def _script() -> str:
    return CI_SCRIPT.read_text()


def test_ci_script_is_executable() -> None:
    assert CI_SCRIPT.stat().st_mode & 0o111, "scripts/ci.sh must be executable"


def test_matrix_covers_supported_pythons() -> None:
    match = re.search(r"^for py in (.+); do$", _script(), re.MULTILINE)
    assert match, "scripts/ci.sh no longer loops over Python versions"
    assert match.group(1).split() == ["3.11", "3.12", "3.13", "3.14", "3.15"]


def test_required_checks_run() -> None:
    lines = [line.strip() for line in _script().splitlines()]
    for required in (
        "ruff check .",
        "ruff format --check .",
        "pytest -q",
        "bench pack validate packs/example-checkout-latency",
    ):
        assert required in lines, f"CI no longer runs: {required}"


def test_ci_script_fails_fast() -> None:
    assert "set -euo pipefail" in _script()


def test_any_workflow_token_is_read_only() -> None:
    # CI runs locally now; any GitHub workflow added later must still keep
    # its token read-only.
    for workflow in sorted(WORKFLOWS.glob("*.y*ml")):
        data = yaml.safe_load(workflow.read_text())
        assert data.get("permissions") == {"contents": "read"}, workflow.name

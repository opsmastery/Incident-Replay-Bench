"""Keep the ADR folder consistent: numbered files, a status line, and an index entry each."""

import re
from pathlib import Path

ADR_DIR = Path(__file__).parent.parent / "docs" / "adr"
STATUSES = ("Proposed", "Accepted", "Superseded")


def _adrs():
    return sorted(ADR_DIR.glob("[0-9][0-9][0-9][0-9]-*.md"))


def test_adrs_exist_and_are_numbered_in_sequence():
    numbers = [int(p.name[:4]) for p in _adrs()]
    assert numbers == list(range(1, len(numbers) + 1))


def test_each_adr_has_title_status_and_sections():
    for path in _adrs():
        text = path.read_text()
        assert text.startswith(f"# {path.name[:4]}. "), path.name
        status = re.search(r"^Status: \**(\w+)", text, flags=re.MULTILINE)
        assert status and status.group(1) in STATUSES, path.name
        for section in ("## Context", "## Decision", "## Consequences"):
            assert section in text, f"{path.name} missing {section}"


def test_index_lists_every_adr():
    index = (ADR_DIR / "README.md").read_text()
    for path in _adrs():
        assert f"]({path.name})" in index, f"README.md does not list {path.name}"

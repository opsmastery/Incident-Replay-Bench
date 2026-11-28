"""IRB-210: search_past_incidents over incident_history/, gated by the clock."""

import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest

from replay_bench.history import HistoryError, history_problems, load_history, parse_entry
from replay_bench.pack import load_truth, validate_pack

EXAMPLE = Path(__file__).parent.parent / "packs" / "example-checkout-latency"
T0 = datetime(2025, 7, 14, 15, 42, tzinfo=timezone.utc)

GOOD = """---
date: "2025-01-02T03:04:05Z"
title: " Cache stampede "
services: [web-frontend]
severity: sev2
---

Body text.
"""


def _copy(tmp_path: Path) -> Path:
    dst = tmp_path / EXAMPLE.name
    shutil.copytree(EXAMPLE, dst)
    return dst


def _entry(pack: Path, name: str, text: str) -> None:
    (pack / "incident_history" / name).write_text(text)


# -- parsing and validation --------------------------------------------------------------


def test_parse_entry():
    e = parse_entry("2025-cache.md", GOOD)
    assert e.id == "2025-cache"
    assert e.date == datetime(2025, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    assert (e.title, e.services, e.severity, e.body) == (
        "Cache stampede",
        ["web-frontend"],
        "sev2",
        "Body text.",
    )
    minimal = parse_entry("m.md", "---\ndate: 2025-01-02T03:04:05Z\ntitle: t\n---\n")
    assert (minimal.services, minimal.severity, minimal.body) == ([], None, "")


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("no front matter", "must start with YAML front matter"),
        ("---\n[unclosed\n---\n", "not valid YAML"),
        ("---\n- a\n---\n", "must be a mapping"),
        ("---\ntitle: t\n---\n", "needs 'date'"),
        ("---\ndate: '2025-01-02T03:04:05Z'\n---\n", "non-empty 'title'"),
        ("---\ndate: '2025-01-02T03:04:05'\ntitle: t\n---\n", "needs a timezone"),
        ("---\ndate: yesterday\ntitle: t\n---\n", "ISO 8601"),
        ("---\ndate: 5\ntitle: t\n---\n", "ISO 8601"),
        ("---\ndate: '2025-01-02T03:04:05Z'\ntitle: t\nservices: db\n---\n", "list of component"),
        ("---\ndate: '2025-01-02T03:04:05Z'\ntitle: t\nseverity: high\n---\n", "severity"),
        ("---\ndate: '2025-01-02T03:04:05Z'\ntitle: t\nroot_cause: x\n---\n", "unknown"),
    ],
)
def test_bad_entries(text, message):
    with pytest.raises(HistoryError, match=message):
        parse_entry("x.md", text)


def test_example_history_is_valid_and_sorted():
    entries = load_history(EXAMPLE)
    assert len(entries) == 2
    assert [e.date for e in entries] == sorted(e.date for e in entries)
    assert all(e.date < T0 for e in entries)
    assert history_problems(EXAMPLE, T0) == []


def test_validator_reports_bad_and_late_entries(tmp_path):
    pack = _copy(tmp_path)
    _entry(pack, "late.md", "---\ndate: '2025-07-14T15:42:00Z'\ntitle: t\n---\n")
    _entry(pack, "broken.md", "nope")
    problems = validate_pack(pack, include_truth=False)  # agent-visible: checked either way
    assert "incident_history/late.md: date must be before the pack's t0" in problems
    assert any(p.startswith("incident_history/broken.md: must start") for p in problems)
    with pytest.raises(HistoryError, match="broken.md"):
        load_history(pack)


def test_packs_without_history(tmp_path):
    pack = _copy(tmp_path)
    shutil.rmtree(pack / "incident_history")
    assert load_history(pack) == []
    assert validate_pack(pack) == []


def test_non_markdown_files_are_ignored(tmp_path):
    pack = _copy(tmp_path)
    _entry(pack, "notes.txt", "not an entry")
    assert validate_pack(pack) == []
    assert len(load_history(pack)) == 2


# -- the tool ----------------------------------------------------------------------------

pytest.importorskip("duckdb")
pytest.importorskip("pyarrow")

from replay_bench.agent_tools import IncidentWorld, ToolError
from replay_bench.latency import LatencyModel
from replay_bench.pack import Pack, load_pack_for_agent


def _world(pack_path: Path = EXAMPLE, offset: float | None = None) -> IncidentWorld:
    return IncidentWorld.open(
        load_pack_for_agent(pack_path), start_offset_minutes=offset, latency=LatencyModel.off()
    )


def test_keyword_search_ranks_by_score():
    with _world() as w:
        r = w.search_past_incidents("inventory timeouts deploy")
    assert r["call_id"] == "call-0001"
    assert r["count"] == r["total_matches"] == 1
    hit = r["incidents"][0]
    assert hit["id"] == "2025-03-11-inventory-timeouts"
    assert hit["date"] == "2025-03-11T10:05:00Z"
    assert hit["services"] == ["inventory-api", "orders-db"]
    assert hit["severity"] == "sev3"
    assert "reverted the deploy" in hit["content"]
    assert hit["truncated"] is False


def test_service_filter_newest_first():
    with _world() as w:
        assert [i["id"] for i in w.search_past_incidents(service="search-index")["incidents"]] == [
            "2025-06-02-search-index-lag"
        ]
        both = w.search_past_incidents("synthetic")["incidents"]  # equal scores: newest first
        assert [i["id"] for i in both] == [
            "2025-06-02-search-index-lag",
            "2025-03-11-inventory-timeouts",
        ]
        assert w.search_past_incidents("synthetic", service="orders-db")["count"] == 1
        assert w.search_past_incidents("zebra")["count"] == 0
        assert w.search_past_incidents(service="checkout-api")["count"] == 0


def test_limit(tmp_path):
    pack = _copy(tmp_path)
    for i in range(15):
        _entry(
            pack, f"e{i:02d}.md", f"---\ndate: '2025-01-{i + 1:02d}T00:00:00Z'\ntitle: blip\n---\n"
        )
    with _world(pack) as w:
        assert w.search_past_incidents("blip", limit=3)["count"] == 3
        r = w.search_past_incidents("blip", limit=50)
        assert (r["count"], r["total_matches"]) == (10, 15)


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({}, "give a query, a service, or both"),
        ({"query": "?!"}, "at least one word"),
        ({"query": "x y", "limit": 0}, "positive integer"),
        ({"query": "xy", "limit": True}, "positive integer"),
    ],
)
def test_bad_arguments(kwargs, message):
    with _world() as w, pytest.raises(ToolError, match=message):
        w.search_past_incidents(**kwargs)


def test_clock_gate(tmp_path):
    """An entry dated after now is invisible. Validation forbids dates at or after t0, so
    build the pack object directly to exercise the gate itself (invariant 2)."""
    pack = _copy(tmp_path)
    _entry(pack, "future.md", "---\ndate: '2025-07-14T16:00:00Z'\ntitle: future blip\n---\n")
    base = load_pack_for_agent(EXAMPLE)
    unchecked = Pack(pack, base.manifest, base.alert, base.changes, base.topology)
    world = IncidentWorld.open(unchecked, latency=LatencyModel.off())
    with world:
        assert world.search_past_incidents("blip")["count"] == 0
        world.clock.advance(18 * 60)
        assert world.search_past_incidents("blip")["count"] == 1


def test_history_does_not_quote_truth():
    truth = load_truth(EXAMPLE)
    text = " ".join(f"{e.title} {e.body}" for e in load_history(EXAMPLE)).lower()
    for rc in truth.root_causes:
        assert rc.failure_mode.lower() not in text
        for phrase in rc.accepted_phrasings:
            assert phrase.lower() not in text

"""IRB-510: the novelty tag checked against incident_history/, mechanism first."""

import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from replay_bench.cli import main
from replay_bench.history import HistoryError, PastIncident, parse_entry
from replay_bench.novelty import check_pack, compare
from replay_bench.pack import RootCause, Truth

PACKS = Path(__file__).parent.parent / "packs"
EXAMPLES = sorted(p for p in PACKS.iterdir() if (p / "manifest.yaml").is_file())


def _truth(*causes: RootCause) -> Truth:
    return Truth(list(causes), [], [], [], [])


def _past(id_: str, services: list[str], failure_mode: str | None = None) -> PastIncident:
    return PastIncident(
        id=id_,
        date=datetime(2025, 1, 1, tzinfo=timezone.utc),
        title=id_,
        body="",
        services=services,
        failure_mode=failure_mode,
    )


POOL = RootCause("checkout-api", "connection pool exhaustion", None, ["pool size reduced"])


def test_same_mechanism_on_another_service_is_seen_before():
    tag, matches = compare(
        _truth(POOL), [_past("a", ["inventory-api"], "DB connection pool exhausted")]
    )
    assert tag == "seen-before"
    assert matches[0].shared_keywords == ("connection", "pool")
    assert not matches[0].same_component


def test_same_component_other_mechanism_is_variant():
    tag, matches = compare(_truth(POOL), [_past("a", ["checkout-api"], "certificate expired")])
    assert tag == "variant"
    assert matches[0].same_component and not matches[0].shared_keywords


def test_no_overlap_is_novel():
    tag, matches = compare(_truth(POOL), [_past("a", ["search-api"], "index rebuild lag")])
    assert (tag, matches) == ("novel", [])
    assert compare(_truth(POOL), []) == ("novel", [])


def test_one_shared_word_is_not_the_same_mechanism():
    tag, matches = compare(_truth(POOL), [_past("a", ["search-api"], "thread pool tuning")])
    assert tag == "novel"
    assert matches[0].shared_keywords == ("pool",)  # shown as evidence, but below the bar


def test_entry_without_failure_mode_compares_services_only():
    tag, _ = compare(_truth(POOL), [_past("a", ["checkout-api"])])
    assert tag == "variant"
    tag, matches = compare(_truth(POOL), [_past("a", ["inventory-api"])])
    assert (tag, matches) == ("novel", [])


def test_component_words_do_not_count_as_mechanism():
    rc = RootCause("checkout-api", "checkout timeouts", None, [])
    tag, _ = compare(_truth(rc), [_past("a", ["web"], "checkout outage")])
    assert tag == "novel"  # "checkout" is the component's own word


def test_most_familiar_cause_wins():
    other = RootCause("orders-db", "disk full", None, [])
    history = [
        _past("a", ["orders-db"], "replica lag"),
        _past("b", ["x"], "pool exhaustion connection"),
    ]
    assert compare(_truth(other), history)[0] == "variant"
    assert compare(_truth(other, POOL), history)[0] == "seen-before"


def test_matches_are_in_truth_then_history_order():
    other = RootCause("orders-db", "disk full", None, [])
    history = [_past("b", ["orders-db", "checkout-api"]), _past("a", ["checkout-api"])]
    _, matches = compare(_truth(POOL, other), history)
    assert [(m.component, m.entry) for m in matches] == [
        ("checkout-api", "b"),
        ("checkout-api", "a"),
        ("orders-db", "b"),
    ]


# -- history front matter ----------------------------------------------------------------


def test_history_failure_mode_is_parsed_and_checked():
    text = (
        '---\ndate: "2025-01-02T03:04:05Z"\ntitle: T\nfailure_mode: " pool exhaustion "\n---\nB\n'
    )
    assert parse_entry("a.md", text).failure_mode == "pool exhaustion"
    with pytest.raises(HistoryError, match="failure_mode"):
        parse_entry("a.md", text.replace('" pool exhaustion "', '""'))
    with pytest.raises(HistoryError, match="failure_mode"):
        parse_entry("a.md", text.replace('" pool exhaustion "', "[1, 2]"))


def test_search_past_incidents_does_not_return_failure_mode():
    pytest.importorskip("duckdb")
    from replay_bench.agent_tools import IncidentWorld
    from replay_bench.latency import LatencyModel
    from replay_bench.pack import load_pack_for_agent

    world = IncidentWorld.open(
        load_pack_for_agent(PACKS / "example-checkout-latency"), latency=LatencyModel.off()
    )
    with world as w:
        incidents = w.search_past_incidents("synthetic")["incidents"]
    assert incidents and all("failure_mode" not in i for i in incidents)


# -- packs -------------------------------------------------------------------------------


@pytest.mark.parametrize("pack", EXAMPLES, ids=lambda p: p.name)
def test_example_tags_match_their_history(pack):
    r = check_pack(pack)
    assert r.declared is not None and r.agrees, r.to_dict()
    assert r.entries_without_failure_mode == []
    assert r.warnings() == []  # synthetic packs are not public


def test_public_pack_without_tag_or_history_warns(tmp_path):
    pack = shutil.copytree(PACKS / "example-checkout-latency", tmp_path / "p")
    m = yaml.safe_load((pack / "manifest.yaml").read_text())
    m["source"] = "https://example.com/postmortem"
    del m["novelty"]
    (pack / "manifest.yaml").write_text(yaml.safe_dump(m))
    shutil.rmtree(pack / "incident_history")
    r = check_pack(pack)
    assert r.public and r.suggested == "novel"
    assert r.warnings() == [
        "public pack has no novelty tag in manifest.yaml",
        "public pack has no incident_history/ entries",
    ]


def test_cli_novelty_text_and_json(capsys):
    paths = [str(p) for p in EXAMPLES]
    assert main(["pack", "novelty", *paths]) == 0
    out = capsys.readouterr().out
    assert "example-checkout-latency: declared seen-before, suggested seen-before (agrees)" in out
    assert "2025-03-11-inventory-timeouts: failure mode words: database, waiting" in out
    assert f"novel (declared): 1 of {len(paths)} packs" in out
    assert main(["pack", "novelty", "--json", paths[0]]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data[0]["pack"] == EXAMPLES[0].name and data[0]["agrees"] is True


def test_cli_validate_notes_a_disagreeing_tag(tmp_path, capsys):
    pack = shutil.copytree(
        PACKS / "example-checkout-latency", tmp_path / "example-checkout-latency"
    )
    m = (pack / "manifest.yaml").read_text().replace("novelty: seen-before", "novelty: novel")
    (pack / "manifest.yaml").write_text(m)
    assert main(["pack", "validate", str(pack)]) == 0
    out = capsys.readouterr().out
    assert "NOTE  novelty is novel, history suggests seen-before" in out


def test_cli_novelty_rejects_an_invalid_pack(tmp_path, capsys):
    assert main(["pack", "novelty", str(tmp_path)]) == 1
    assert "not a valid pack" in capsys.readouterr().out


def test_agent_server_never_loads_the_novelty_module():
    """It reads truth.yaml, so it must stay out of the agent-facing process (invariant 1)."""
    code = "import sys, replay_bench.mcp_server, replay_bench.agent_tools; print('replay_bench.novelty' in sys.modules)"
    pytest.importorskip("mcp")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"

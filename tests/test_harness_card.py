"""IRB-306: the harness card written with every run."""

import shutil
from pathlib import Path

import pytest
import yaml

pytest.importorskip("duckdb")
pytest.importorskip("mcp")

from replay_bench import __version__
from replay_bench.adapters import AgentAdapter, AgentResult
from replay_bench.agent_tools import TOOL_NAMES
from replay_bench.harness_card import pack_fingerprint, tools_fingerprint
from replay_bench.runs import RunSettings, run_batch

EXAMPLE = Path(__file__).parent.parent / "packs" / "example-checkout-latency"


class Idle(AgentAdapter):
    name = "idle"
    version = "3"

    def describe(self):
        return {**super().describe(), "model": "m-1", "temperature": 0.2, "prompt_sha256": "ab"}

    async def investigate(self, task, endpoint):
        return AgentResult(status="gave_up")


def _cards(tmp_path, runs=2, config=None, pack=EXAMPLE):
    settings = RunSettings.from_config(config)
    _, records = run_batch(pack, "idle", runs, settings, tmp_path, factory=lambda s: Idle())
    return [yaml.safe_load((r.folder / "harness-card.yaml").read_text()) for r in records]


def test_card_records_agent_tools_limits_and_versions(tmp_path):
    config = {
        "limits": {"max_tool_calls": 40, "wall_seconds": 300},
        "pricing": {"models": {"m-1": {"input_per_mtok": 1, "output_per_mtok": 2}}},
        "approvals": {"default": "denied"},
        "latency": {"scale": 0.5},
    }
    (card,) = _cards(tmp_path, runs=1, config=config)
    assert card["agent"] == {
        "name": "idle",
        "version": "3",
        "api": "0",
        "model": "m-1",
        "temperature": 0.2,
        "prompt_sha256": "ab",
    }
    assert sorted(card["tools"]["names"]) == sorted(TOOL_NAMES)
    assert len(card["tools"]["sha256"]) == 64
    assert card["limits"] == {"wall_seconds": 300, "max_tool_calls": 40, "max_sim_minutes": None}
    assert card["harness"]["version"] == __version__
    assert card["pack"]["id"] == "example-checkout-latency"
    assert card["approvals"]["default"] == "denied"
    assert card["latency"]["scale"] == 0.5
    assert card["pricing"]["m-1"]["output_per_mtok"] == 2


def test_cards_differ_only_in_run_and_seed(tmp_path):
    a, b = _cards(tmp_path, runs=2, config={"seed": 10, "latency": {"jitter": 0.1}})
    assert (a["run"], a["seed"], b["run"], b["seed"]) == (1, 10, 2, 11)
    assert a["latency"]["seed"] == 10 and b["latency"]["seed"] == 11
    strip = ("run", "seed", "latency")
    assert {k: v for k, v in a.items() if k not in strip} == {
        k: v for k, v in b.items() if k not in strip
    }


def test_card_holds_no_wall_time(tmp_path):
    (card,) = _cards(tmp_path, runs=1)
    text = yaml.safe_dump(card)
    assert "wall_time" not in text and "2026" not in text


def test_pack_fingerprint_ignores_truth_and_tracks_everything_else(tmp_path):
    pack = tmp_path / EXAMPLE.name
    shutil.copytree(EXAMPLE, pack)
    before = pack_fingerprint(pack)
    (pack / "truth.yaml").write_text((pack / "truth.yaml").read_text() + "\n# edit\n")
    assert pack_fingerprint(pack) == before
    (pack / "changes.json").write_text((pack / "changes.json").read_text() + " ")
    after = pack_fingerprint(pack)
    assert after["sha256"] != before["sha256"] and after["files"] == before["files"]


def test_tools_fingerprint_changes_with_a_description():
    tools = [{"name": "b", "description": "x", "input_schema": {}}, {"name": "a"}]
    fp = tools_fingerprint(tools)
    assert fp["names"] == ["a", "b"]
    changed = tools_fingerprint([{**tools[0], "description": "y"}, tools[1]])
    assert changed["sha256"] != fp["sha256"]
    assert tools_fingerprint(list(reversed(tools))) == fp

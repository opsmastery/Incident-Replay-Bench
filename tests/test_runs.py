"""IRB-305: bench run: k runs, fresh world per run, seeds, output layout."""

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("mcp")

from replay_bench import pack as pack_module
from replay_bench.adapters import AgentAdapter, AgentResult, Usage
from replay_bench.cli import main
from replay_bench.pack import load_pack_for_agent
from replay_bench.runs import (
    RunError,
    RunSettings,
    batch_folder,
    resolve_agent,
    run_batch,
)
from replay_bench.transcript import deterministic_view, load_transcript

EXAMPLE = Path(__file__).parent.parent / "packs" / "example-checkout-latency"

DIAGNOSIS = {
    "summary": "orders-db connections exhausted",
    "root_causes": [{"component": "orders-db", "failure_mode": "pool full", "confidence": 0.6}],
}


class Probe(AgentAdapter):
    """Two queries, then a diagnosis citing the first."""

    name = "probe"

    def __init__(self, submit=True, model="m"):
        self.submit, self.model = submit, model

    async def investigate(self, task, endpoint):
        async with endpoint.client() as client:
            r = await client.call_tool("list_changes", {})
            await client.call_tool("search_logs", {"query": '{service="checkout-api"}'})
            if self.submit:
                cid = r.structured_content["call_id"]
                d = {**DIAGNOSIS, "evidence": [{"claim": "changes", "tool_call_ids": [cid]}]}
                await client.call_tool("submit_diagnosis", d)
        return AgentResult(usage=[Usage(model=self.model, input_tokens=1000, output_tokens=10)])


def _factory(settings):
    return Probe(**settings)


def _batch(tmp_path, runs=2, config=None, **kw):
    settings = RunSettings.from_config(config, **kw)
    return run_batch(EXAMPLE, "probe", runs, settings, tmp_path, factory=_factory)


def test_batch_writes_one_folder_per_run(tmp_path):
    folder, records = _batch(tmp_path, runs=2)
    assert [r.folder.name for r in records] == ["run-01", "run-02"]
    assert folder.parent == tmp_path and folder.name.startswith("example-checkout-latency__probe__")
    for r in records:
        assert r.outcome.reason == "diagnosis_submitted"
        assert {p.name for p in r.folder.iterdir()} == {
            "harness-card.yaml",
            "transcript.jsonl",
            "diagnosis.json",
            "outcome.json",
        }
        diagnosis = json.loads((r.folder / "diagnosis.json").read_text())
        assert diagnosis["root_causes"][0]["component"] == "orders-db"
        outcome = json.loads((r.folder / "outcome.json").read_text())
        assert outcome["reason"] == "diagnosis_submitted" and outcome["seed"] == r.seed
        assert load_transcript(r.folder / "transcript.jsonl")[-1]["type"] == "run_end"


def test_run_i_uses_seed_plus_i_minus_one(tmp_path):
    _, records = _batch(tmp_path, runs=3, config={"seed": 7})
    assert [r.seed for r in records] == [7, 8, 9]
    _, records = _batch(tmp_path, runs=1, config={"seed": 7}, seed=40)
    assert records[0].seed == 40  # the CLI flag wins over the config


def test_every_run_starts_fresh(tmp_path):
    _, records = _batch(tmp_path, runs=2)
    first = [load_transcript(r.folder / "transcript.jsonl") for r in records]
    for entries in first:
        calls = [e for e in entries if e["type"] == "tool_call"]
        assert calls[0]["call_id"] == "call-0001"
        assert entries[0]["start"] == entries[0]["t0"]  # clock back at the pack's start


def test_same_seed_same_transcript(tmp_path):
    config = {"latency": {"jitter": 0.3}, "seed": 3}
    _, a = _batch(tmp_path / "a", runs=1, config=config)
    _, b = _batch(tmp_path / "b", runs=1, config=config)
    _, c = _batch(tmp_path / "c", runs=1, config={**config, "seed": 4})
    view = [
        deterministic_view(load_transcript(r[0].folder / "transcript.jsonl")) for r in (a, b, c)
    ]
    assert view[0] == view[1]
    assert view[0] != view[2]  # jitter differs with the seed


def test_cost_comes_from_config_prices(tmp_path):
    config = {"pricing": {"models": {"m": {"input_per_mtok": 3, "output_per_mtok": 15}}}}
    _, records = _batch(tmp_path, runs=1, config=config)
    assert records[0].outcome.cost_usd == pytest.approx(0.00315)


def test_limits_from_config_reach_the_runner(tmp_path):
    _, records = _batch(tmp_path, runs=1, config={"limits": {"max_tool_calls": 1}})
    outcome = records[0].outcome
    # the budget closes investigation after one call; submit_diagnosis is still accepted
    assert outcome.reason == "diagnosis_submitted"
    entries = load_transcript(records[0].folder / "transcript.jsonl")
    errors = [e for e in entries if e["type"] == "tool_call" and e["error"]]
    assert errors and "tool call budget" in errors[0]["error"]


def test_no_diagnosis_writes_no_diagnosis_file(tmp_path):
    settings = RunSettings.from_config({"agent": {"submit": False}})
    _, records = run_batch(EXAMPLE, "probe", 1, settings, tmp_path, factory=_factory)
    assert records[0].outcome.reason == "stopped"
    assert not (records[0].folder / "diagnosis.json").exists()


def test_run_never_reads_truth(tmp_path, monkeypatch):
    real = pack_module._read_yaml

    def guarded(path):
        assert Path(path).name != "truth.yaml", "bench run read truth.yaml"
        return real(path)

    monkeypatch.setattr(pack_module, "_read_yaml", guarded)
    _, records = _batch(tmp_path, runs=1)
    assert records[0].outcome.reason == "diagnosis_submitted"


# -- settings ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("config", "message"),
    [
        ({"nope": 1}, "unknown run config sections"),
        ({"seed": "x"}, "seed must be an integer"),
        ({"latency": {"seed": 1}}, "top-level seed"),
        ({"limits": {"max_tool_calls": 0}}, "max_tool_calls"),
        ({"approvals": {"default": "maybe"}}, "approvals.default"),
        ({"agent": [1]}, "agent must be a mapping"),
    ],
)
def test_bad_settings_are_rejected(config, message):
    with pytest.raises(RunError, match=message):
        RunSettings.from_config(config)


def test_runs_must_be_positive(tmp_path):
    with pytest.raises(RunError, match="runs must be"):
        run_batch(EXAMPLE, "probe", 0, RunSettings(), tmp_path, factory=_factory)


# -- agents -----------------------------------------------------------------------------


def test_unknown_agent_is_an_error():
    with pytest.raises(RunError, match="unknown agent"):
        resolve_agent("holmes")


def test_agent_class_must_be_an_adapter():
    with pytest.raises(RunError, match="not an AgentAdapter"):
        resolve_agent("replay_bench.runs:RunSettings")


def test_agent_import_errors_are_reported():
    with pytest.raises(RunError, match="has no"):
        resolve_agent("replay_bench.runs:Nope")
    with pytest.raises(RunError, match="missing package"):
        resolve_agent("no_such_module_xyz:Thing")


def test_claude_agent_builds_from_the_agent_section():
    pytest.importorskip("anthropic")
    factory = resolve_agent("claude")
    adapter = factory({"effort": "low", "max_turns": 5})
    assert adapter.config.effort == "low" and adapter.config.max_turns == 5
    with pytest.raises(RunError, match="bad settings"):
        factory({"temperature": 0})


def test_batch_folder_never_reuses_a_name(tmp_path):
    pack = load_pack_for_agent(EXAMPLE)
    now = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    first = batch_folder(tmp_path, pack, "a/b c", now)
    first.mkdir()
    second = batch_folder(tmp_path, pack, "a/b c", now)
    assert first.name == "example-checkout-latency__a-b-c__20260102T030405Z"
    assert second.name == first.name + "-2"


# -- CLI --------------------------------------------------------------------------------

ADAPTER_MODULE = """
from replay_bench.adapters import AgentAdapter, AgentResult


class Quiet(AgentAdapter):
    name = "quiet"

    def __init__(self, answer=True):
        self.answer = answer

    async def investigate(self, task, endpoint):
        diagnosis = {
            "summary": "s",
            "root_causes": [{"component": "orders-db", "failure_mode": "f", "confidence": 0.5}],
        }
        return AgentResult(diagnosis=diagnosis if self.answer else None)
"""


def test_cli_runs_a_module_adapter(tmp_path, monkeypatch, capsys):
    (tmp_path / "irb305_quiet.py").write_text(ADAPTER_MODULE)
    monkeypatch.syspath_prepend(str(tmp_path))
    config = tmp_path / "run.yaml"
    config.write_text("seed: 5\nagent: {answer: true}\n")
    out = tmp_path / "runs"
    code = main(
        [
            "run",
            "--pack",
            str(EXAMPLE),
            "--agent",
            "irb305_quiet:Quiet",
            "--runs",
            "2",
            "--config",
            str(config),
            "--out",
            str(out),
        ]
    )
    text = capsys.readouterr().out
    assert code == 0, text
    assert "run 01  seed 5" in text and "run 02  seed 6" in text
    assert "2/2 runs ended with a diagnosis" in text
    (batch,) = out.iterdir()
    assert sorted(p.name for p in batch.iterdir()) == ["run-01", "run-02"]


def test_cli_reports_bad_agent(tmp_path, capsys):
    code = main(["run", "--pack", str(EXAMPLE), "--agent", "nobody", "--out", str(tmp_path)])
    assert code == 1 and "unknown agent" in capsys.readouterr().out

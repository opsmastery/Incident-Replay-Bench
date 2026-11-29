"""IRB-507: the free scripted example agent runs end to end through bench run."""

import json
import sys
from pathlib import Path

import pytest
import yaml

pytest.importorskip("duckdb")
pytest.importorskip("mcp")
pytest.importorskip("uvicorn")

from replay_bench.cli import main
from replay_bench.runs import RunSettings

ROOT = Path(__file__).parent.parent
CONFIG = ROOT / "examples" / "scripted-run.yaml"


def test_example_config_is_valid():
    data = yaml.safe_load(CONFIG.read_text())
    settings = RunSettings.from_config(data)
    assert data["agent"]["command"][:3] == ["python", "-m", "replay_bench.scripted_agent"]
    assert settings is not None


@pytest.mark.parametrize(
    "pack, correct", [("example-checkout-latency", True), ("example-belief-revision", False)]
)
def test_scripted_agent_runs_and_scores(tmp_path, capsys, pack, correct):
    data = yaml.safe_load(CONFIG.read_text())
    data["agent"]["command"][0] = sys.executable  # the test interpreter, not PATH's python
    config = tmp_path / "run.yaml"
    config.write_text(yaml.safe_dump(data))
    out = tmp_path / "runs"
    args = ["run", "--pack", str(ROOT / "packs" / pack), "--agent", "mcp-command"]
    assert main([*args, "--runs", "1", "--config", str(config), "--out", str(out)]) == 0
    assert "1/1 runs ended with a diagnosis" in capsys.readouterr().out
    batch = next(out.iterdir())
    outcome = json.loads((batch / "run-01" / "outcome.json").read_text())
    assert outcome["cost_usd"] == 0
    assert main(["score", str(batch), "--pack", str(ROOT / "packs" / pack)]) == 0
    checks = json.loads((batch / "checks.json").read_text())
    assert checks["runs"][0]["time_to_hypothesis"]["correct"] is correct

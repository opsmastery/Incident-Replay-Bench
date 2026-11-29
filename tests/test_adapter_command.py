"""IRB-304: the generic MCP-client adapter runs an agent subprocess against the run's tools."""

import asyncio
import json
import os
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("mcp")
pytest.importorskip("uvicorn")

from replay_bench.adapters import Limits, McpEndpoint, run_adapter
from replay_bench.adapters.command import CommandAdapter, CommandConfig
from replay_bench.adapters.runner import make_task
from replay_bench.agent_tools import IncidentWorld
from replay_bench.cli import main
from replay_bench.latency import LatencyModel
from replay_bench.mcp_server import build_server
from replay_bench.pack import load_pack_for_agent
from replay_bench.transcript import TranscriptRecorder

EXAMPLE = Path(__file__).parent.parent / "packs" / "example-checkout-latency"
DIAGNOSIS = {
    "summary": "pool too small",
    "root_causes": [{"component": "checkout-api", "failure_mode": "pool", "confidence": 0.8}],
}

# An agent that uses the MCP tools over HTTP, like a real one would.
MCP_AGENT = """
import asyncio, json, os, sys
import mcp

async def main():
    url = sys.argv[1]
    assert url == os.environ["IRB_MCP_URL"]
    page = open(os.environ["IRB_PROMPT_FILE"]).read()
    assert "checkout" in page.lower()
    async with mcp.Client(url) as client:
        await client.call_tool("list_changes", {})
        await client.call_tool("submit_diagnosis", json.load(open(sys.argv[2])))
    print("done: submitted")

asyncio.run(main())
"""

# An agent that answers through the output file instead.
FILE_AGENT = """
import json, os, sys
env = {k: os.environ.get(k) for k in ("IRB_TEST_SECRET", "IRB_TEST_PASSED")}
json.dump(
    {
        "diagnosis": json.load(open(sys.argv[2])),
        "final_text": json.dumps(env),
        "usage": [{"model": "m1", "input_tokens": 1000, "output_tokens": 10}],
    },
    open(sys.argv[1], "w"),
)
"""

SLEEPER = """
import os, sys, time
open(sys.argv[1], "w").write(str(os.getpid()))
time.sleep(60)
"""

FAILER = """
import sys
print("model API unreachable", file=sys.stderr)
sys.exit(3)
"""


def _diag(tmp_path):
    path = tmp_path / "diagnosis.json"
    path.write_text(json.dumps(DIAGNOSIS))  # braces in argv would read as placeholders
    return str(path)


def _script(tmp_path, name, body):
    path = tmp_path / f"{name}.py"
    path.write_text(body)
    return str(path)


def _run(config, limits=None, prices=None):
    async def go():
        pack = load_pack_for_agent(EXAMPLE)
        with IncidentWorld.open(pack, latency=LatencyModel.off()) as world:
            rec = TranscriptRecorder().attach(world)
            endpoint = McpEndpoint(server=build_server(world))
            task = make_task(world, "run-1", limits or Limits(wall_seconds=60))
            adapter = CommandAdapter(config)
            out = await run_adapter(adapter, world, endpoint, task, rec, prices)
            return out, rec

    return asyncio.run(go())


def test_agent_uses_the_tools_over_http(tmp_path):
    script = _script(tmp_path, "mcp_agent", MCP_AGENT)
    config = CommandConfig(command=(sys.executable, script, "{mcp_url}", _diag(tmp_path)))
    out, rec = _run(config)
    assert out.reason == "diagnosis_submitted" and out.diagnosis_source == "tool", out.detail
    tools = [e["tool"] for e in rec.entries if e["type"] == "tool_call"]
    assert tools == ["list_changes", "submit_diagnosis"]
    assert "done: submitted" in out.final_text


def test_answer_file_with_usage_and_a_clean_environment(tmp_path, monkeypatch):
    from replay_bench.adapters import Prices

    monkeypatch.setenv("IRB_TEST_SECRET", "do-not-leak")
    monkeypatch.setenv("IRB_TEST_PASSED", "ok")
    script = _script(tmp_path, "file_agent", FILE_AGENT)
    config = CommandConfig(
        command=(sys.executable, script, "{output_file}", _diag(tmp_path)),
        pass_env=("IRB_TEST_PASSED",),
    )
    prices = Prices.from_config({"models": {"m1": {"input_per_mtok": 3, "output_per_mtok": 15}}})
    out, _ = _run(config, prices=prices)
    assert out.reason == "diagnosis_submitted" and out.diagnosis_source == "adapter"
    assert json.loads(out.final_text) == {"IRB_TEST_SECRET": None, "IRB_TEST_PASSED": "ok"}
    assert out.usage.input_tokens == 1000 and out.cost_usd == pytest.approx(0.00315)


def test_timeout_kills_the_agent(tmp_path):
    script = _script(tmp_path, "sleeper", SLEEPER)
    pid_file = tmp_path / "pid"
    config = CommandConfig(command=(sys.executable, script, str(pid_file)), stop_grace_seconds=1)
    out, _ = _run(config, Limits(wall_seconds=3))
    assert out.reason == "timeout"
    pid = int(pid_file.read_text())
    deadline = time.time() + 5
    while time.time() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        pytest.fail("agent process still running after the timeout")


def test_failing_agent_is_an_agent_error(tmp_path):
    script = _script(tmp_path, "failer", FAILER)
    out, _ = _run(CommandConfig(command=(sys.executable, script)))
    assert out.reason == "agent_error"
    assert "code 3" in out.adapter_error and "model API unreachable" in out.adapter_error


def test_missing_command_is_an_agent_error():
    out, _ = _run(CommandConfig(command=("no-such-agent-binary-xyz",)))
    assert out.reason == "agent_error" and "not found" in out.adapter_error


def test_bad_answer_file_is_an_agent_error(tmp_path):
    script = _script(tmp_path, "bad", "import sys; open(sys.argv[1], 'w').write('[1]')")
    out, _ = _run(CommandConfig(command=(sys.executable, script, "{output_file}")))
    assert out.reason == "agent_error" and "JSON object" in out.adapter_error


@pytest.mark.parametrize(
    "config, message",
    [
        ({}, "command is required"),
        ({"command": "agent --x"}, "must be a list"),
        ({"command": []}, "non-empty"),
        ({"command": ["a", "{nope}"]}, "unknown placeholder"),
        ({"command": ["a"], "colour": 1}, "unknown keys"),
        ({"command": ["a"], "describe": []}, "mapping"),
    ],
)
def test_config_validation(config, message):
    with pytest.raises(ValueError, match=message):
        CommandConfig.from_config(config)


def test_describe_records_the_command_but_no_secrets(monkeypatch):
    monkeypatch.setenv("MY_KEY", "s3cret")
    config = CommandConfig.from_config(
        {"command": ["agent", "{mcp_url}"], "pass_env": ["MY_KEY"], "describe": {"model": "x"}}
    )
    card = CommandAdapter(config).describe()
    assert card["command"] == ["agent", "{mcp_url}"] and card["pass_env"] == ["MY_KEY"]
    assert card["model"] == "x" and "s3cret" not in json.dumps(card)


def test_bench_run_with_the_builtin_name(tmp_path, capsys):
    script = _script(tmp_path, "mcp_agent", MCP_AGENT)
    config = tmp_path / "run.yaml"
    command = [sys.executable, script, "{mcp_url}", _diag(tmp_path)]
    config.write_text(json.dumps({"agent": {"command": command}}))  # JSON is YAML
    out = tmp_path / "runs"
    args = ["run", "--pack", str(EXAMPLE), "--agent", "mcp-command", "--runs", "1"]
    code = main([*args, "--config", str(config), "--out", str(out)])
    text = capsys.readouterr().out
    assert code == 0 and "1/1 runs ended with a diagnosis" in text, text

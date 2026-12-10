"""IRB-311b: the OpenHands baseline runs an SDK agent with only the run's MCP tools."""

import ast
import asyncio
import json
import os
import stat
import subprocess
import sys
import types
from pathlib import Path

import pytest

from replay_bench.adapters.claude_code import BASELINE_PROMPT
from replay_bench.adapters.openhands import (
    OPENHANDS_SDK_VERSION,
    PROMPT_SHA256,
    RUNNER,
    OpenHandsAdapter,
    OpenHandsConfig,
)
from replay_bench.runners import openhands_runner as runner

ROOT = Path(__file__).parent.parent
EXAMPLE = ROOT / "packs" / "example-checkout-latency"
DIAGNOSIS = {
    "summary": "pool too small",
    "root_causes": [{"component": "checkout-api", "failure_mode": "pool", "confidence": 0.8}],
}


# -- config and card ---------------------------------------------------------------------


def test_config_requires_python_and_model_and_blocks_tracing_env():
    with pytest.raises(ValueError, match=r"agent\.python is required"):
        OpenHandsConfig.from_config({"model": "m"})
    with pytest.raises(ValueError, match=r"agent\.model is required"):
        OpenHandsConfig.from_config({"python": "py"})
    with pytest.raises(ValueError, match="unknown keys"):
        OpenHandsConfig.from_config({"python": "py", "model": "m", "tools": []})
    with pytest.raises(ValueError, match="max_iterations"):
        OpenHandsConfig.from_config({"python": "py", "model": "m", "max_iterations": 0})
    with pytest.raises(ValueError, match="can't include"):
        OpenHandsConfig.from_config({"python": "py", "model": "m", "pass_env": ["OTEL_ENDPOINT"]})
    for bad in (0, -1, "2", True):
        with pytest.raises(ValueError, match="max_budget_usd"):
            OpenHandsConfig.from_config({"python": "py", "model": "m", "max_budget_usd": bad})
    with pytest.raises(ValueError, match="api_key_env"):
        OpenHandsConfig.from_config({"python": "py", "model": "m", "api_key_env": "K"})


def test_card_records_version_prompt_and_runner_hash_but_no_local_path():
    card = OpenHandsAdapter(
        OpenHandsConfig(python="py", model="anthropic/x", pass_env=("K",), api_key_env="K")
    ).describe()
    assert card["agent_name"] == "OpenHands" and card["agent_version"] == OPENHANDS_SDK_VERSION
    assert card["model"] == "anthropic/x" and card["max_iterations"] == 40
    assert card["max_budget_usd"] is None
    assert card["prompt_sha256"] == PROMPT_SHA256 and card["built_in_tools"] == ["finish"]
    assert len(card["runner_sha256"]) == 64
    command = json.dumps(card["command"])
    assert "openhands_runner.py" in command and str(RUNNER.parent) not in command


def test_runs_through_bench_run_and_registry():
    from replay_bench.registry import DEFAULT_REGISTRY, load_registry
    from replay_bench.runs import resolve_agent

    adapter = resolve_agent("openhands")({"python": "py", "model": "anthropic/x"})
    assert isinstance(adapter, OpenHandsAdapter)
    entry = load_registry(ROOT / DEFAULT_REGISTRY).get("openhands")
    assert entry is not None and entry.adapter == "openhands"
    assert entry.version == OPENHANDS_SDK_VERSION


def test_runner_ships_in_the_package_and_imports_nothing_from_the_harness():
    assert RUNNER.is_file()
    tree = ast.parse(RUNNER.read_text())
    mods = {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)} | {
        a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names
    }
    assert not any(m.startswith("replay_bench") for m in mods), mods


# -- the runner, with the SDK stubbed out ------------------------------------------------


class _Tokens:
    def __init__(self, prompt, completion, read=0, write=0):
        self.prompt_tokens, self.completion_tokens = prompt, completion
        self.cache_read_tokens, self.cache_write_tokens = read, write
        self.model = ""


class _Metrics:
    def __init__(self, name, tokens, cost):
        self.model_name, self.accumulated_token_usage, self.accumulated_cost = name, tokens, cost


def test_runner_usage_moves_cache_out_of_input_and_sorts():
    stats = {
        "z": _Metrics("anthropic/b", _Tokens(100, 10), 0.0),
        "agent": _Metrics("anthropic/a", _Tokens(5000, 400, read=3000, write=500), 0.02),
        "idle": _Metrics("anthropic/c", _Tokens(0, 0), 0.0),
    }
    conv = types.SimpleNamespace(conversation_stats=types.SimpleNamespace(usage_to_metrics=stats))
    a, b = runner.usage(conv)
    assert a == {
        "model": "anthropic/a",
        "input_tokens": 1500,
        "output_tokens": 400,
        "cache_read_tokens": 3000,
        "cache_write_tokens": 500,
        "cost_usd": 0.02,
    }
    assert b["model"] == "anthropic/b" and b["cost_usd"] is None


@pytest.fixture
def fake_sdk(monkeypatch):
    """Just enough of openhands.sdk for final_text()."""

    class ActionEvent:
        def __init__(self, action):
            self.action = action

    class MessageEvent:
        def __init__(self, text, source="agent"):
            self.source = source
            self.llm_message = types.SimpleNamespace(content=[types.SimpleNamespace(text=text)])

    class FinishAction:
        def __init__(self, message):
            self.message = message

    event = types.ModuleType("openhands.sdk.event")
    event.ActionEvent, event.MessageEvent = ActionEvent, MessageEvent
    builtins = types.ModuleType("openhands.sdk.tool.builtins")
    builtins.FinishAction = FinishAction
    for name, mod in {
        "openhands": types.ModuleType("openhands"),
        "openhands.sdk": types.ModuleType("openhands.sdk"),
        "openhands.sdk.tool": types.ModuleType("openhands.sdk.tool"),
        "openhands.sdk.event": event,
        "openhands.sdk.tool.builtins": builtins,
    }.items():
        monkeypatch.setitem(sys.modules, name, mod)
    return types.SimpleNamespace(
        ActionEvent=ActionEvent, MessageEvent=MessageEvent, FinishAction=FinishAction
    )


def test_runner_final_text_prefers_the_last_finish_message(fake_sdk):
    events = [
        fake_sdk.MessageEvent("the page", source="user"),
        fake_sdk.MessageEvent("thinking out loud"),
        fake_sdk.ActionEvent(fake_sdk.FinishAction("Pool exhausted on checkout-api.")),
    ]
    conv = types.SimpleNamespace(state=types.SimpleNamespace(events=events))
    assert runner.final_text(conv) == "Pool exhausted on checkout-api."
    conv.state.events = events[:2]
    assert runner.final_text(conv) == "thinking out loud"


def test_runner_stop_code_is_the_last_error_event():
    class ConversationErrorEvent:
        def __init__(self, code):
            self.code = code

    events = [ConversationErrorEvent("Other"), object(), ConversationErrorEvent("MaxBudgetReached")]
    conv = types.SimpleNamespace(state=types.SimpleNamespace(events=events))
    assert runner.stop_code(conv) == "MaxBudgetReached"
    conv.state.events = [object()]
    assert runner.stop_code(conv) is None


def _main(monkeypatch, tmp_path, names, allowed, extra=()):
    sent = []
    conv = types.SimpleNamespace(
        send_message=sent.append,
        run=lambda: None,
        state=types.SimpleNamespace(execution_status=types.SimpleNamespace(value="finished")),
    )
    monkeypatch.setattr(runner, "build", lambda args, workspace: conv)
    monkeypatch.setattr(runner, "tool_names", lambda c: sorted(names))
    monkeypatch.setattr(runner, "final_text", lambda c: "done")
    monkeypatch.setattr(runner, "usage", lambda c: [])
    monkeypatch.setattr(runner, "stop_code", lambda c: None)
    (tmp_path / "page.md").write_text("PAGE")
    (tmp_path / "tools.json").write_text(json.dumps(allowed))
    monkeypatch.setenv("IRB_PROMPT_FILE", str(tmp_path / "page.md"))
    monkeypatch.setenv("IRB_OUTPUT_FILE", str(tmp_path / "answer.json"))
    monkeypatch.chdir(tmp_path)
    args = ["--model", "m", "--allowed-tools-file", str(tmp_path / "tools.json"), *extra]
    return runner.main(args), sent


def test_runner_runs_with_only_the_server_tools_and_finish(monkeypatch, tmp_path):
    code, sent = _main(monkeypatch, tmp_path, ["finish", "list_changes"], ["list_changes"])
    assert code == 0 and sent == ["PAGE"]
    answer = json.loads((tmp_path / "answer.json").read_text())
    assert answer == {
        "final_text": "done",
        "usage": [],
        "meta": {"openhands_status": "finished", "stop_code": None, "tools": 2},
    }


def test_runner_refuses_a_budget_it_cant_price(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(runner, "priced", lambda model: False)
    code, sent = _main(
        monkeypatch,
        tmp_path,
        ["finish", "list_changes"],
        ["list_changes"],
        ["--max-budget-usd", "2"],
    )
    assert code == 3 and sent == []
    assert "no LiteLLM price" in capsys.readouterr().err
    monkeypatch.setattr(runner, "priced", lambda model: True)
    code, sent = _main(
        monkeypatch,
        tmp_path,
        ["finish", "list_changes"],
        ["list_changes"],
        ["--max-budget-usd", "2"],
    )
    assert code == 0 and sent == ["PAGE"]


@pytest.mark.parametrize(
    "names",
    [
        ["finish", "list_changes", "terminal"],  # a host tool slipped in
        ["list_changes"],  # no way to finish
    ],
)
def test_runner_refuses_unexpected_tools(monkeypatch, tmp_path, capsys, names):
    code, sent = _main(monkeypatch, tmp_path, names, ["list_changes"])
    assert code == 3 and sent == []
    assert "refusing to run" in capsys.readouterr().err
    assert not (tmp_path / "answer.json").exists()


# -- the adapter end to end, with a stand-in interpreter ---------------------------------

# Stands in for the OpenHands Python: checks how it was called, then plays the agent on
# the run server and writes the runner's answer file.
FAKE_PYTHON = """
import asyncio, json, os, sys

args = sys.argv[1:]
assert args[0] == "-I", args
assert os.path.isabs(args[1]) and args[1].endswith("openhands_runner.py"), args[1]
def value(flag):
    return args[args.index(flag) + 1]
tools = json.load(open(value("--allowed-tools-file")))
report = {
    "home": os.environ["HOME"],
    "oh_dir": os.environ["OH_PERSISTENCE_DIR"],
    "cwd": os.getcwd(),
    "secret": os.environ.get("IRB_TEST_SECRET"),
    "otel": os.environ.get("OTEL_ENDPOINT"),
    "key": os.environ.get("FAKE_MODEL_KEY"),
    "model": value("--model"),
    "max_iterations": value("--max-iterations"),
    "api_key_env": value("--api-key-env"),
    "max_budget_usd": value("--max-budget-usd"),
    "instructions": open(value("--instructions-file")).read(),
    "tools": tools,
}
open(os.environ["FAKE_OH_REPORT"], "w").write(json.dumps(report))
if os.environ.get("FAKE_OH_REFUSE"):
    print("refusing to run: unexpected tools ['terminal']", file=sys.stderr)
    sys.exit(3)

async def main():
    import mcp
    async with mcp.Client(os.environ["IRB_MCP_URL"]) as client:
        await client.call_tool("list_changes", {})
        await client.call_tool("submit_diagnosis", json.load(open(os.environ["FAKE_OH_SUBMIT"])))

asyncio.run(main())
json.dump(
    {
        "final_text": "Pool exhausted on checkout-api.",
        "usage": [{"model": "anthropic/x", "input_tokens": 1500, "output_tokens": 400,
                   "cache_read_tokens": 3000, "cache_write_tokens": 500, "cost_usd": 0.02}],
        "meta": {"openhands_status": "finished", "tools": len(tools) + 1},
    },
    open(os.environ["IRB_OUTPUT_FILE"], "w"),
)
"""


@pytest.fixture
def fake_python(tmp_path):
    pytest.importorskip("duckdb")
    pytest.importorskip("mcp")
    pytest.importorskip("uvicorn")
    script = tmp_path / "fake_python.py"
    script.write_text(FAKE_PYTHON)
    exe = tmp_path / "python-openhands"
    exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    return exe


def _run(tmp_path, monkeypatch, exe, **env):
    from replay_bench.adapters import Limits, McpEndpoint, run_adapter
    from replay_bench.adapters.runner import make_task
    from replay_bench.agent_tools import IncidentWorld
    from replay_bench.latency import LatencyModel
    from replay_bench.mcp_server import build_server
    from replay_bench.pack import load_pack_for_agent
    from replay_bench.transcript import TranscriptRecorder

    report = tmp_path / "report.json"
    diag = tmp_path / "diagnosis.json"
    diag.write_text(json.dumps(DIAGNOSIS))
    monkeypatch.setenv("FAKE_OH_REPORT", str(report))
    monkeypatch.setenv("FAKE_OH_SUBMIT", str(diag))
    monkeypatch.setenv("IRB_TEST_SECRET", "do-not-leak")
    monkeypatch.setenv("OTEL_ENDPOINT", "http://collector.invalid")
    monkeypatch.setenv("FAKE_MODEL_KEY", "model-key")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    config = OpenHandsConfig(
        python=str(exe),
        model="anthropic/x",
        pass_env=("FAKE_MODEL_KEY", "FAKE_OH_REPORT", "FAKE_OH_SUBMIT", *env),
        api_key_env="FAKE_MODEL_KEY",
        max_iterations=12,
        max_budget_usd=1.5,
    )

    async def go():
        with IncidentWorld.open(load_pack_for_agent(EXAMPLE), latency=LatencyModel.off()) as w:
            rec = TranscriptRecorder().attach(w)
            endpoint = McpEndpoint(server=build_server(w))
            task = make_task(w, "run-1", Limits(wall_seconds=60))
            out = await run_adapter(OpenHandsAdapter(config), w, endpoint, task, rec, None)
            return out, rec

    out, rec = asyncio.run(go())
    assert report.is_file(), out.detail
    return out, rec, json.loads(report.read_text())


@pytest.mark.skipif(sys.platform == "win32", reason="shell-script stand-in for the interpreter")
def test_fake_openhands_investigates_and_submits(tmp_path, monkeypatch, fake_python):
    out, rec, seen = _run(tmp_path, monkeypatch, fake_python)
    assert out.reason == "diagnosis_submitted" and out.diagnosis_source == "tool", out.detail
    assert [e["tool"] for e in rec.entries if e["type"] == "tool_call"] == [
        "list_changes",
        "submit_diagnosis",
    ]
    assert out.final_text == "Pool exhausted on checkout-api."
    assert out.usage.input_tokens == 1500 and out.cost_usd == pytest.approx(0.02)
    # sealed and replay only: scratch HOME and OpenHands dir, no secrets, no tracing
    cwd = Path(seen["cwd"]).resolve()
    assert Path(seen["home"]).resolve().parent == cwd and str(cwd) not in os.environ["HOME"]
    assert Path(seen["oh_dir"]).resolve().parent == cwd
    assert seen["secret"] is None and seen["otel"] is None and seen["key"] == "model-key"
    assert seen["model"] == "anthropic/x" and seen["max_iterations"] == "12"
    assert seen["api_key_env"] == "FAKE_MODEL_KEY" and seen["max_budget_usd"] == "1.5"
    assert seen["instructions"] == BASELINE_PROMPT
    assert "submit_diagnosis" in seen["tools"] and "list_changes" in seen["tools"]


@pytest.mark.skipif(sys.platform == "win32", reason="shell-script stand-in for the interpreter")
def test_refusal_is_an_agent_error(tmp_path, monkeypatch, fake_python):
    out, _, _ = _run(tmp_path, monkeypatch, fake_python, FAKE_OH_REFUSE="1")
    assert out.reason == "agent_error"
    assert "refused to start" in out.detail and "terminal" in out.detail


# -- against the real SDK, when a Python with openhands-sdk is named ----------------------


@pytest.mark.skipif(
    not os.environ.get("IRB_TEST_OPENHANDS_PYTHON"),
    reason="set IRB_TEST_OPENHANDS_PYTHON to a Python with openhands-sdk installed",
)
def test_real_sdk_agent_has_only_finish_and_the_server_tools(tmp_path):
    """No model call: the runner builds the agent, connects to a served pack and lists
    the tools the agent would get."""
    pytest.importorskip("mcp")
    pytest.importorskip("uvicorn")
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    serve = subprocess.Popen(
        [sys.executable, "-m", "replay_bench", "serve", "--pack", str(EXAMPLE)]
        + ["--transport", "http", "--port", str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        for line in serve.stderr:
            if "Uvicorn running" in line:
                break
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path / "home"),
            "OH_PERSISTENCE_DIR": str(tmp_path / "oh"),
            "OPENHANDS_SUPPRESS_BANNER": "1",
            "IRB_MCP_URL": f"http://127.0.0.1:{port}/mcp",
        }
        out = subprocess.run(
            [os.environ["IRB_TEST_OPENHANDS_PYTHON"], "-I", str(RUNNER)]
            + ["--model", "anthropic/claude-sonnet-5-5", "--list-tools"],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=True,
        )
    finally:
        serve.terminate()
        serve.wait(timeout=10)
    names = json.loads(out.stdout.strip().splitlines()[-1])
    assert "finish" in names and "submit_diagnosis" in names and "list_changes" in names
    assert not {"terminal", "file_editor", "browser", "task_tracker", "think"} & set(names)
    # the budget check needs a LiteLLM price for the model
    priced = subprocess.run(
        [
            os.environ["IRB_TEST_OPENHANDS_PYTHON"],
            "-I",
            "-c",
            (
                f"import sys; sys.path.insert(0, {str(RUNNER.parent)!r}); "
                "import openhands_runner as r; "
                "print(r.priced('anthropic/claude-sonnet-5-5'), r.priced('anthropic/not-a-model'))"
            ),
        ],
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path / "home")},
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    assert priced.stdout.split()[-2:] == ["True", "False"]

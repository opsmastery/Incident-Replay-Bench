"""IRB-205: `bench serve` over stdio and streamable HTTP, as real subprocesses."""

import asyncio
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("pyarrow")
mcp = pytest.importorskip("mcp")

from replay_bench.cli import load_run_config, main, resolve_pack
from replay_bench.pack import PackError
from replay_bench.transcript import load_transcript

ROOT = Path(__file__).parent.parent
EXAMPLE = ROOT / "packs" / "example-checkout-latency"


def _serve_args(*extra: str) -> list[str]:
    return ["-m", "replay_bench", "serve", "--pack", str(EXAMPLE), *extra]


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    return env


# -- stdio -------------------------------------------------------------------------------


def test_stdio_end_to_end_with_transcript(tmp_path):
    transcript = tmp_path / "run.jsonl"
    params = mcp.StdioServerParameters(
        command=sys.executable,
        args=_serve_args("--transcript", str(transcript)),
        env=_env(),
        cwd=str(ROOT),
    )

    async def main_():
        async with mcp.Client(params) as client:
            tools = await client.list_tools()
            alerts = await client.call_tool("get_current_alerts", {})
            q = await client.call_tool("query_metrics", {"query": "db_pool_wait_seconds"})
            sub = await client.call_tool(
                "submit_diagnosis",
                {
                    "root_causes": [{"component": "x", "failure_mode": "y", "confidence": 0.4}],
                    "summary": "s",
                    "evidence": [
                        {"claim": "c", "tool_call_ids": [q.structured_content["call_id"]]}
                    ],
                },
            )
            return tools, alerts, q, sub

    tools, alerts, q, sub = asyncio.run(main_())
    assert "submit_diagnosis" in {t.name for t in tools.tools}
    assert alerts.structured_content["page"]["name"] == "CheckoutLatencyP99High"
    assert q.structured_content["as_of"] == "2025-07-14T15:42:00.500Z"  # alerts cost 0.5s
    assert sub.structured_content["accepted"] is True

    entries = _wait_for_end(transcript)
    assert [e["type"] for e in entries] == [
        "run_start",
        "tool_call",
        "tool_call",
        "tool_call",
        "run_end",
    ]
    assert entries[-1]["reason"] == "diagnosis_submitted"


def _wait_for_end(path: Path, timeout: float = 10) -> list[dict]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            entries = load_transcript(path)
            if entries and entries[-1]["type"] == "run_end":
                return entries
        time.sleep(0.1)
    raise AssertionError(f"transcript never ended: {path}")


def test_stdio_stdout_carries_only_protocol(tmp_path):
    """A stray print on stdout would corrupt the MCP stream; status goes to stderr."""
    proc = subprocess.run(
        [sys.executable, *_serve_args("--no-latency")],
        input=b"",
        capture_output=True,
        check=True,
        env=_env(),
        cwd=ROOT,
        timeout=30,
    )
    assert proc.stdout == b""
    assert b"serving example-checkout-latency on stdio" in proc.stderr


# -- streamable HTTP ---------------------------------------------------------------------


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_http_end_to_end(tmp_path):
    port = _free_port()
    transcript = tmp_path / "http.jsonl"
    proc = subprocess.Popen(
        [
            sys.executable,
            *_serve_args(
                "--transport", "http", "--port", str(port), "--transcript", str(transcript)
            ),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        env=_env(),
        cwd=ROOT,
    )
    try:
        _wait_for_port(port, proc)

        async def main_():
            async with mcp.Client(f"http://127.0.0.1:{port}/mcp") as client:
                topo = await client.call_tool("get_topology", {"service": "checkout-api"})
                changes = await client.call_tool("list_changes", {})
                return topo, changes

        topo, changes = asyncio.run(main_())
        assert topo.structured_content["services"][0]["dependents"] == ["web-frontend"]
        assert changes.structured_content["as_of"] == "2025-07-14T15:42:01Z"
    finally:
        proc.send_signal(signal.SIGINT)
        proc.wait(timeout=15)
    entries = _wait_for_end(transcript)
    assert entries[-1]["reason"] == "stopped"
    assert sum(e["type"] == "tool_call" for e in entries) == 2


def _wait_for_port(port: int, proc: subprocess.Popen, timeout: float = 20) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise AssertionError(f"server exited: {proc.stderr.read().decode()}")
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.1)
    raise AssertionError("server never started listening")


# -- arguments and failures --------------------------------------------------------------


def test_resolve_pack_by_path_or_id(tmp_path):
    assert resolve_pack(str(EXAMPLE)) == EXAMPLE
    assert resolve_pack("example-checkout-latency", ROOT / "packs") == ROOT / "packs" / (
        "example-checkout-latency"
    )
    with pytest.raises(PackError, match="no pack"):
        resolve_pack("nope", tmp_path)
    with pytest.raises(PackError, match="no pack"):
        resolve_pack("", tmp_path)  # an empty id never resolves to the folder itself


def test_resolve_pack_searches_local_packs_after_shipped_ones(tmp_path):
    shipped, local = tmp_path / "packs", tmp_path / "packs.local"
    (local / "lab-pack").mkdir(parents=True)
    (shipped / "both").mkdir(parents=True)
    (local / "both").mkdir()
    assert resolve_pack("lab-pack", (shipped, local)) == local / "lab-pack"
    assert resolve_pack("both", (shipped, local)) == shipped / "both"
    with pytest.raises(PackError, match=r"packs/ or .*packs\.local/"):
        resolve_pack("nope", (shipped, local))


def test_run_config(tmp_path):
    good = tmp_path / "run.yaml"
    good.write_text("latency:\n  scale: 0.5\n")
    assert load_run_config(str(good)) == {"latency": {"scale": 0.5}}
    assert load_run_config(None) == {}
    bad = tmp_path / "bad.yaml"
    bad.write_text("latency: {}\nagent: x\n")
    with pytest.raises(ValueError, match="unknown run config sections"):
        load_run_config(str(bad))


def test_serve_fails_cleanly(tmp_path, capsys):
    assert main(["serve", "--pack", str(tmp_path / "missing")]) == 1
    assert "FAIL" in capsys.readouterr().err
    cfg = tmp_path / "c.yaml"
    cfg.write_text("latency:\n  speed: 3\n")
    assert main(["serve", "--pack", str(EXAMPLE), "--config", str(cfg)]) == 1
    assert "unknown latency settings" in capsys.readouterr().err


def test_serve_refuses_to_overwrite_a_transcript(tmp_path, capsys):
    t = tmp_path / "t.jsonl"
    t.write_text("keep\n")
    assert main(["serve", "--pack", str(EXAMPLE), "--transcript", str(t)]) == 1
    assert "transcript already exists" in capsys.readouterr().err
    assert t.read_text() == "keep\n"

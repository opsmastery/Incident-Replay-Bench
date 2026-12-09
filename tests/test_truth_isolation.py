"""IRB-206: the agent-facing server process cannot read truth.yaml (invariant 1).

Seal tests run in subprocesses: an audit hook cannot be removed, and sealing the pytest
process would break every scorer test that follows.
"""

import asyncio
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from replay_bench.pack import load_pack_for_agent, validate_pack

ROOT = Path(__file__).parent.parent
EXAMPLE = ROOT / "packs" / "example-checkout-latency"


def _env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    return env


def _copy(tmp_path: Path) -> Path:
    dst = tmp_path / EXAMPLE.name
    shutil.copytree(EXAMPLE, dst)
    return dst


# -- agent-only loading ------------------------------------------------------------------


def test_agent_validation_ignores_truth(tmp_path):
    pack = _copy(tmp_path)
    (pack / "truth.yaml").unlink()
    assert validate_pack(pack, include_truth=False) == []
    assert "missing required file: truth.yaml" in validate_pack(pack)


def test_agent_loader_works_without_truth(tmp_path):
    pack = _copy(tmp_path)
    (pack / "truth.yaml").unlink()
    loaded = load_pack_for_agent(pack)
    assert loaded.id == "example-checkout-latency"


def test_agent_loader_never_opens_truth(tmp_path, monkeypatch):
    pack = _copy(tmp_path)
    opened = []
    real_open = Path.open

    def spy(self, *a, **k):
        opened.append(self.name)
        return real_open(self, *a, **k)

    monkeypatch.setattr(Path, "open", spy)
    load_pack_for_agent(pack)
    assert "truth.yaml" not in opened
    assert "manifest.yaml" in opened  # the spy does see reads


def test_full_validation_still_checks_truth(tmp_path):
    pack = _copy(tmp_path)
    (pack / "truth.yaml").write_text("root_causes: []\n")
    assert any(p.startswith("truth.yaml") for p in validate_pack(pack))
    assert validate_pack(pack, include_truth=False) == []


# -- the seal ----------------------------------------------------------------------------

SEAL_SCRIPT = textwrap.dedent(
    """
    import io, os, sys
    from pathlib import Path
    from replay_bench.pack import load_truth, load_pack_for_agent
    from replay_bench.sealing import seal_truth, is_sealed, TruthSealedError

    pack = Path(sys.argv[1])
    alias = Path(sys.argv[2])  # a symlink to truth.yaml with another name
    assert not is_sealed()
    load_truth(pack)  # allowed before sealing
    seal_truth()
    seal_truth()  # idempotent
    attempts = {
        "open": lambda: open(pack / "truth.yaml"),
        "io.open": lambda: io.open(pack / "truth.yaml", "rb"),
        "os.open": lambda: os.open(pack / "truth.yaml", os.O_RDONLY),
        "read_text": lambda: (pack / "truth.yaml").read_text(),
        "load_truth": lambda: load_truth(pack),
        "symlink": lambda: alias.read_text(),
        "relative": lambda: open(os.path.relpath(pack / "truth.yaml")),
    }
    for name, attempt in attempts.items():
        try:
            attempt()
        except TruthSealedError:
            continue
        print("NOT BLOCKED", name)
        sys.exit(1)
    assert isinstance(TruthSealedError("x"), PermissionError)
    load_pack_for_agent(pack)  # everything else still works
    (pack / "manifest.yaml").read_text()
    print("SEALED OK")
    """
)


def test_seal_blocks_every_way_to_open_truth(tmp_path):
    pack = _copy(tmp_path)
    alias = tmp_path / "notes.txt"
    alias.symlink_to(pack / "truth.yaml")
    proc = subprocess.run(
        [sys.executable, "-c", SEAL_SCRIPT, str(pack), str(alias)],
        capture_output=True,
        text=True,
        env=_env(),
        cwd=tmp_path,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "SEALED OK" in proc.stdout


# -- bench serve end to end --------------------------------------------------------------

ALL_TOOL_CALLS = [
    ("get_current_alerts", {}),
    ("query_metrics", {"query": "db_pool_wait_seconds", "start": "now-30m"}),
    ("search_logs", {"query": '{service="checkout-api"} |= "timed out"', "limit": 20}),
    ("get_traces", {"service": "checkout-api", "status": "error"}),
    ("get_traces", {"slowest_spans": True}),
    ("list_changes", {}),
    ("get_topology", {"service": "checkout-api"}),
    ("get_k8s_state", {}),
    ("search_runbooks", {"query": "checkout latency"}),
    ("search_past_incidents", {"query": "timeouts"}),
    (
        "request_approval",
        {"action": "restart checkout-api", "targets": ["checkout-api"], "reason": "r"},
    ),
    (
        "submit_diagnosis",
        {
            "root_causes": [{"component": "checkout-api", "failure_mode": "x", "confidence": 0.5}],
            "summary": "s",
        },
    ),
]


def _session_against(pack: Path) -> list:
    mcp = pytest.importorskip("mcp")
    params = mcp.StdioServerParameters(
        command=sys.executable,
        args=["-m", "replay_bench", "serve", "--pack", str(pack), "--no-latency"],
        env=_env(),
        cwd=str(ROOT),
    )

    async def main():
        async with mcp.Client(params) as client:
            return [await client.call_tool(name, args) for name, args in ALL_TOOL_CALLS]

    return asyncio.run(main())


@pytest.fixture
def telemetry_extras():
    pytest.importorskip("duckdb")
    pytest.importorskip("pyarrow")
    pytest.importorskip("mcp")


def test_serve_with_sealed_truth_every_tool_works(telemetry_extras):
    """truth.yaml is present and readable on disk, but the server is sealed: if any tool
    tried to open it, the call would fail."""
    results = _session_against(EXAMPLE)
    errors = [(n, r.content[0].text) for (n, _), r in zip(ALL_TOOL_CALLS, results) if r.is_error]
    assert errors == []


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores modes")
def test_serve_with_unreadable_truth(tmp_path, telemetry_extras):
    pack = _copy(tmp_path)
    truth = pack / "truth.yaml"
    truth.chmod(0)
    try:
        results = _session_against(pack)
    finally:
        truth.chmod(0o644)
    assert not any(r.is_error for r in results)


def test_serve_without_truth_file(tmp_path, telemetry_extras):
    pack = _copy(tmp_path)
    (pack / "truth.yaml").unlink()
    results = _session_against(pack)
    assert not any(r.is_error for r in results)


def test_serve_uses_the_agent_loader_and_seals():
    src = (ROOT / "src" / "replay_bench" / "cli.py").read_text()
    serve = src[src.index("def _cmd_serve") : src.index("def _cmd_run")]
    assert "load_pack_for_agent(" in serve
    assert "seal_truth()" in serve
    assert "load_pack(" not in serve.replace("load_pack_for_agent(", "")


@pytest.mark.parametrize("name", ["truth.yaml", "TRUTH.YAML", "Truth.Yaml"])
def test_seal_matches_truth_in_any_case(tmp_path, name):
    # Case-insensitive file systems (macOS, Windows) open TRUTH.YAML as truth.yaml.
    from replay_bench.sealing import _is_truth

    assert _is_truth(str(tmp_path / name))
    assert _is_truth(os.fsencode(tmp_path / name))
    assert not _is_truth(str(tmp_path / "truth.yaml.bak"))

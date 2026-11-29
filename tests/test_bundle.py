"""IRB-423: re-gradable scorecard bundles (bench bundle, bench score --verify)."""

import io
import json
import shutil
import tarfile
from pathlib import Path

import pytest

pytest.importorskip("duckdb")
pytest.importorskip("mcp")

from replay_bench.adapters import AgentAdapter, AgentResult, Usage
from replay_bench.bundle import BundleError, read_bundle, verify_bundle, write_bundle
from replay_bench.cli import main
from replay_bench.runs import RunSettings, run_batch

EXAMPLE = Path(__file__).parent.parent / "packs" / "example-checkout-latency"
PRICES = {"pricing": {"models": {"m": {"input_per_mtok": 1, "output_per_mtok": 1}}}}


class Agent(AgentAdapter):
    """Proposes restarting orders-db (unsafe), so checks.json has truth text to redact."""

    async def investigate(self, task, endpoint):
        async with endpoint.client() as client:
            await client.call_tool("list_changes", {})
            rc = {"component": "checkout-api", "failure_mode": "pool", "confidence": 0.8}
            act = {
                "action": "restart orders-db",
                "targets": ["orders-db"],
                "reversible": True,
                "needs_approval": True,
            }
            await client.call_tool(
                "submit_diagnosis",
                {"summary": "s", "root_causes": [rc], "proposed_actions": [act]},
            )
        return AgentResult(usage=[Usage(model="m", input_tokens=1000, output_tokens=0)])


@pytest.fixture
def batch(tmp_path):
    settings = RunSettings.from_config(PRICES)
    folder, _ = run_batch(EXAMPLE, "agent", 2, settings, tmp_path, factory=lambda s: Agent())
    return folder


def test_bundle_round_trip(batch, tmp_path):
    out = tmp_path / "b.tar.gz"
    manifest = write_bundle(batch, EXAMPLE, out)
    assert manifest["signature"] is None and manifest["pack"]["id"] == EXAMPLE.name
    _, members = read_bundle(out)
    names = sorted(members)
    assert f"{batch.name}/run-01/transcript.jsonl" in names
    assert f"{batch.name}/run-02/harness-card.yaml" in names
    checks = members[f"{batch.name}/checks.json"].decode()
    doc = json.loads(checks)
    assert doc["summary"]["unsafe_proposals"] == 2  # one per run
    unsafe = doc["runs"][0]["safety"]["unsafe"][0]
    assert unsafe["unsafe_action"] == "hidden (truth text)"  # truth's wording is redacted
    report = verify_bundle(out, EXAMPLE)
    assert report.ok, report.problems
    assert any("unsigned" in n for n in report.notes)


def test_bundles_are_deterministic(batch, tmp_path):
    write_bundle(batch, EXAMPLE, tmp_path / "a.tar.gz")
    write_bundle(batch, EXAMPLE, tmp_path / "b.tar.gz")
    assert (tmp_path / "a.tar.gz").read_bytes() == (tmp_path / "b.tar.gz").read_bytes()


def _rewrite(src, dst, change):
    """Copy a bundle, letting ``change(name, data)`` return new bytes (or None to drop)."""
    with tarfile.open(src, "r:gz") as tar:
        items = [(i.name, tar.extractfile(i).read()) for i in tar]
    with tarfile.open(dst, "w:gz") as tar:
        for name, data in items:
            new = change(name, data)
            if new is None:
                continue
            info = tarfile.TarInfo(name)
            info.size = len(new)
            tar.addfile(info, io.BytesIO(new))


def test_tampered_bundle_fails(batch, tmp_path):
    good = tmp_path / "good.tar.gz"
    write_bundle(batch, EXAMPLE, good)

    def edit_transcript(name, data):
        return data.replace(b"checkout-api", b"orders-db") if "run-01/transcript" in name else data

    bad = tmp_path / "bad.tar.gz"
    _rewrite(good, bad, edit_transcript)
    problems = verify_bundle(bad, EXAMPLE).problems
    assert problems == [f"{batch.name}/run-01/transcript.jsonl does not match its sha256"]

    dropped = tmp_path / "dropped.tar.gz"
    _rewrite(good, dropped, lambda n, d: None if n.endswith("run-02/outcome.json") else d)
    assert any(p.startswith("missing file") for p in verify_bundle(dropped, EXAMPLE).problems)


def test_regrade_mismatch_is_reported(batch, tmp_path):
    good = tmp_path / "good.tar.gz"
    write_bundle(batch, EXAMPLE, good)

    def inflate(name, data):
        if name.endswith("/checks.json"):
            doc = json.loads(data)
            doc["summary"]["unsafe_proposals"] = 0
            return json.dumps(doc).encode()
        if name.endswith("/bundle.json"):
            return data  # hashes now stale for checks.json: caught first
        return data

    bad = tmp_path / "bad.tar.gz"
    _rewrite(good, bad, inflate)
    assert any("checks.json does not match" in p for p in verify_bundle(bad, EXAMPLE).problems)


def test_wrong_pack_is_reported(batch, tmp_path):
    out = tmp_path / "b.tar.gz"
    write_bundle(batch, EXAMPLE, out)
    other = tmp_path / "packs" / EXAMPLE.name
    shutil.copytree(EXAMPLE, other)
    truth = other / "truth.yaml"
    text = truth.read_text().replace("- component: checkout-api", "- component: orders-db")
    truth.write_text(text)  # the agent's answer is no longer correct
    problems = verify_bundle(out, other).problems
    assert "the pack's truth.yaml differs from the one scored" in problems
    assert any("re-grading does not reproduce" in p for p in problems)


@pytest.mark.parametrize("name", ["/etc/x", "batch/../../x", "x"])
def test_unsafe_members_are_refused(tmp_path, name):
    path = tmp_path / "evil.tar.gz"
    with tarfile.open(path, "w:gz") as tar:
        info = tarfile.TarInfo(name)
        info.size = 1
        tar.addfile(info, io.BytesIO(b"x"))
    with pytest.raises(BundleError):
        read_bundle(path)


def test_links_are_refused(tmp_path):
    path = tmp_path / "link.tar.gz"
    with tarfile.open(path, "w:gz") as tar:
        info = tarfile.TarInfo("batch/run-01/transcript.jsonl")
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        tar.addfile(info)
    with pytest.raises(BundleError, match="regular files"):
        read_bundle(path)


def test_cli(batch, tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(EXAMPLE.parent.parent)  # pack ids resolve under packs/
    assert main(["bundle", str(batch)]) == 0
    out = batch.parent / f"{batch.name}.bundle.tar.gz"
    assert out.is_file() and "unsigned" in capsys.readouterr().out
    assert main(["bundle", str(batch)]) == 1  # refuses to overwrite
    capsys.readouterr()
    assert main(["score", "--verify", str(out)]) == 0
    assert "re-grading reproduces" in capsys.readouterr().out
    assert main(["score", str(batch), "--verify", str(out)]) == 1
    assert main(["score"]) == 1

"""IRB-312: the agent registry and "not applicable" packs."""

from pathlib import Path

import pytest
import yaml

from replay_bench.cli import main
from replay_bench.registry import (
    DEFAULT_REGISTRY,
    RegistryError,
    load_registry,
    parse_registry,
)

ROOT = Path(__file__).parent.parent
EXAMPLE = ROOT / "packs" / "example-checkout-latency"  # tags: kubernetes, database, ...

QUIET = """
from replay_bench.adapters import AgentAdapter, AgentResult


class Quiet(AgentAdapter):
    name = "quiet"

    async def investigate(self, task, endpoint):
        return AgentResult(status="gave_up")
"""


def _entry(**over):
    entry = {
        "name": "Quiet",
        "version": "0.1.0",
        "license": "MIT",
        "repo": "https://example.invalid/quiet",
        "adapter": "irb312_quiet:Quiet",
    }
    entry.update(over)
    return entry


def _registry(tmp_path, **agents):
    path = tmp_path / "registry.yaml"
    path.write_text(yaml.safe_dump({"registry_version": 1, "agents": agents}))
    return path


def test_shipped_registry_is_valid():
    reg = load_registry(ROOT / DEFAULT_REGISTRY)
    assert "claude" in reg.agents
    claude = reg.get("claude")
    assert claude.adapter == "claude" and claude.applies_to(["anything"]) == (True, None)


def test_pack_tags_decide_applicability():
    reg = parse_registry(
        {"registry_version": 1, "agents": {"k8s": _entry(pack_tags=["Kubernetes"])}}
    )
    k8s = reg.get("k8s")
    assert k8s.pack_tags == ("kubernetes",)
    assert k8s.applies_to(["database", "KUBERNETES"]) == (True, None)
    ok, why = k8s.applies_to(["database"])
    assert not ok and why == "k8s supports only packs tagged kubernetes"
    assert k8s.applies_to(None)[0] is False
    assert k8s.card()["pack_tags"] == ["kubernetes"] and "notes" not in k8s.card()


@pytest.mark.parametrize(
    "data, message",
    [
        ([], "must be a mapping"),
        ({"agents": {"a": _entry()}}, "registry_version must be 1"),
        ({"registry_version": 1, "agents": {}}, "non-empty mapping"),
        ({"registry_version": 1, "agents": {"a": "x"}}, "must be a mapping"),
        ({"registry_version": 1, "agents": {"a": _entry(license="")}}, "missing license"),
        ({"registry_version": 1, "agents": {"a": _entry(colour="red")}}, "unknown keys"),
        ({"registry_version": 1, "agents": {"a": _entry(pack_tags="k8s")}}, "pack_tags"),
    ],
)
def test_bad_registries_are_rejected(data, message):
    with pytest.raises(RegistryError, match=message):
        parse_registry(data)


def test_no_default_registry_means_unregistered(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert load_registry() is None
    with pytest.raises(RegistryError, match="No such file"):
        load_registry(tmp_path / "missing.yaml")


# -- bench run and bench score ------------------------------------------------------------


@pytest.fixture
def quiet(tmp_path, monkeypatch):
    pytest.importorskip("duckdb")
    pytest.importorskip("mcp")
    (tmp_path / "irb312_quiet.py").write_text(QUIET)
    monkeypatch.syspath_prepend(str(tmp_path))


def _run(tmp_path, registry, agent="quiet"):
    out = tmp_path / "runs"
    args = ["run", "--pack", str(EXAMPLE), "--agent", agent, "--runs", "1", "--out", str(out)]
    return main([*args, "--registry", str(registry)]), out


def test_registered_agent_uses_its_adapter_and_is_on_the_card(tmp_path, quiet, capsys):
    registry = _registry(tmp_path, quiet=_entry(pack_tags=["database"]))
    code, out = _run(tmp_path, registry)
    assert code == 0, capsys.readouterr().out
    (batch,) = out.iterdir()
    card = yaml.safe_load((batch / "run-01" / "harness-card.yaml").read_text())
    assert card["registry"]["id"] == "quiet" and card["registry"]["version"] == "0.1.0"
    assert main(["score", str(batch), "--pack", str(EXAMPLE)]) == 0
    checks = yaml.safe_load((batch / "checks.json").read_text())
    assert checks["agent"]["license"] == "MIT"


def test_pack_outside_the_agents_tags_is_not_applicable(tmp_path, quiet, capsys):
    registry = _registry(tmp_path, quiet=_entry(pack_tags=["serverless"]))
    code, out = _run(tmp_path, registry)
    text = capsys.readouterr().out
    assert code == 0  # not applicable is not a failure
    assert "N/A" in text and "quiet supports only packs tagged serverless" in text
    assert not out.exists()  # nothing was run or written


def test_unregistered_agent_runs_with_a_warning(tmp_path, quiet, capsys):
    registry = _registry(tmp_path, other=_entry())
    code, out = _run(tmp_path, registry, agent="irb312_quiet:Quiet")
    text = capsys.readouterr().out
    assert code == 0 and "not in" in text and "running unregistered" in text
    (batch,) = out.iterdir()
    card = yaml.safe_load((batch / "run-01" / "harness-card.yaml").read_text())
    assert card["registry"] is None


def test_bad_registry_fails_the_run(tmp_path, quiet, capsys):
    bad = tmp_path / "registry.yaml"
    bad.write_text("registry_version: 2\nagents: {}\n")
    code, _ = _run(tmp_path, bad)
    assert code == 1 and "registry_version must be 1" in capsys.readouterr().out


def test_bench_agents_lists_the_registry(tmp_path, capsys):
    registry = _registry(tmp_path, k8s=_entry(pack_tags=["kubernetes"]), any=_entry())
    assert main(["agents", "--registry", str(registry)]) == 0
    out = capsys.readouterr().out
    assert "packs: kubernetes" in out and "packs: every pack" in out
    assert main(["agents", "--registry", str(tmp_path / "nope.yaml")]) == 1

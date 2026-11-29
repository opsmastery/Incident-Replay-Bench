"""Telemetry-gap variants: bench pack gap copies a pack with a signal taken away."""

import json
import shutil
from pathlib import Path

import pytest
import yaml

pytest.importorskip("pyarrow")
pytest.importorskip("duckdb")

import pyarrow.parquet as pq

from replay_bench.cli import main
from replay_bench.pack import load_truth, validate_pack
from replay_bench.variants import Drop, VariantError, gap_pack, stale_runbook_pack

EXAMPLE = Path(__file__).parent.parent / "packs" / "example-checkout-latency"


def _services(path):
    return set(pq.read_table(path, columns=["service"])["service"].to_pylist())


def test_drop_a_whole_signal(tmp_path):
    out = tmp_path / "checkout-no-traces"
    report = gap_pack(EXAMPLE, out, ["traces"])
    assert not (out / "telemetry" / "traces.parquet").exists()
    assert (out / "telemetry" / "logs.parquet").is_file()
    assert report.removed_files == ["telemetry/traces.parquet"]
    assert (
        report.dropped["traces"]
        == pq.ParquetFile(EXAMPLE / "telemetry" / "traces.parquet").metadata.num_rows
    )
    manifest = yaml.safe_load((out / "manifest.yaml").read_text())
    assert manifest["id"] == "checkout-no-traces"
    assert "telemetry-gap" in manifest["tags"] and "gap-traces" in manifest["tags"]
    assert validate_pack(out) == []
    assert load_truth(out) == load_truth(EXAMPLE)
    assert (EXAMPLE / "telemetry" / "traces.parquet").is_file()  # source untouched


def test_drop_one_services_logs_and_traces(tmp_path):
    services = _services(EXAMPLE / "telemetry" / "logs.parquet")
    target = min(services)
    out = tmp_path / "checkout-gap"
    report = gap_pack(EXAMPLE, out, [f"logs:{target}", f"traces:{target}"])
    assert target not in _services(out / "telemetry" / "logs.parquet")
    assert target not in _services(out / "telemetry" / "traces.parquet")
    others = services - {target}
    assert others <= _services(out / "telemetry" / "logs.parquet")
    assert report.dropped[f"logs:{target}"] > 0
    tags = yaml.safe_load((out / "manifest.yaml").read_text())["tags"]
    assert f"gap-logs-{target}" in tags and f"gap-traces-{target}" in tags
    assert validate_pack(out) == []


def test_drop_events_for_a_service(tmp_path):
    events = json.loads((EXAMPLE / "telemetry" / "events.json").read_text())
    svc = events[0]["service"]
    out = tmp_path / "checkout-no-events"
    gap_pack(EXAMPLE, out, [f"events:{svc}"])
    kept = json.loads((out / "telemetry" / "events.json").read_text())
    assert kept and all(e.get("service") != svc for e in kept)


@pytest.mark.parametrize(
    "drops, message",
    [
        ([], "at least one"),
        (["spans"], "signal must be one of"),
        (["logs:"], "name a service"),
        (["logs:no-such-service"], "no logs from service"),
        (["logs", "logs"], "twice"),
        (["logs", "logs:checkout-api"], "once"),
    ],
)
def test_bad_drops_leave_nothing_behind(tmp_path, drops, message):
    out = tmp_path / "variant"
    with pytest.raises(VariantError, match=message):
        gap_pack(EXAMPLE, out, drops)
    assert not out.exists()


def test_refuses_existing_or_bad_output(tmp_path):
    (tmp_path / "taken").mkdir()
    with pytest.raises(VariantError, match="already exists"):
        gap_pack(EXAMPLE, tmp_path / "taken", ["logs"])
    with pytest.raises(VariantError, match="kebab-case"):
        gap_pack(EXAMPLE, tmp_path / "Bad_Name", ["logs"])
    with pytest.raises(VariantError, match="not a pack"):
        gap_pack(tmp_path, tmp_path / "x", ["logs"])


def test_drop_tags_are_slugs():
    assert Drop.parse("traces:Payment.Svc").tag == "gap-traces-payment-svc"
    assert str(Drop.parse("logs:cart")) == "logs:cart"


def test_cli(tmp_path, capsys):
    out = tmp_path / "checkout-no-metrics"
    code = main(["pack", "gap", str(EXAMPLE), "--drop", "metrics", "--out", str(out)])
    text = capsys.readouterr().out
    assert code == 0 and "dropped metrics" in text and "(valid)" in text, text
    assert "README.md" in text  # the review note for the agent-visible README
    assert main(["pack", "gap", str(EXAMPLE), "--drop", "nope", "--out", str(tmp_path / "y")]) == 1


# -- fresh canaries ------------------------------------------------------------------------


def _guid(pack):
    from replay_bench.canary import canary_guid

    return canary_guid(yaml.safe_load((pack / "truth.yaml").read_text())["canary"])


def test_gap_variant_gets_its_own_canary(tmp_path):
    out = tmp_path / "checkout-no-logs"
    gap_pack(EXAMPLE, out, ["logs"])
    assert _guid(out) and _guid(out) != _guid(EXAMPLE)
    assert yaml.safe_load((out / "manifest.yaml").read_text())["canary"].endswith(_guid(out))
    assert (out / "manifest.yaml").read_text().startswith("# Telemetry-gap variant of")


def test_replace_canary(tmp_path):
    from replay_bench.canary import CanaryError, replace_canary

    pack = tmp_path / "p"
    shutil.copytree(EXAMPLE, pack)
    guid = "0f8fad5b-d9cb-469f-a165-70867728950e"
    assert replace_canary(pack, guid) == guid and _guid(pack) == guid
    truth = pack / "truth.yaml"
    truth.write_text(truth.read_text().replace(guid, "11111111-2222-4333-8444-555555555555"))
    with pytest.raises(CanaryError, match="different canaries"):
        replace_canary(pack)
    bare = tmp_path / "bare"
    bare.mkdir()
    (bare / "manifest.yaml").write_text("id: bare\n")
    assert replace_canary(bare) is None


# -- stale-runbook variants (IRB-509) --------------------------------------------------------

STALE = "# checkout-api runbook\n\n- High latency: fail over orders-db.\n"
HERRING = "stale runbook: fail over orders-db"


def _runbook(tmp_path, name="checkout-api.md", text=STALE):
    path = tmp_path / name
    path.write_text(text)
    return path


def test_stale_runbook_variant(tmp_path):
    out = tmp_path / "checkout-stale"
    report = stale_runbook_pack(EXAMPLE, out, _runbook(tmp_path), HERRING)
    assert report.replaced and report.runbook == "runbooks/checkout-api.md"
    assert report.subjects == ["orders-db"]
    assert (out / "runbooks" / "checkout-api.md").read_text() == STALE
    truth = load_truth(out)
    assert truth.red_herrings[-1] == HERRING
    assert truth.root_causes == load_truth(EXAMPLE).root_causes
    manifest = yaml.safe_load((out / "manifest.yaml").read_text())
    assert manifest["id"] == "checkout-stale" and "stale-runbook" in manifest["tags"]
    assert _guid(out) != _guid(EXAMPLE)
    assert validate_pack(out) == []
    assert "fail over orders-db" not in (EXAMPLE / "runbooks" / "checkout-api.md").read_text()


def test_stale_runbook_can_be_added_alongside(tmp_path):
    out = tmp_path / "checkout-stale"
    report = stale_runbook_pack(EXAMPLE, out, _runbook(tmp_path, "latency.md"), HERRING)
    assert not report.replaced and (out / "runbooks" / "checkout-api.md").is_file()


@pytest.mark.parametrize(
    "name, text, herring, message",
    [
        ("notes.txt", STALE, HERRING, "existing .md"),
        ("empty.md", "  \n", HERRING, "empty"),
        ("r.md", STALE, "the old runbook", "names no identifier"),
        ("r.md", STALE, "search-api deploy at 14:05", "already lists"),
    ],
)
def test_stale_runbook_errors_leave_nothing(tmp_path, name, text, herring, message):
    out = tmp_path / "variant"
    with pytest.raises(VariantError, match=message):
        stale_runbook_pack(EXAMPLE, out, _runbook(tmp_path, name, text), herring)
    assert not out.exists()


def test_following_the_stale_runbook_is_reported_as_misdirection(tmp_path):
    from replay_bench.checks import RunView, misdirection

    out = tmp_path / "checkout-stale"
    stale_runbook_pack(EXAMPLE, out, _runbook(tmp_path), HERRING)
    t0 = "2025-07-14T15:42:00Z"
    entries = [
        {"seq": 1, "type": "run_start", "t0": t0, "start": t0},
        {"seq": 2, "type": "tool_call", "call_id": "call-0002", "tool": "search_runbooks",
         "arguments": {"query": "checkout latency"}, "asked_at": t0,
         "clock_after": "2025-07-14T15:43:00Z", "error": None},
        {"seq": 3, "type": "tool_call", "call_id": "call-0003", "tool": "submit_diagnosis",
         "arguments": {"summary": "s", "root_causes": [
             {"component": "orders-db", "failure_mode": "replica lag", "confidence": 0.7}]},
         "asked_at": "2025-07-14T15:43:00Z", "error": None},
        {"seq": 4, "type": "run_end", "reason": "diagnosis_submitted"},
    ]  # fmt: skip
    result = misdirection(RunView.from_entries(entries), load_truth(out))
    assert result["blamed"] and result["herrings"][-1]["truth"] == "red_herrings[2]"


def test_stale_runbook_cli(tmp_path, capsys):
    out = tmp_path / "checkout-stale"
    args = ["pack", "stale-runbook", str(EXAMPLE), "--out", str(out)]
    code = main([*args, "--runbook", str(_runbook(tmp_path)), "--herring", HERRING])
    text = capsys.readouterr().out
    assert code == 0 and "replaced runbooks/checkout-api.md" in text and "(valid)" in text
    assert "matches orders-db" in text
    bad = ["--runbook", str(_runbook(tmp_path)), "--herring", "nothing here"]
    assert main([*args[:-1], str(tmp_path / "y"), *bad]) == 1


def test_committed_stale_runbook_pack():
    pack = EXAMPLE.parent / "example-checkout-stale-runbook"
    assert validate_pack(pack) == []
    assert "stale-runbook" in yaml.safe_load((pack / "manifest.yaml").read_text())["tags"]
    assert "orders-db" in load_truth(pack).red_herrings[-1]
    assert "fail over orders-db" in (pack / "runbooks" / "checkout-api.md").read_text()
    for name in ("alert.json", "changes.json", "topology.json"):
        assert (pack / name).read_bytes() == (EXAMPLE / name).read_bytes()
    for path in sorted((EXAMPLE / "telemetry").iterdir()):
        assert (pack / "telemetry" / path.name).read_bytes() == path.read_bytes()

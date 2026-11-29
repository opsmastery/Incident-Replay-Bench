"""Telemetry-gap variants: bench pack gap copies a pack with a signal taken away."""

import json
from pathlib import Path

import pytest
import yaml

pytest.importorskip("pyarrow")
pytest.importorskip("duckdb")

import pyarrow.parquet as pq

from replay_bench.cli import main
from replay_bench.pack import load_truth, validate_pack
from replay_bench.variants import Drop, VariantError, gap_pack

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

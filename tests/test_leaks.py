"""IRB-211: the leak scanner warns about agent-visible text that gives away the answer."""

import json
import shutil
from pathlib import Path

import pytest
import yaml

from replay_bench.cli import main
from replay_bench.leaks import location_matches, scan_pack
from replay_bench.pack import validate_pack

EXAMPLE = Path(__file__).parent.parent / "packs" / "example-checkout-latency"


def _copy(tmp_path: Path, keep_allowlist: bool = True) -> Path:
    dst = tmp_path / EXAMPLE.name
    shutil.copytree(EXAMPLE, dst)
    if not keep_allowlist:
        _set_allowlist(dst, None)
    return dst


def _set_allowlist(pack: Path, entries) -> None:
    path = pack / "manifest.yaml"
    data = yaml.safe_load(path.read_text())
    data.pop("leak_allowlist", None)
    if entries is not None:
        data["leak_allowlist"] = entries
    path.write_text(yaml.safe_dump(data, sort_keys=False))


def _runbook(pack: Path, text: str) -> None:
    (pack / "runbooks" / "extra.md").write_text(text)


def _rules(report, location_prefix: str = "") -> set[tuple[str, str]]:
    return {(w.location, w.rule) for w in report.warnings if w.location.startswith(location_prefix)}


# -- the example pack --------------------------------------------------------------------


def test_example_pack_is_clean_with_its_allowlist():
    report = scan_pack(EXAMPLE)
    assert report.warnings == []
    assert report.unused_allowlist == []
    assert len(report.allowlisted) == 4
    assert all(reason for _, reason in report.allowlisted)


def test_example_findings_without_allowlist(tmp_path):
    report = scan_pack(_copy(tmp_path, keep_allowlist=False))
    assert {(w.location, w.rule) for w in report.warnings} == {
        ("changes.json[1]", "names-cause"),
        ("changes.json[3]", "names-cause"),
        ("telemetry/logs.parquet[service=checkout-api]", "names-cause"),
    }
    logs = [w for w in report.warnings if w.location.startswith("telemetry/logs")]
    assert len(logs) == 2  # bodies differing only in numbers collapse into one finding
    timeouts = next(w for w in logs if "timed out" in w.snippet)
    assert timeouts.count > 100
    assert "names root-cause component 'checkout-api'" in timeouts.detail


# -- the rules ---------------------------------------------------------------------------


def test_quoting_a_failure_mode_or_phrasing(tmp_path):
    pack = _copy(tmp_path)
    _runbook(
        pack,
        "# Notes\n\nKnown issue: Connection Pool Exhaustion.\nIf the pool size reduced to 10, page DBA.\n",
    )
    report = scan_pack(pack)
    found = {(w.location, w.rule, w.detail) for w in report.warnings}
    assert ("runbooks/extra.md:3", "quotes-truth", "says 'connection pool exhaustion'") in found
    assert ("runbooks/extra.md:4", "quotes-truth", "says 'pool size reduced to 10'") in found


def test_repeating_eight_words_of_truth_text(tmp_path):
    pack = _copy(tmp_path)
    _runbook(pack, "db_pool_wait_seconds on checkout-api starts climbing with afternoon traffic\n")
    report = scan_pack(pack)
    hits = [w for w in report.warnings if w.location == "runbooks/extra.md:1"]
    assert any(w.rule == "quotes-truth" and "repeats truth text" in w.detail for w in hits)


def test_component_with_keyword_in_the_title(tmp_path):
    pack = _copy(tmp_path)
    m = pack / "manifest.yaml"
    m.write_text(
        m.read_text().replace(
            'title: "Checkout p99 latency spike (synthetic example)"',
            'title: "checkout-api pool trouble"',
        )
    )
    assert ("manifest.yaml:title", "names-cause") in _rules(scan_pack(pack))


def test_alert_and_events_are_scanned(tmp_path):
    pack = _copy(tmp_path)
    alert = json.loads((pack / "alert.json").read_text())
    alert["summary"] = "checkout-api threads blocked on database"
    (pack / "alert.json").write_text(json.dumps(alert))
    events = json.loads((pack / "telemetry" / "events.json").read_text())
    events.append(
        {
            "timestamp": "2025-07-14T15:00:00Z",
            "source": "kubernetes",
            "message": "connections exhausted",
            "service": "checkout-api",
        }
    )
    (pack / "telemetry" / "events.json").write_text(json.dumps(events))
    rules = _rules(scan_pack(pack))
    assert ("alert.json", "names-cause") in rules
    assert (f"telemetry/events.json[{len(events) - 1}]", "names-cause") in rules


def test_other_components_and_plain_symptoms_are_fine(tmp_path):
    pack = _copy(tmp_path)
    _runbook(pack, "search-api pool tuning guide\ncheckout-api p99 latency is high\n")
    assert _rules(scan_pack(pack), "runbooks/extra.md") == set()


def test_incident_history_is_scanned(tmp_path):
    pack = _copy(tmp_path)
    (pack / "incident_history" / "2025-04-01-x.md").write_text(
        "---\ndate: '2025-04-01T00:00:00Z'\ntitle: t\n---\ncheckout-api connections ran out\n"
    )
    assert ("incident_history/2025-04-01-x.md:5", "names-cause") in _rules(scan_pack(pack))


# -- the allowlist -----------------------------------------------------------------------


def test_location_patterns_treat_brackets_literally():
    assert location_matches("changes.json[1]", "changes.json[1]")
    assert not location_matches("changes.json1", "changes.json[1]")
    assert location_matches("telemetry/logs.parquet[service=a]", "telemetry/logs.parquet*")
    assert location_matches("runbooks/x.md:12", "runbooks/*")
    assert not location_matches("runbooks/x.md:12", "runbooks/x.md:1")


def test_allowlist_text_filter_and_unused_entries(tmp_path):
    pack = _copy(tmp_path)
    _set_allowlist(
        pack,
        [
            {"location": "changes.json[*", "reason": "evidence"},
            {"location": "telemetry/logs.parquet*", "text": "TIMED OUT", "reason": "symptom"},
            {"location": "runbooks/*", "reason": "stale"},
        ],
    )
    report = scan_pack(pack)
    assert [w.snippet for w in report.warnings] == [
        "configuration reloaded: db.pool.max=10 (was 50)"
    ]
    assert report.unused_allowlist == ["runbooks/*"]
    assert {reason for _, reason in report.allowlisted} == {"evidence", "symptom"}


@pytest.mark.parametrize(
    "entry",
    [
        {"location": "x"},
        {"reason": "r"},
        {"location": "", "reason": "r"},
        {"location": "x", "reason": "r", "why": "?"},
    ],
)
def test_allowlist_entries_need_location_and_reason(tmp_path, entry):
    pack = _copy(tmp_path)
    _set_allowlist(pack, [entry])
    assert any(p.startswith("manifest.yaml") for p in validate_pack(pack))


# -- the CLI -----------------------------------------------------------------------------


def test_validate_prints_warnings_but_passes(tmp_path, capsys):
    pack = _copy(tmp_path, keep_allowlist=False)
    assert main(["pack", "validate", str(pack)]) == 0
    out = capsys.readouterr().out
    assert out.startswith("OK    ")
    assert "WARN  leak? changes.json[1]: names-cause" in out
    assert "NOTE  4 possible leak(s)" in out


def test_validate_reports_allowlist_use(capsys):
    assert main(["pack", "validate", str(EXAMPLE)]) == 0
    out = capsys.readouterr().out
    assert "WARN" not in out
    assert "NOTE  4 leak finding(s) allowlisted" in out


def test_validate_reports_unused_entries(tmp_path, capsys):
    pack = _copy(tmp_path)
    _set_allowlist(pack, [{"location": "nowhere", "reason": "r"}])
    assert main(["pack", "validate", str(pack)]) == 0
    assert "WARN  leak_allowlist entry matches nothing: nowhere" in capsys.readouterr().out


# -- invariant 1 -------------------------------------------------------------------------


def test_agent_facing_code_never_imports_the_scanner():
    src = Path(__file__).parent.parent / "src" / "replay_bench"
    for name in ("agent_tools.py", "mcp_server.py", "store.py", "history.py"):
        text = (src / name).read_text()
        assert "leaks" not in text, name
    cli = (src / "cli.py").read_text()
    serve = cli[cli.index("def _cmd_serve") : cli.index("def _cmd_run")]
    assert "scan_pack" not in serve


def test_allowlist_is_not_agent_visible():
    from replay_bench.pack import agent_visible_manifest

    m = yaml.safe_load((EXAMPLE / "manifest.yaml").read_text())
    assert "leak_allowlist" in m
    assert "leak_allowlist" not in agent_visible_manifest(m)


def test_log_rows_without_a_body_are_skipped(tmp_path):
    pa = pytest.importorskip("pyarrow")
    import pyarrow.parquet as pq

    pack = _copy(tmp_path)
    logs = pack / "telemetry" / "logs.parquet"
    table = pq.read_table(logs)
    body = table.schema.get_field_index("body")
    field = table.schema.field(body).with_nullable(True)
    nulls = table.set_column(body, field, pa.nulls(table.num_rows, type=field.type))
    pq.write_table(nulls, logs)
    report = scan_pack(pack)  # used to crash on re.sub(None)
    assert not any(w.location.startswith("telemetry/logs.parquet") for w in report.warnings)

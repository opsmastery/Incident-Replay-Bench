"""`bench pack scrub`: stable pseudonyms for hosts, IPs, emails and tokens."""

import json
import shutil
from pathlib import Path

import pytest
import yaml

from replay_bench.cli import main
from replay_bench.scrub import Scrubber, ScrubError, scrub_pack

EXAMPLE = Path(__file__).parent.parent / "packs" / "example-checkout-latency"
SALT = b"test-salt-0123456789"
TRACE = "0af7651916cd43dd8448eb211c80319c"


def _s(**kw):
    return Scrubber(SALT, **kw)


@pytest.mark.parametrize(
    "text, gone, kind",
    [
        ("connect 10.1.2.3:5432 failed", "10.1.2.3", "ipv4"),
        ("from 2001:db8::7 refused", "2001:db8::7", "ipv6"),
        ("mail alice@corp.example", "alice@corp.example", "email"),
        ("password=hunter2hunter2", "hunter2hunter2", "secret"),
        ('"api_key": "abcd1234efgh5678"', "abcd1234efgh5678", "secret"),
        ("Authorization: Bearer abcdefghijklmnop", "abcdefghijklmnop", "secret"),
        ("key AKIAABCDEFGHIJKLMNOP used", "AKIAABCDEFGHIJKLMNOP", "secret"),
        ("jwt eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0.SflKxwRJSMeKKF2QT4f", "eyJhbGciOiJIUzI1", "secret"),
    ],
)
def test_each_kind_is_replaced(text, gone, kind):
    s = _s()
    out = s.text(text)
    assert gone not in out and s.counts[kind] == 1


def test_hosts_only_under_named_domains_and_case_insensitive():
    s = _s(domains=("corp.example",))
    a = s.text("db01.prod.corp.example is down")
    assert "corp.example" not in a and a.startswith("host-") and ".internal.example" in a
    assert s.text("DB01.prod.corp.example") == a.split(" ")[0]
    assert _s().text("db01.prod.corp.example") == "db01.prod.corp.example"  # no domain given
    assert s.text("notcorp.example.org") == "notcorp.example.org"


def test_what_is_left_alone():
    text = (
        f"trace {TRACE} at 2025-07-14T15:42:00Z 14:05:00 v1.2.3.4 version 3.11.2 "
        "127.0.0.1 0.0.0.0 ::1 checkout-api 999.1.1.1"
    )
    s = _s()
    assert s.text(text) == text and not s.counts


def test_pseudonyms_are_stable_and_salted():
    a, b = _s(), _s()
    line = "10.1.2.3 alice@corp.example"
    assert a.text(line) == b.text(line) == a.text(line)
    assert Scrubber(b"another-salt-987654321").text(line) != a.text(line)
    assert a.text("ALICE@corp.example") == a.text("alice@corp.example")


def test_literal_replacements_go_first_longest_first():
    s = _s(replace={"Acme": "Example", "Acme Corp": "Example Co"})
    assert s.text("Acme Corp and Acme") == "Example Co and Example"
    assert s.counts["replace"] == 2


def test_short_salt_is_refused():
    with pytest.raises(ScrubError, match="16 bytes"):
        Scrubber(b"short")


# -- packs ---------------------------------------------------------------------------------


def _sensitive_pack(tmp_path):
    pq = pytest.importorskip("pyarrow.parquet")
    import pyarrow as pa

    src = tmp_path / "src" / EXAMPLE.name
    shutil.copytree(EXAMPLE, src)
    logs = src / "telemetry" / "logs.parquet"
    table = pq.read_table(logs)
    rows = table.to_pylist()
    rows[0]["body"] = "pool exhausted talking to db01.corp.example (10.9.8.7) user bob@corp.example"
    rows[0]["labels"] = [*rows[0]["labels"], ("host", "web-3.corp.example")]
    rows[0]["trace_id"] = TRACE
    pq.write_table(pa.Table.from_pylist(rows, schema=table.schema), logs)
    (src / "runbooks" / "extra.md").write_text("Check db01.corp.example and 10.9.8.7 first.\n")
    return src


def test_scrub_pack_is_consistent_across_files(tmp_path):
    import pyarrow.parquet as pq

    src = _sensitive_pack(tmp_path)
    dst = tmp_path / "out" / EXAMPLE.name
    report = scrub_pack(src, dst, _s(domains=("corp.example",)))
    row = pq.read_table(dst / "telemetry" / "logs.parquet").to_pylist()[0]
    runbook = (dst / "runbooks" / "extra.md").read_text()
    for gone in ("corp.example", "10.9.8.7", "bob@"):
        assert gone not in row["body"] and gone not in runbook
    host = runbook.split()[1]
    ip = runbook.split()[3]
    assert host in row["body"] and ip in row["body"]  # same pseudonym in both files
    assert dict(row["labels"])["host"].endswith(".internal.example")
    assert row["trace_id"] == TRACE  # ids are kept
    assert report.counts["host"] == 3 and report.counts["ipv4"] == 2
    assert set(report.files) == {"runbooks/extra.md", "telemetry/logs.parquet"}
    # the source is untouched and the copy is still a valid pack
    assert "db01.corp.example" in (src / "runbooks" / "extra.md").read_text()
    from replay_bench.pack import validate_pack

    assert validate_pack(dst) == []


def test_scrub_pack_refuses_unsafe_targets(tmp_path):
    with pytest.raises(ScrubError, match="not a pack"):
        scrub_pack(tmp_path, tmp_path / "x", _s())
    src = tmp_path / "src"
    shutil.copytree(EXAMPLE, src)
    with pytest.raises(ScrubError, match="already exists"):
        scrub_pack(src, src, _s())
    with pytest.raises(ScrubError, match="outside the source"):
        scrub_pack(src, src / "inner", _s())


def test_cli_scrub(tmp_path, monkeypatch, capsys):
    src = _sensitive_pack(tmp_path)
    out = tmp_path / "out" / EXAMPLE.name
    monkeypatch.delenv("IRB_SCRUB_SALT", raising=False)
    assert main(["pack", "scrub", str(src), "--out", str(out)]) == 1
    assert "IRB_SCRUB_SALT" in capsys.readouterr().out
    monkeypatch.setenv("IRB_SCRUB_SALT", SALT.decode())
    names = tmp_path / "names.yaml"
    names.write_text(yaml.safe_dump({"Check": "Look at"}))
    args = ["pack", "scrub", str(src), "--out", str(out), "--domain", "corp.example"]
    assert main([*args, "--replace", str(names)]) == 0
    text = capsys.readouterr().out
    assert "replacements" in text and "runbooks/extra.md" in text
    assert (out / "runbooks" / "extra.md").read_text().startswith("Look at host-")
    assert "corp.example" not in json.dumps(yaml.safe_load((out / "manifest.yaml").read_text()))

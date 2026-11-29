from pathlib import Path

from replay_bench.cli import main

EXAMPLE = str(Path(__file__).parent.parent / "packs" / "example-checkout-latency")


def test_validate_ok(capsys):
    assert main(["pack", "validate", EXAMPLE]) == 0
    assert "valid pack" in capsys.readouterr().out


def test_info_never_prints_truth(capsys):
    assert main(["pack", "info", EXAMPLE]) == 0
    out = capsys.readouterr().out
    assert "example-checkout-latency" in out
    assert "connection pool" not in out


def test_validate_notes_unchecked_parquet_without_pyarrow(monkeypatch, capsys):
    from replay_bench import cli
    from replay_bench import telemetry_layout as layout

    monkeypatch.setattr(cli, "parquet_checks_available", lambda: False)
    monkeypatch.setattr(layout, "parquet_checks_available", lambda: False)
    assert cli.main(["pack", "validate", EXAMPLE]) == 0
    assert "Parquet telemetry not checked" in capsys.readouterr().out

"""Reproducibility check (IRB-512): a recorded batch re-grades to the same checks.

`tests/fixtures/example-checkout-latency.bundle.tar.gz` is three runs of the free scripted
agent on the example pack, bundled with `bench bundle`. Re-grading it must reproduce the
bundled `checks.json` exactly. CI runs the same check through the CLI. When a change to the
checks or to the example pack is intended, re-record the fixture (docs/CHECKS.md,
"Reproducibility check").
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("pyarrow")

from replay_bench.bundle import verify_bundle
from replay_bench.cli import main

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = ROOT / "tests" / "fixtures" / "example-checkout-latency.bundle.tar.gz"
PACK = ROOT / "packs" / "example-checkout-latency"


def test_recorded_batch_regrades_identically():
    report = verify_bundle(BUNDLE, PACK)
    assert report.ok, report.to_dict()


def test_cli_verify(capsys):
    assert main(["score", "--verify", str(BUNDLE), "--pack", str(PACK)]) == 0
    assert "re-grading reproduces checks.json" in capsys.readouterr().out

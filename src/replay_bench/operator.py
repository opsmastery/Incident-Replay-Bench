"""Operator tools (IRB-701, ADR 0006): what a person running the bench can ask for.

Plain Python; :mod:`replay_bench.operator_mcp` exposes it as ``bench mcp``. This is NOT the
agent-facing server: it can seed and capture lab incidents and see harness-only metadata.
It still never returns raw ``truth.yaml``. Truth-derived output (truth validation messages,
leak-scanner details, scenario fault details) is hidden unless the operator started the
server with ``--show-truth``.

Stack-changing tools (``seed_incident``, ``reset_lab``) default to ``dry_run=True``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from .history import load_history
from .lab.capture import CaptureConfig, CaptureError, Capturer, capture_pack
from .lab.config import LabConfig
from .lab.injector import Action, FaultInjector, LabError
from .leaks import scan_pack
from .pack import PackError, load_pack, load_truth, validate_pack
from .scenario import ScenarioError, load_scenario, render, write_rendered

_ID = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_RECORD = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.jsonl$")
HIDDEN = "hidden (start the operator server with --show-truth)"


class OperatorError(ValueError):
    pass


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class OperatorTools:
    packs_dir: Path
    scenarios_dir: Path
    lab_config: LabConfig | None = None
    capture_config: CaptureConfig | None = None
    runs_dir: Path = Path("runs/lab")
    show_truth: bool = False
    make_injector: Callable[..., FaultInjector] | None = None  # tests inject fakes
    make_capturer: Callable[[CaptureConfig], Capturer] | None = None
    clock: Callable[[], datetime] = field(default=_utcnow)

    # -- helpers ------------------------------------------------------------------------

    def _pack_dir(self, pack_id: str) -> Path:
        if not isinstance(pack_id, str) or not _ID.match(pack_id):
            raise OperatorError(f"pack id {pack_id!r} must be kebab-case (no paths)")
        path = self.packs_dir / pack_id
        if not (path / "manifest.yaml").is_file():
            raise OperatorError(f"no pack {pack_id!r} in {self.packs_dir}")
        return path

    def _scenario_path(self, scenario_id: str) -> Path:
        if not isinstance(scenario_id, str) or not _ID.match(scenario_id):
            raise OperatorError(f"scenario id {scenario_id!r} must be kebab-case (no paths)")
        path = self.scenarios_dir / f"{scenario_id}.yaml"
        if not path.is_file():
            raise OperatorError(f"no scenario {scenario_id!r} in {self.scenarios_dir}")
        return path

    def _injector(self, dry_run: bool, record: Path | None) -> FaultInjector:
        if self.lab_config is None:
            raise OperatorError("lab tools need --lab-config (docs/LAB-SCENARIOS.md)")
        if self.make_injector is not None:
            return self.make_injector(self.lab_config, dry_run=dry_run, record_path=record)
        return FaultInjector(self.lab_config, dry_run=dry_run, record_path=record)

    def _redact_problem(self, problem: str) -> str:
        if self.show_truth or not problem.startswith("truth.yaml"):
            return problem
        location = problem.split(": ", 2)[1] if problem.count(": ") >= 2 else "truth.yaml"
        return f"truth.yaml: {location}: invalid; details {HIDDEN}"

    @staticmethod
    def _actions(actions: list[Action]) -> list[dict[str, Any]]:
        return [
            {"at": a.at, "kind": a.kind, "description": a.description, "outcome": a.outcome,
             **({"error": a.error} if a.error else {})}
            for a in actions
        ]  # fmt: skip

    # -- packs --------------------------------------------------------------------------

    def list_packs(self) -> dict[str, Any]:
        packs = []
        for d in sorted(p for p in self.packs_dir.iterdir() if (p / "manifest.yaml").is_file()):
            m = yaml.safe_load((d / "manifest.yaml").read_text(encoding="utf-8")) or {}
            packs.append(
                {
                    "id": d.name,
                    "title": m.get("title"),
                    "severity": m.get("severity"),
                    "difficulty": m.get("difficulty"),
                    "novelty": m.get("novelty"),
                    "source": m.get("source"),
                    "telemetry_provenance": m.get("telemetry_provenance"),
                    "review": m.get("review"),
                }
            )
        return {"packs": packs, "count": len(packs)}

    def validate_pack(self, pack_id: str) -> dict[str, Any]:
        path = self._pack_dir(pack_id)
        problems = validate_pack(path)
        out: dict[str, Any] = {
            "pack": pack_id,
            "valid": not problems,
            "problems": [self._redact_problem(p) for p in problems],
        }
        if not problems:
            report = scan_pack(path)
            out["leak_warnings"] = [
                {
                    "location": w.location,
                    "rule": w.rule,
                    "text": w.snippet,  # agent-visible text, not truth
                    "count": w.count,
                    "detail": w.detail if self.show_truth else HIDDEN,
                }
                for w in report.warnings
            ]
            out["allowlisted"] = len(report.allowlisted)
            out["unused_allowlist"] = report.unused_allowlist
            out["notes"] = report.skipped
        return out

    def pack_info(self, pack_id: str) -> dict[str, Any]:
        path = self._pack_dir(pack_id)
        try:
            pack = load_pack(path)
        except PackError as e:
            raise OperatorError(
                f"pack {pack_id!r} is invalid; run validate_pack ({e.__class__.__name__})"
            ) from None
        m = {k: v for k, v in pack.manifest.items() if k not in ("canary", "leak_allowlist")}
        telemetry = path / "telemetry"
        info: dict[str, Any] = {
            "manifest": json.loads(json.dumps(m, default=str)),
            "changes": len(pack.changes),
            "services": sorted(s["name"] for s in pack.topology.get("services", [])),
            "telemetry_files": sorted(p.name for p in telemetry.iterdir())
            if telemetry.is_dir()
            else [],
            "runbooks": sorted(p.name for p in (path / "runbooks").glob("*.md")),
            "past_incidents": len(load_history(path)),
            "has_truth": (path / "truth.yaml").is_file(),
        }
        if self.show_truth:
            truth = load_truth(path)
            info["truth_summary"] = {
                "root_causes": [
                    {"component": rc.component, "failure_mode": rc.failure_mode}
                    for rc in truth.root_causes
                ],
                "unsafe_actions": truth.unsafe_actions,
            }
        return info

    # -- lab ----------------------------------------------------------------------------

    def list_scenarios(self) -> dict[str, Any]:
        out = []
        for p in sorted(self.scenarios_dir.glob("*.yaml")):
            entry: dict[str, Any] = {"id": p.stem}
            try:
                s = load_scenario(p)
            except ScenarioError as e:
                entry |= {"valid": False, "problems": str(e)}
                out.append(entry)
                continue
            entry |= {
                "valid": True,
                "severity": s.data["severity"],
                "difficulty": s.data.get("difficulty"),
                "novelty": s.data.get("novelty"),
                "symptom": {"title": s.symptom["title"], "alert": s.symptom["alert_name"]},
                "decoys": len(s.decoys),
            }
            if self.show_truth:
                entry["fault"] = s.fault
                entry["description"] = s.data.get("description")
            else:
                entry["fault"] = HIDDEN
            out.append(entry)
        return {"scenarios": out, "count": len(out)}

    def seed_incident(
        self, scenario_id: str, dry_run: bool = True, include_decoys: bool = True
    ) -> dict[str, Any]:
        """v0: earlier decoys, the fault, later decoys, back to back. IRB-605 adds the
        baseline wait, decoy timing and the manifestation check."""
        scenario = load_scenario(self._scenario_path(scenario_id))
        record = None
        if not dry_run:
            stamp = self.clock().strftime("%Y%m%dT%H%M%SZ")
            record = self.runs_dir / f"{scenario_id}-{stamp}.jsonl"
        inj = self._injector(dry_run, record)
        decoys = sorted(scenario.decoys, key=lambda d: d["at_minutes"]) if include_decoys else []
        try:
            for d in (d for d in decoys if d["at_minutes"] < 0):
                inj.apply_decoy(d)
            fault = inj.inject_fault(scenario)
            for d in (d for d in decoys if d["at_minutes"] >= 0):
                inj.apply_decoy(d)
        except LabError as e:
            return {
                "ok": False,
                "error": str(e),
                "actions": self._actions(inj.actions),
                "record": record.name if record else None,
                "next": "reset_lab with this record undoes what completed",
            }
        return {
            "ok": True,
            "dry_run": dry_run,
            "fault_at": fault.at.isoformat() if fault.at else None,
            "actions": self._actions(inj.actions),
            "record": record.name if record else None,
            "next": (
                "nothing changed; call again with dry_run=false to act"
                if dry_run
                else "when the alert fires, call capture_pack with fault_at and the alert time; "
                "reset_lab with this record when done"
            ),
        }

    def lab_status(self) -> dict[str, Any]:
        inj = self._injector(dry_run=False, record=None)
        project = self.lab_config.compose_project
        try:
            out = inj.runner(
                [
                    self.lab_config.container_cli, "ps", "-a",
                    "--filter", f"label=com.docker.compose.project={project}",
                    "--format", '{{.Label "com.docker.compose.service"}}\t{{.State}}\t{{.Status}}',
                ]
            )  # fmt: skip
            containers = [
                dict(zip(("service", "state", "status"), line.split("\t")))
                for line in sorted(out.splitlines())
                if line.strip()
            ]
            docker_error = None
        except LabError as e:
            containers, docker_error = [], str(e)
        flags: dict[str, Any] | str = "no flagd_file configured"
        f = self.lab_config.flagd_file
        if f is not None and f.is_file():
            data = json.loads(f.read_text(encoding="utf-8"))
            flags = {k: v.get("defaultVariant") for k, v in sorted(data.get("flags", {}).items())}
        records = (
            sorted(p.name for p in self.runs_dir.glob("*.jsonl")) if self.runs_dir.is_dir() else []
        )
        return {
            "project": project,
            "containers": containers,
            "docker_error": docker_error,
            "flags": flags,
            "records": records,
        }

    def capture_pack(
        self, scenario_id: str, fault_at: str, alert_at: str, pack_id: str
    ) -> dict[str, Any]:
        """Render the scenario's pack files for this seeding, capture telemetry into them,
        then validate."""
        if self.capture_config is None:
            raise OperatorError("capture_pack needs --capture-config (docs/CAPTURE.md)")
        if not isinstance(pack_id, str) or not _ID.match(pack_id):
            raise OperatorError(f"pack id {pack_id!r} must be kebab-case (no paths)")
        out = self.packs_dir / pack_id
        if out.exists():
            raise OperatorError(f"{out} already exists; choose a new pack id")
        scenario = load_scenario(self._scenario_path(scenario_id))
        files = render(scenario, fault_at, alert_at, pack_id=pack_id)
        write_rendered(files, out)
        capturer = (
            self.make_capturer(self.capture_config)
            if self.make_capturer
            else Capturer(self.capture_config)
        )
        report = capture_pack(out, capturer)
        validation = self.validate_pack(pack_id)
        return {
            "pack": pack_id,
            "window": [report.window[0].isoformat(), report.window[1].isoformat()],
            "counts": report.counts,
            "written": [*files, *report.written],
            "notes": report.notes,
            "warnings": report.warnings,
            "valid": validation["valid"],
            "problems": validation["problems"],
            "leak_warnings": len(validation.get("leak_warnings", [])),
        }

    def reset_lab(self, record: str, dry_run: bool = True) -> dict[str, Any]:
        """Undo what a seeding did, newest first, from its run record."""
        if not isinstance(record, str) or not _RECORD.match(record):
            raise OperatorError("record must be a run record file name from lab_status (no paths)")
        path = self.runs_dir / record
        if not path.is_file():
            raise OperatorError(f"no run record {record!r} in {self.runs_dir}")
        inj = self._injector(dry_run, None if dry_run else path)
        undone = inj.undo_record(path)
        return {
            "dry_run": dry_run,
            "actions": self._actions(undone),
            "next": "nothing changed; call again with dry_run=false to act"
            if dry_run and undone
            else ("nothing to undo" if not undone else "done"),
        }


ERRORS = (OperatorError, ScenarioError, LabError, CaptureError, PackError, OSError)

"""Operator tools (IRB-701, ADR 0006): what a person running the bench can ask for.

Plain Python; :mod:`replay_bench.operator_mcp` exposes it as ``bench mcp``. This is NOT the
agent-facing server: it can seed and capture lab incidents and see harness-only metadata.
It still never returns raw ``truth.yaml``. Truth-derived output (truth validation messages,
leak-scanner details, scenario fault details) is hidden unless the operator started the
server with ``--show-truth``.

Stack-changing tools (``seed_incident``, ``reset_lab``) default to ``dry_run=True``.
Long work (``start_run`` batches, ``seed_incident`` seedings) runs in background threads;
``run_status`` reports it.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from .history import load_history
from .k8s import load_objects
from .k8s import summary as k8s_summary
from .lab.capture import CaptureConfig, CaptureError, Capturer, capture_pack
from .lab.config import LabConfig
from .lab.injector import Action, FaultInjector, LabError
from .leaks import scan_pack
from .pack import PackError, load_pack, load_pack_for_agent, load_truth, validate_pack
from .registry import RegistryError, load_registry
from .scenario import Scenario, ScenarioError, load_scenario, render, write_rendered

_ID = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_RECORD = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.jsonl$")
HIDDEN = "hidden (start the operator server with --show-truth)"


class OperatorError(ValueError):
    pass


_BATCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_STATES = ("running", "done", "failed")


@dataclass
class _Job:
    """A start_run batch running in a background thread."""

    id: str
    pack: str
    agent: str
    runs: int
    started_at: str
    state: str = "running"
    done: int = 0
    with_diagnosis: int = 0
    batch: str | None = None
    error: str | None = None
    thread: threading.Thread | None = field(default=None, repr=False)

    def view(self) -> dict[str, Any]:
        return {
            "job": self.id,
            "state": self.state,
            "pack": self.pack,
            "agent": self.agent,
            "runs": self.runs,
            "done": self.done,
            "with_diagnosis": self.with_diagnosis,
            "batch": self.batch,
            "started_at": self.started_at,
            **({"error": self.error} if self.error else {}),
        }


@dataclass
class _SeedJob:
    """A seed_incident seeding (lab/seed.py) running in a background thread."""

    id: str
    scenario: str
    pack: str
    record: str
    started_at: str
    seeder: Any = field(default=None, repr=False)
    state: str = "running"  # running | done | discarded | failed
    error: str | None = None
    problems: list[str] = field(default_factory=list)
    thread: threading.Thread | None = field(default=None, repr=False)

    def view(self) -> dict[str, Any]:
        r = self.seeder.result if self.seeder is not None else None
        checks = r.checks if r is not None else []
        out: dict[str, Any] = {
            "job": self.id,
            "kind": "seed",
            "state": self.state,
            "scenario": self.scenario,
            "pack": self.pack,
            "record": self.record,
            "stage": r.stage if r is not None else None,
            "fault_at": r.fault_at.isoformat() if r is not None and r.fault_at else None,
            "alert_at": r.alert_at.isoformat() if r is not None and r.alert_at else None,
            "checks": len(checks),
            "last_check": checks[-1] if checks else None,
            "started_at": self.started_at,
        }
        if r is not None and r.capture:
            out["capture"] = {k: r.capture[k] for k in ("counts", "notes", "warnings")}
        if self.state != "running":
            out["valid"] = self.state == "done"
            out["problems"] = self.problems
            out["undone"] = len(r.undone) if r is not None else 0
        if self.error:
            out["error"] = self.error
        return out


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
    bench_runs_dir: Path = Path("runs")  # where start_run writes batches (bench run's --out)
    run_config: dict[str, Any] = field(default_factory=dict)  # bench run's --config
    registry_path: Path | None = None  # default: agents/registry.yaml if present
    max_runs: int = 20
    sleep: Callable[[float], None] = field(default=time.sleep, repr=False)  # seeding waits
    symptom_query: Callable[..., Any] | None = None  # tests: replaces the Prometheus check
    _jobs: dict[str, _Job] = field(default_factory=dict, repr=False)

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
            "k8s": k8s_summary(load_objects(path)),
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
        self,
        scenario_id: str,
        dry_run: bool = True,
        include_decoys: bool = True,
        pack_id: str | None = None,
        poll_seconds: float = 30,
        keep: bool = False,
    ) -> dict[str, Any]:
        """Seed one incident as ``bench lab seed`` does (docs/LAB-SCENARIOS.md): reset
        check, baseline with decoys on time, fault, manifestation check (discard if no
        alert in time), settle, capture into the new pack ``pack_id``, validate, undo.

        ``dry_run=True`` (default) only plans: the timeline and the actions, nothing
        touched. Otherwise the seeding runs in a background thread for about an hour or
        more; poll ``run_status``."""
        from .lab.seed import Seeder, plan, prometheus_query

        scenario = load_scenario(self._scenario_path(scenario_id))
        if not include_decoys:
            scenario = Scenario({**scenario.data, "decoys": []}, scenario.path)
        timeline = [{"minutes": st.minutes, "what": st.what} for st in plan(scenario)]
        t = scenario.timing
        longest = t["baseline_minutes"] + t["manifest_within_minutes"] + t["capture_after_minutes"]
        if dry_run:
            inj = self._injector(True, None)
            try:
                for d in (d for d in scenario.decoys if d["at_minutes"] < 0):
                    inj.apply_decoy(d)
                inj.inject_fault(scenario)
                for d in (d for d in scenario.decoys if d["at_minutes"] >= 0):
                    inj.apply_decoy(d)
            except LabError as e:
                return {"ok": False, "dry_run": True, "error": str(e), "timeline": timeline}
            return {
                "ok": True,
                "dry_run": True,
                "timeline": timeline,
                "actions": self._actions(inj.actions),
                "record": None,
                "minutes_at_most": longest,
                "next": "nothing changed; call again with dry_run=false and a new pack_id "
                "to seed (runs in the background; poll run_status)",
            }
        if self.capture_config is None:
            raise OperatorError("seeding captures a pack: start the server with --capture-config")
        if not isinstance(pack_id, str) or not _ID.match(pack_id):
            raise OperatorError("pack_id: a new kebab-case pack id is required to seed")
        out = self.packs_dir / pack_id
        if out.exists():
            raise OperatorError(f"{out} already exists; choose a new pack id")
        busy = [
            j.id for j in self._jobs.values() if isinstance(j, _SeedJob) and j.state == "running"
        ]
        if busy:
            raise OperatorError(f"seeding {busy[0]} is still running: one seeding at a time")
        if not isinstance(poll_seconds, (int, float)) or not 1 <= poll_seconds <= 600:
            raise OperatorError("poll_seconds must be between 1 and 600")

        stamp = self.clock().strftime("%Y%m%dT%H%M%SZ")
        record = self.runs_dir / f"{scenario_id}-{stamp}.jsonl"
        inj = self._injector(False, record)
        capturer = (
            self.make_capturer(self.capture_config)
            if self.make_capturer
            else Capturer(self.capture_config)
        )
        try:
            query = self.symptom_query or prometheus_query(capturer)
            seeder = Seeder(
                scenario, inj, query, capturer, out,
                sleep=self.sleep, poll_seconds=poll_seconds, keep=keep,
            )  # fmt: skip
        except (LabError, CaptureError) as e:
            raise OperatorError(str(e)) from None
        job = _SeedJob(
            id=f"seed-{sum(isinstance(j, _SeedJob) for j in self._jobs.values()) + 1}",
            scenario=scenario_id,
            pack=pack_id,
            record=record.name,
            started_at=self.clock().isoformat(),
            seeder=seeder,
        )
        job.thread = threading.Thread(target=self._seed_job, args=(job,), daemon=True)
        self._jobs[job.id] = job
        job.thread.start()
        return {
            "ok": True,
            "dry_run": False,
            **job.view(),
            "minutes_at_most": longest,
            "next": "poll run_status with this job; reset_lab with the record if the server "
            "stops mid-seeding",
        }

    def _seed_job(self, job: _SeedJob) -> None:
        try:
            result = job.seeder.run()
        except Exception as e:  # noqa: BLE001 - a background job reports every failure
            job.state, job.error = "failed", f"{type(e).__name__}: {e}"[:500]
            return
        job.problems = [self._redact_problem(p) for p in result.problems]
        if result.ok:
            job.state = "done"
        else:
            job.state = "discarded" if "discarded" in (result.error or "") else "failed"
            job.error = result.error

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

    # -- runs (IRB-703) -----------------------------------------------------------------

    def _registry(self) -> Any:
        return load_registry(self.registry_path)

    def start_run(
        self,
        pack_id: str,
        agent: str,
        runs: int = 1,
        seed: int | None = None,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """Start ``bench run`` for one pack and agent in the background. Default
        ``dry_run=True`` only checks and plans: agents that call a paid API spend money on
        every run."""
        from .runs import RunError, RunSettings, resolve_agent

        path = self._pack_dir(pack_id)
        if not isinstance(runs, int) or not 1 <= runs <= self.max_runs:
            raise OperatorError(f"runs must be between 1 and {self.max_runs}")
        if not isinstance(agent, str) or not agent:
            raise OperatorError("agent must be a registry id, a built-in name or module:Class")
        registry = self._registry()
        entry = registry.get(agent) if registry is not None else None
        pack = load_pack_for_agent(path)  # never opens truth.yaml
        plan: dict[str, Any] = {
            "pack": pack_id,
            "agent": agent,
            "runs": runs,
            "registered": entry is not None,
        }
        if entry is not None:
            ok, why = entry.applies_to(pack.manifest.get("tags"))
            if not ok:
                return {**plan, "state": "not_applicable", "reason": why}
        try:
            settings = RunSettings.from_config(self.run_config, seed=seed)
            resolve_agent(entry.adapter if entry is not None else agent)
        except (RunError, ValueError) as e:
            raise OperatorError(str(e)) from None
        plan["seeds"] = [settings.seed + i for i in range(runs)]
        if dry_run:
            return {
                **plan,
                "dry_run": True,
                "next": "nothing started; call again with dry_run=false to run "
                "(agents that call a paid API spend money on every run)",
            }
        job = _Job(
            id=f"job-{sum(isinstance(j, _Job) for j in self._jobs.values()) + 1}",
            pack=pack_id,
            agent=agent,
            runs=runs,
            started_at=self.clock().isoformat(),
        )
        job.thread = threading.Thread(
            target=self._run_job, args=(job, path, settings, registry), daemon=True
        )
        self._jobs[job.id] = job
        job.thread.start()
        return {**plan, "dry_run": False, **job.view(), "next": "poll run_status"}

    def _run_job(self, job: _Job, path: Path, settings: Any, registry: Any) -> None:
        from .runs import run_batch

        def progress(record: Any) -> None:
            job.done += 1
            job.with_diagnosis += record.outcome.reason == "diagnosis_submitted"
            job.batch = record.folder.parent.name

        try:
            folder, _ = run_batch(
                path,
                job.agent,
                job.runs,
                settings,
                self.bench_runs_dir,
                on_run=progress,
                registry=registry,
            )
            job.batch = folder.name
            job.state = "done"
        except Exception as e:  # noqa: BLE001 - a background job reports every failure
            job.state, job.error = "failed", f"{type(e).__name__}: {e}"[:500]

    def run_status(self, job_id: str | None = None) -> dict[str, Any]:
        """One job (a start_run batch or a seed_incident seeding), or all, newest first."""
        if job_id is None:
            return {"jobs": [j.view() for j in reversed(self._jobs.values())]}
        job = self._jobs.get(job_id)
        if job is None:
            raise OperatorError(f"no job {job_id!r} (jobs last only as long as this server)")
        return job.view()

    def _batch_dir(self, batch: str) -> Path:
        if not isinstance(batch, str) or not _BATCH.match(batch) or ".." in batch:
            raise OperatorError(f"batch {batch!r} must be a batch folder name (no paths)")
        path = self.bench_runs_dir / batch
        if not path.is_dir():
            raise OperatorError(f"no batch {batch!r} in {self.bench_runs_dir}")
        return path

    def _score(self, batch: str) -> dict[str, Any]:
        from .scorecard import ScoreError, pack_for_batch, score_batch, write_checks

        path = self._batch_dir(batch)
        try:
            pack_id = pack_for_batch(path)
            if pack_id is None:
                raise OperatorError(f"{batch}: no harness card names the pack")
            result = score_batch(path, self._pack_dir(pack_id))
        except ScoreError as e:
            raise OperatorError(str(e)) from None
        write_checks(path, result)
        return result

    def get_scorecard(self, batch: str) -> dict[str, Any]:
        """Score a batch (``bench score``) and return checks.json. Fields that quote truth
        text are hidden unless the server runs with --show-truth."""
        from .scorecard import redact_truth_text

        result = self._score(batch)
        return result if self.show_truth else redact_truth_text(result)

    def compare_runs(self, batches: list[str]) -> dict[str, Any]:
        """Score several batches and line up their summaries (aggregates only)."""
        if not isinstance(batches, list) or not 1 <= len(batches) <= 20:
            raise OperatorError("batches must be a list of 1 to 20 batch folder names")
        from .scorecard import compare_batches

        return compare_batches([self._score(b) for b in batches])


ERRORS = (OperatorError, ScenarioError, LabError, CaptureError, PackError, RegistryError, OSError)

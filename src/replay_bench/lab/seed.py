"""``bench lab seed``: one seeding of a scenario, start to finish (IRB-605).

The steps, each recorded in the run record:

1. **reset check**: the symptom must *not* already hold. A lab that is already failing
   can't give a clean baseline, so the seeding stops before touching anything.
2. **baseline**: wait ``baseline_minutes`` of healthy traffic, applying each decoy with a
   negative ``at_minutes`` at its time.
3. **inject** the fault.
4. **manifestation check**: evaluate ``symptom.check`` (PromQL) every ``poll_seconds``
   until it has held for ``for_minutes``; that moment is the alert (the pack's ``t0``).
   Decoys with ``at_minutes >= 0`` go in on schedule meanwhile. If the alert has not fired
   ``manifest_within_minutes`` after the fault, the seeding is **discarded**: everything is
   undone and no pack is written.
5. **settle**: keep the fault in for ``capture_after_minutes`` after the alert.
6. **capture** into a new pack folder (render, then ``capture_pack``), then
   ``pack validate``.
7. **undo** every action (unless ``keep``), so the next seeding starts clean.

Time comes from the injector's clock and waiting from ``sleep``; both are injectable, so
the whole flow runs in tests without a lab. Operator-side only: it writes ``truth.yaml``
(from the scenario: known by construction) and is never imported by ``bench serve``.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from ..scenario import Scenario, render, write_rendered
from .capture import CaptureError, Capturer, capture_pack
from .injector import Action, FaultInjector, LabError

Query = Callable[[str, datetime], "float | None"]


@dataclass
class Step:
    """One planned step of a seeding, ``minutes`` after the baseline starts."""

    minutes: float
    what: str


@dataclass
class SeedResult:
    ok: bool
    stage: str  # reset | baseline | inject | manifest | settle | capture | validate | done
    fault_at: datetime | None = None
    alert_at: datetime | None = None
    pack: Path | None = None
    checks: list[dict[str, Any]] = field(default_factory=list)
    actions: list[Action] = field(default_factory=list)
    undone: list[Action] = field(default_factory=list)
    capture: dict[str, Any] | None = None
    problems: list[str] = field(default_factory=list)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        def iso(dt: datetime | None) -> str | None:
            return dt.isoformat() if dt else None

        return {
            "ok": self.ok,
            "stage": self.stage,
            "fault_at": iso(self.fault_at),
            "alert_at": iso(self.alert_at),
            "pack": str(self.pack) if self.pack else None,
            "checks": self.checks,
            "actions": [
                {"kind": a.kind, "description": a.description, "outcome": a.outcome, "at": a.at}
                for a in self.actions
            ],
            "undone": len(self.undone),
            "capture": self.capture,
            "problems": self.problems,
            "error": self.error,
        }


def prometheus_query(capturer: Capturer) -> Query:
    """An instant-query function for the symptom check, through the capture config's
    Prometheus (same auth). Returns the largest value of the result, or ``None`` when the
    expression has no value (an empty vector is normal for a healthy ratio)."""
    url = capturer.config.prometheus_url
    if not url:
        raise CaptureError("the manifestation check needs prometheus_url in the capture config")

    def query(promql: str, at: datetime) -> float | None:
        data = capturer._call(
            "prometheus", f"{url}/api/v1/query", {"query": promql, "time": at.timestamp()}
        )
        if not isinstance(data, dict) or data.get("status") != "success":
            raise CaptureError(f"prometheus query failed: {data!r:.200}")
        result = data["data"].get("result")
        if data["data"].get("resultType") == "scalar":
            values = [result[1]] if result else []
        else:
            values = [s["value"][1] for s in result or [] if "value" in s]
        nums = [float(v) for v in values if not math.isnan(float(v))]
        return max(nums) if nums else None

    return query


def check_holds(check: dict[str, Any], value: float | None) -> bool:
    if value is None:
        return False
    if "above" in check and not value > check["above"]:
        return False
    return not ("below" in check and not value < check["below"])


def plan(scenario: Scenario) -> list[Step]:
    """The seeding's timeline, in minutes from the start of the baseline."""
    t = scenario.timing
    base = t["baseline_minutes"]
    check = scenario.symptom["check"]
    steps = [Step(0, "reset check: the symptom must not hold yet")]
    steps += [
        Step(base + d["at_minutes"], f"decoy: {d['type']} on {d['service']}: {d['description']}")
        for d in scenario.decoys
    ]
    fault = scenario.fault
    steps.append(Step(base, f"inject fault: {fault['kind']} on {fault['target']}"))
    steps.append(
        Step(
            base,
            f"manifestation check every poll until it holds for {check['for_minutes']} min; "
            f"discard if no alert by +{t['manifest_within_minutes']} min",
        )
    )
    steps.append(
        Step(
            base + t["manifest_within_minutes"],
            f"latest alert; then settle {t['capture_after_minutes']} min, capture, validate, undo",
        )
    )
    return sorted(steps, key=lambda s: s.minutes)


class Seeder:
    def __init__(
        self,
        scenario: Scenario,
        injector: FaultInjector,
        query: Query,
        capturer: Capturer,
        out: str | Path,
        sleep: Callable[[float], None] = time.sleep,
        poll_seconds: float = 30,
        keep: bool = False,
        validate: Callable[[Path], list[str]] | None = None,
    ) -> None:
        if injector.dry_run:
            raise LabError("seeding acts on the lab; use plan() for a dry run")
        if poll_seconds <= 0:
            raise LabError("poll_seconds must be > 0")
        self.scenario = scenario
        self.inj = injector
        self.query = query
        self.capturer = capturer
        self.out = Path(out)
        self.sleep = sleep
        self.poll = poll_seconds
        self.keep = keep
        self.validate = validate or _validate
        self.result = SeedResult(ok=False, stage="reset")

    # -- helpers ------------------------------------------------------------------------

    def _now(self) -> datetime:
        return self.inj.clock()

    def _wait_until(self, when: datetime, decoys: list[dict[str, Any]], fault_at: datetime) -> None:
        """Sleep until ``when``, applying each decoy in ``decoys`` that falls due (removed
        from the list as applied)."""
        while True:
            now = self._now()
            due = [d for d in decoys if fault_at + timedelta(minutes=d["at_minutes"]) <= now]
            for d in due:
                decoys.remove(d)
                self.inj.apply_decoy(d)
            if now >= when:
                return
            upcoming = [fault_at + timedelta(minutes=d["at_minutes"]) for d in decoys]
            nxt = min([when, *(u for u in upcoming if u > now)])
            self.sleep(max((nxt - now).total_seconds(), 0.001))

    def _check(self, at: datetime) -> bool:
        check = self.scenario.symptom["check"]
        value = self.query(check["promql"], at)
        holds = check_holds(check, value)
        self.result.checks.append({"at": at.isoformat(), "value": value, "holds": holds})
        self.inj.note("check", f"symptom check {value!r}: {'holds' if holds else 'does not hold'}")
        return holds

    def _finish(self, ok: bool, stage: str, error: str | None = None) -> SeedResult:
        r = self.result
        r.ok, r.stage, r.error = ok, stage, error
        if not self.keep or not ok:
            try:
                r.undone = self.inj.undo_all()
            except LabError as e:
                r.error = (r.error + "; " if r.error else "") + f"undo failed: {e}"
                r.ok = False
        r.actions = list(self.inj.actions)
        return r

    # -- the seeding --------------------------------------------------------------------

    def run(self) -> SeedResult:
        s, t = self.scenario, self.scenario.timing
        check = s.symptom["check"]
        if self.out.exists():
            return self._finish(False, "reset", f"{self.out} already exists; choose a new pack id")
        try:
            start = self._now()
            if self._check(start):
                return self._finish(
                    False, "reset", "the symptom already holds: reset the lab before seeding"
                )

            self.result.stage = "baseline"
            planned_fault = start + timedelta(minutes=t["baseline_minutes"])
            decoys = sorted(s.decoys, key=lambda d: d["at_minutes"])
            self._wait_until(
                planned_fault, [d for d in decoys if d["at_minutes"] < 0], planned_fault
            )

            self.result.stage = "inject"
            fault_at = self.inj.inject_fault(s).at or self._now()
            self.result.fault_at = fault_at
            later = [d for d in decoys if d["at_minutes"] >= 0]

            self.result.stage = "manifest"
            deadline = fault_at + timedelta(minutes=t["manifest_within_minutes"])
            need = timedelta(minutes=check["for_minutes"])
            since: datetime | None = None
            alert_at = None
            while True:
                now = self._now()
                if self._check(now):
                    since = since or now
                    if now - since >= need:
                        alert_at = now
                        break
                else:
                    since = None
                if now >= deadline:
                    break
                self._wait_until(min(now + timedelta(seconds=self.poll), deadline), later, fault_at)
            if alert_at is None:
                return self._finish(
                    False,
                    "manifest",
                    f"no alert within {t['manifest_within_minutes']} min of the fault: "
                    "seeding discarded",
                )
            self.result.alert_at = alert_at

            self.result.stage = "settle"
            self._wait_until(
                alert_at + timedelta(minutes=t["capture_after_minutes"]), later, fault_at
            )

            self.result.stage = "capture"
            files = render(s, fault_at, alert_at, pack_id=self.out.name)
            write_rendered(files, self.out)
            self.result.pack = self.out
            report = capture_pack(self.out, self.capturer)
            self.result.capture = {
                "counts": report.counts,
                "written": [*files, *report.written],
                "notes": report.notes,
                "warnings": report.warnings,
            }

            self.result.stage = "validate"
            problems = self.validate(self.out)
            self.result.problems = problems
            if problems:
                return self._finish(False, "validate", "the captured pack does not validate")
        except (LabError, CaptureError, ValueError, OSError) as e:
            return self._finish(False, self.result.stage, str(e))
        return self._finish(True, "done")


def _validate(pack: Path) -> list[str]:
    from ..pack import validate_pack

    return validate_pack(pack)

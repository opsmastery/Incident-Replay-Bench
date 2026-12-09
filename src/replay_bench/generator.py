"""Scenario-to-telemetry generator: `bench pack generate` (IRB-109, ADR 0004).

A telemetry scenario (docs/TELEMETRY-SCENARIOS.md) lists services with a baseline
(traffic, latency, errors, CPU, extra gauges, call graph) and time-bounded *effects*. An
effect is anything that changes the telemetry for a while: the fault, a red herring, a
mitigation. The generator does not know which effect is the cause, and it writes only the
pack's ``telemetry/`` folder, never ``truth.yaml``: for a reconstructed public pack the truth
still comes from the postmortem (invariant 7).

The scenario file names the cause, so it is harness-side: the generator refuses to read one
from inside the pack it writes to, where an agent could see it.

Output is deterministic: one seeded ``random.Random``, lists iterated in file order, so the
same scenario and seed give byte-identical Parquet files.

Operator-side only; ``bench serve`` never imports this module.
"""

from __future__ import annotations

import json
import math
import random
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yaml

from .schema import schema_problems
from .telemetry_layout import write_table

BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
TELEMETRY_FILES = ("metrics.parquet", "logs.parquet", "traces.parquet", "events.json")
_DURATION = re.compile(r"^(\d+(?:\.\d+)?)(s|m|h)$")
_OFFSET = re.compile(r"^([+-]?)(\d+(?:\.\d+)?)(s|m|h)$")
_UNIT = {"s": 1, "m": 60, "h": 3600}


class GeneratorError(ValueError):
    """The scenario is invalid or the output location is unsafe."""


def duration(value: str) -> timedelta:
    m = _DURATION.match(value)
    if not m:
        raise GeneratorError(f"bad duration {value!r} (use e.g. 30s, 5m, 1h)")
    return timedelta(seconds=float(m.group(1)) * _UNIT[m.group(2)])


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class Effect:
    service: str
    at: datetime
    until: datetime | None
    ramp: timedelta
    recover: timedelta
    spec: dict[str, Any]

    def strength(self, t: datetime) -> float:
        """0 before ``at``, ramping to 1, held until ``until``, then decaying over ``recover``."""
        if t < self.at:
            return 0.0
        if self.until is not None and t >= self.until:
            if self.recover <= timedelta(0):
                return 0.0
            left = 1 - (t - self.until) / self.recover
            return max(0.0, left) * self._ramp(self.until)
        return self._ramp(t)

    def active(self, t: datetime) -> bool:
        """Between ``at`` and ``until``, ignoring ramp and recovery (for ``set`` values)."""
        return self.at <= t and (self.until is None or t < self.until)

    def _ramp(self, t: datetime) -> float:
        if self.ramp <= timedelta(0):
            return 1.0
        return min(1.0, (t - self.at) / self.ramp)


@dataclass
class TelemetryScenario:
    data: dict[str, Any]
    t0: datetime
    start: datetime
    end: datetime
    step: timedelta
    seed: int
    services: dict[str, dict[str, Any]] = field(default_factory=dict)
    effects: list[Effect] = field(default_factory=list)

    def when(self, value: str) -> datetime:
        return resolve_time(value, self.t0)


def resolve_time(value: str, t0: datetime) -> datetime:
    """ISO 8601 with a zone, or an offset from t0 such as ``-22m`` or ``+1.5h``."""
    m = _OFFSET.match(str(value))
    if m:
        sign = -1 if m.group(1) == "-" else 1
        return t0 + sign * timedelta(seconds=float(m.group(2)) * _UNIT[m.group(3)])
    from .pack import parse_aware_ts

    try:
        return parse_aware_ts(value)
    except ValueError as e:
        raise GeneratorError(f"bad time {value!r}: {e} (ISO with a zone, or e.g. -22m)") from e


def parse_scenario(data: Any, seed: int | None = None) -> TelemetryScenario:
    """Validate a loaded scenario mapping; raise GeneratorError listing every problem."""
    problems = schema_problems("scenario", "telemetry-scenario", data)
    if problems:
        raise GeneratorError("; ".join(problems))
    if _OFFSET.match(str(data["t0"])):
        raise GeneratorError("t0 must be an absolute ISO timestamp")
    t0 = resolve_time(data["t0"], datetime(1970, 1, 1, tzinfo=timezone.utc))
    win = data["window"]
    sc = TelemetryScenario(
        data=data,
        t0=t0,
        start=t0 - timedelta(minutes=win["before_minutes"]),
        end=t0 + timedelta(minutes=win["after_minutes"]),
        step=duration(win.get("step", "1m")),
        seed=data.get("seed", 0) if seed is None else seed,
    )
    errors: list[str] = []
    for s in data["services"]:
        if s["name"] in sc.services:
            errors.append(f"service {s['name']!r} is listed twice")
        sc.services[s["name"]] = s
    for s in data["services"]:
        for callee in s.get("calls", []):
            if callee not in sc.services:
                errors.append(f"service {s['name']!r} calls unknown service {callee!r}")
    if not errors:
        errors += _cycles(sc.services)

    def known(where: str, name: str) -> None:
        if name not in sc.services:
            errors.append(f"{where}: unknown service {name!r}")

    for i, e in enumerate(data.get("effects", [])):
        known(f"effects[{i}]", e["service"])
        try:
            eff = Effect(
                service=e["service"],
                at=sc.when(e["at"]),
                until=sc.when(e["until"]) if "until" in e else None,
                ramp=duration(e.get("ramp", "0s")),
                recover=duration(e.get("recover", "0s")),
                spec=e,
            )
        except GeneratorError as err:
            errors.append(f"effects[{i}]: {err}")
            continue
        if eff.until is not None and eff.until <= eff.at:
            errors.append(f"effects[{i}]: until must be after at")
        gauges = {g["metric"] for g in sc.services.get(e["service"], {}).get("gauges", [])}
        for metric in [*e.get("gauges", {}), *e.get("set", {})]:
            if metric not in gauges:
                errors.append(
                    f"effects[{i}]: {e['service']} has no gauge {metric!r} (declare it first)"
                )
        sc.effects.append(eff)
    for key in ("logs", "events", "alerts"):
        for i, item in enumerate(data.get(key, [])):
            if key != "events":
                known(f"{key}[{i}]", item["service"])
            for tkey in ("at", "resolved"):
                if tkey in item:
                    try:
                        sc.when(item[tkey])
                    except GeneratorError as err:
                        errors.append(f"{key}[{i}].{tkey}: {err}")
    for i, item in enumerate(data.get("background_logs", [])):
        if item["service"] != "*":
            known(f"background_logs[{i}]", item["service"])
    if errors:
        raise GeneratorError("; ".join(errors))
    return sc


def _cycles(services: dict[str, dict[str, Any]]) -> list[str]:
    state: dict[str, int] = {}

    def visit(name: str, path: list[str]) -> str | None:
        if state.get(name) == 1:
            return " -> ".join([*path, name])
        if state.get(name) == 2:
            return None
        state[name] = 1
        for callee in services[name].get("calls", []):
            found = visit(callee, [*path, name])
            if found:
                return found
        state[name] = 2
        return None

    for name in services:
        found = visit(name, [])
        if found:
            return [f"call graph has a cycle: {found}"]
    return []


def load_telemetry_scenario(path: str | Path, seed: int | None = None) -> TelemetryScenario:
    try:
        data = yaml.safe_load(Path(path).read_text())
    except (OSError, yaml.YAMLError) as e:
        raise GeneratorError(f"cannot read {path}: {e}") from e
    return parse_scenario(data, seed)


class _World:
    """Per-step state: own and effective latency, error ratio, traffic, per service."""

    def __init__(self, sc: TelemetryScenario, rng: random.Random):
        self.sc = sc
        self.rng = rng
        self.noise = float(sc.data.get("noise", 0.05))
        traffic = sc.data.get("traffic", {})
        self.peak = traffic.get("peak_hour")
        self.amplitude = traffic.get("amplitude", 0.0)
        self.width = traffic.get("width_hours", 2.5)

    def effects(self, service: str, t: datetime):
        for e in self.sc.effects:
            if e.service == service:
                s = e.strength(t)
                if s > 0:
                    yield e, s

    def traffic(self, service: str, t: datetime) -> float:
        mult = 1.0
        if self.peak is not None:
            hour = t.hour + t.minute / 60
            d = min(abs(hour - self.peak), 24 - abs(hour - self.peak))
            mult += self.amplitude * math.exp(-(d**2) / (2 * self.width**2))
        for e, s in self.effects(service, t):
            if "traffic_x" in e.spec:
                mult *= 1 + (e.spec["traffic_x"] - 1) * s
        return mult

    def step(self, t: datetime) -> dict[str, dict[str, float]]:
        """Own latency (s), effective latency, own and effective error ratio, per service."""
        out: dict[str, dict[str, float]] = {}

        def visit(name: str) -> dict[str, float]:
            if name in out:
                return out[name]
            svc = self.sc.services[name]
            own = svc.get("latency_ms", 50) / 1000
            err = svc.get("error_ratio", 0.001)
            for e, s in self.effects(name, t):
                own *= 1 + (e.spec.get("latency_x", 1) - 1) * s
                err += e.spec.get("error_ratio", 0) * s
            own = max(0.0001, own * (1 + self.rng.gauss(0, self.noise)))
            err = min(1.0, max(0.0, err))
            eff_lat, ok = own, 1 - err
            for callee in svc.get("calls", []):
                child = visit(callee)
                eff_lat += child["latency"]
                ok *= 1 - child["errors"]
            out[name] = {"own": own, "latency": eff_lat, "own_errors": err, "errors": 1 - ok}
            return out[name]

        for name in self.sc.services:
            visit(name)
        return out


def _steps(sc: TelemetryScenario):
    t = sc.start
    while t <= sc.end:
        yield t
        t += sc.step


def make_telemetry(sc: TelemetryScenario) -> dict[str, list[dict[str, Any]]]:
    """All rows for metrics, logs, traces and events, in a deterministic order."""
    rng = random.Random(sc.seed)
    world = _World(sc, rng)
    metrics: list[dict[str, Any]] = []
    logs: list[dict[str, Any]] = []
    traces: list[dict[str, Any]] = []
    counters: dict[tuple, float] = {}
    step_s = sc.step.total_seconds()

    def add(t, name, kind, value, service, labels):
        labels = {"service": service, **labels}
        metrics.append(
            {
                "timestamp": t,
                "metric": name,
                "type": kind,
                "value": round(value, 6),
                "service": service,
                "labels": labels,
            }
        )

    def bump(t, name, service, inc, **labels):
        key = (name, service, tuple(sorted(labels.items())))
        counters[key] = counters.get(key, 0.0) + inc
        add(t, name, "counter", counters[key], service, labels)

    for t in _steps(sc):
        state = world.step(t)
        for name, svc in sc.services.items():
            st = state[name]
            rps = svc.get("rps", 0)
            if rps > 0:
                n = rps * world.traffic(name, t) * step_s
                errors = n * st["errors"]
                bump(t, "http_server_requests_total", name, n - errors, code="2xx")
                bump(t, "http_server_requests_total", name, errors, code="5xx")
                lat = st["latency"]
                for le in BUCKETS:
                    z = (math.log(le) - math.log(lat)) / 0.5
                    share = 0.5 * (1 + math.erf(z / math.sqrt(2)))
                    bump(
                        t,
                        "http_server_request_duration_seconds_bucket",
                        name,
                        n * share,
                        le=str(le),
                    )
                bump(t, "http_server_request_duration_seconds_bucket", name, n, le="+Inf")
                bump(t, "http_server_request_duration_seconds_sum", name, n * lat)
                bump(t, "http_server_request_duration_seconds_count", name, n)
            cpu = svc.get("cpu", 0.2)
            if cpu is not None:
                for e, s in world.effects(name, t):
                    cpu += e.spec.get("cpu", 0) * s
                cpu = min(1.0, max(0.0, cpu + rng.gauss(0, world.noise * 0.2)))
                add(t, "process_cpu_utilization", "gauge", cpu, name, {})
            for g in svc.get("gauges", []):
                value = g["baseline"]
                for e, s in world.effects(name, t):
                    value += e.spec.get("gauges", {}).get(g["metric"], 0) * s
                for e in sc.effects:
                    if e.service == name and e.active(t) and g["metric"] in e.spec.get("set", {}):
                        value = e.spec["set"][g["metric"]]
                value += rng.gauss(0, g.get("noise", 0))
                if g.get("integer"):
                    value = float(round(value))
                add(t, g["metric"], "gauge", value, name, dict(g.get("labels", {})))
            for _ in range(svc.get("traces_per_step", 0)):
                start = t + timedelta(seconds=rng.uniform(0, step_s * 0.8))
                trace_id = f"{rng.getrandbits(128):032x}"
                _span(sc, world, rng, state, traces, trace_id, None, name, start, root=True)

    for item in sc.data.get("background_logs", []):
        targets = list(sc.services) if item["service"] == "*" else [item["service"]]
        every = duration(item["every"])
        t = sc.start
        while t <= sc.end:
            for name in targets:
                at = t + timedelta(seconds=rng.uniform(0, every.total_seconds()))
                logs.append(_log(at, name, item.get("severity", "INFO"), item["body"]))
            t += every
    for e in sc.effects:
        for line in e.spec.get("logs", []):
            every = duration(line["every"])
            floor = line.get("min_strength", 0.1)
            t = e.at
            while t <= sc.end:
                s = e.strength(t)
                if s >= floor and rng.random() < s:
                    at = t + timedelta(seconds=rng.uniform(0, every.total_seconds()))
                    logs.append(_log(at, e.service, line.get("severity", "ERROR"), line["body"]))
                t += every
    for item in sc.data.get("logs", []):
        at = sc.when(item["at"])
        gap = duration(item.get("every", "20s"))
        for i in range(item.get("repeat", 1)):
            logs.append(
                _log(at + i * gap, item["service"], item.get("severity", "INFO"), item["body"])
            )

    events = [_event(sc, item) for item in sc.data.get("events", [])]
    for a in sc.data.get("alerts", []):
        base = {"source": "alarm", "type": "Alert", "service": a["service"]}
        base["severity"] = a.get("severity", "page")
        events.append(
            {"timestamp": _iso(sc.when(a["at"])), "message": f"{a['name']} firing", **base}
        )
        if "resolved" in a:
            events.append(
                {
                    "timestamp": _iso(sc.when(a["resolved"])),
                    "message": f"{a['name']} resolved",
                    **base,
                }
            )

    def in_window(ts: datetime) -> bool:
        return sc.start <= ts <= sc.end

    logs = sorted((r for r in logs if in_window(r["timestamp"])), key=lambda r: r["timestamp"])
    traces = [r for r in traces if in_window(r["start_time"]) and r["end_time"] <= sc.end]
    events = sorted(
        (e for e in events if in_window(resolve_time(e["timestamp"], sc.t0))),
        key=lambda e: e["timestamp"],
    )
    return {"metrics": metrics, "logs": logs, "traces": traces, "events": events}


def _log(at: datetime, service: str, severity: str, body: str) -> dict[str, Any]:
    return {
        "timestamp": at,
        "service": service,
        "severity": severity,
        "body": body,
        "labels": {"service": service, "level": severity.lower()},
        "trace_id": None,
        "span_id": None,
    }


def _event(sc: TelemetryScenario, item: dict[str, Any]) -> dict[str, Any]:
    out = {"timestamp": _iso(sc.when(item["at"])), "source": item["source"]}
    for key in ("type", "object", "service", "severity"):
        if key in item:
            out[key] = item[key]
    out["message"] = item["message"]
    return out


def _span(sc, world, rng, state, rows, trace_id, parent, name, start, root=False) -> tuple:
    """Write one span and its callees; return (end, failed)."""
    svc = sc.services[name]
    st = state[name]
    span_id = f"{rng.getrandbits(64):016x}"
    own = st["own"] * rng.lognormvariate(0, 0.25)
    cursor = start + timedelta(milliseconds=1)
    failed = rng.random() < st["own_errors"]
    message = None
    if failed:
        message = "error"
        for e, _s in world.effects(name, start):
            message = e.spec.get("span_error", message)
    for callee in svc.get("calls", []):
        end, child_failed = _span(sc, world, rng, state, rows, trace_id, span_id, callee, cursor)
        cursor = end + timedelta(milliseconds=1)
        if child_failed and not failed:
            failed, message = True, f"{callee}: upstream error"
    end = cursor + timedelta(seconds=own)
    rows.append(
        {
            "trace_id": trace_id,
            "span_id": span_id,
            "parent_span_id": parent,
            "service": name,
            "name": svc.get("operation", "GET /" if root else f"{name} call"),
            "kind": svc.get("span_kind", "server"),
            "start_time": start,
            "end_time": end,
            "duration_ms": round((end - start).total_seconds() * 1000, 3),
            "status_code": "error" if failed else "ok",
            "status_message": message,
            "attributes": {},
        }
    )
    return end, failed


@dataclass
class GenerateReport:
    out: Path
    rows: dict[str, int]
    t0: datetime
    start: datetime
    end: datetime


def generate(
    scenario: str | Path, out: str | Path, *, seed: int | None = None, force: bool = False
) -> GenerateReport:
    """Write ``out/telemetry/`` from a scenario file. Never touches anything else in ``out``.

    If ``out`` has a manifest, its telemetry window must match the scenario's; nothing is
    written otherwise.
    """
    scenario, out = Path(scenario), Path(out)
    if scenario.resolve().is_relative_to(out.resolve()):
        raise GeneratorError(
            f"{scenario} is inside {out}: the scenario names the cause, and everything in a "
            "pack except truth.yaml is agent-visible; keep it outside the pack"
        )
    sc = load_telemetry_scenario(scenario, seed)
    manifest = out / "manifest.yaml"
    if manifest.exists():
        try:
            data = yaml.safe_load(manifest.read_text()) or {}
        except yaml.YAMLError as e:
            raise GeneratorError(f"cannot read {manifest}: {e}") from e
        mismatch = window_mismatch(sc.t0, sc.start, sc.end, data)
        if mismatch:
            raise GeneratorError(mismatch)
    tel = out / "telemetry"
    existing = [f for f in TELEMETRY_FILES if (tel / f).exists()]
    if existing and not force:
        raise GeneratorError(f"{tel} already has {', '.join(existing)} (pass --force to replace)")
    rows = make_telemetry(sc)
    tel.mkdir(parents=True, exist_ok=True)
    for table in ("metrics", "logs", "traces"):
        write_table(table, rows[table], tel / f"{table}.parquet")
    (tel / "events.json").write_text(json.dumps(rows["events"], indent=2) + "\n")
    return GenerateReport(
        out=out,
        rows={k: len(v) for k, v in rows.items()},
        t0=sc.t0,
        start=sc.start,
        end=sc.end,
    )


def window_mismatch(sc_t0: datetime, start: datetime, end: datetime, manifest: dict) -> str | None:
    """Compare the generated window with a pack manifest's; a message if they differ."""
    from .telemetry_layout import telemetry_window

    win = telemetry_window(manifest)
    if win is None:
        return None
    if win != (start, end):
        return (
            f"manifest window {_iso(win[0])}..{_iso(win[1])} differs from the scenario's "
            f"{_iso(start)}..{_iso(end)} (t0 {_iso(sc_t0)})"
        )
    return None

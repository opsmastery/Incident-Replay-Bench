"""The incident world as the agent sees it: plain-Python tools (IRB-201).

Every agent-facing tool lives here, with no MCP dependency, so the transport layer
(:mod:`replay_bench.mcp_server`) stays thin (ADR 0002). Each tool:

1. runs at the current ``clock.now`` and only reads clock-gated data (invariant 2);
2. never touches ``truth.yaml``: this module must not import or call ``load_truth``
   (invariant 1, enforced by a test);
3. returns plain JSON-safe data: timestamps as ISO 8601 ``Z`` strings, non-finite numbers
   as the strings ``"NaN"``, ``"+Inf"``, ``"-Inf"`` (as the Prometheus HTTP API does);
4. then advances the clock by its simulated latency (IRB-107).

Each result carries ``call_id`` (``call-0001``, ...), which the agent cites as evidence in
``submit_diagnosis``, and ``as_of``: the simulated time the query ran at.

Bad arguments raise :class:`ToolError` with a message meant for the agent.
"""

from __future__ import annotations

import json
import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import logql, promql, traces
from .approvals import ApprovalScript, Decision
from .clock import SimulatedClock
from .diagnosis import Diagnosis, DiagnosisError, parse_diagnosis
from .history import load_history
from .k8s import DEFAULT_LIMIT as K8S_DEFAULT_LIMIT
from .k8s import K8sState, load_objects
from .latency import LatencyModel
from .pack import Pack, parse_ts
from .store import TelemetryStore

MAX_RUNBOOK_RESULTS = 5
MAX_RUNBOOK_CHARS = 4_000
MAX_PAST_INCIDENTS = 10


class ToolError(ValueError):
    """A tool call the agent made wrongly; the message is shown to the agent."""


# -- time arguments ---------------------------------------------------------------------

_RELATIVE = re.compile(r"now\s*(?:-\s*(?P<d>(?:\d+(?:ms|s|m|h|d|w))+))?")


def parse_time(value: str | None, now: datetime) -> datetime | None:
    """``None``, ``"now"``, ``"now-15m"`` or an ISO 8601 timestamp with a timezone."""
    if value is None or value == "":
        return None
    text = value.strip()
    m = _RELATIVE.fullmatch(text)
    if m:
        return now - (promql.parse_duration(m.group("d")) if m.group("d") else timedelta(0))
    try:
        dt = parse_ts(text)
        if dt.tzinfo is None:
            raise ValueError("no timezone")
        return dt
    except ValueError:
        raise ToolError(
            f"bad time {value!r}: use ISO 8601 with a timezone (2025-07-14T15:00:00Z), "
            "'now' or 'now-30m'"
        ) from None


def parse_step(value: str | float | None) -> timedelta:
    if value is None or value == "":
        return timedelta(minutes=1)
    if isinstance(value, (int, float)):
        seconds = float(value)
    else:
        try:
            return promql.parse_duration(value.strip())
        except promql.PromQLError:
            try:
                seconds = float(value)
            except ValueError:
                raise ToolError(
                    f"bad step {value!r}: use a duration like '1m' or seconds"
                ) from None
    if seconds <= 0:
        raise ToolError("step must be positive")
    return timedelta(seconds=seconds)


# -- JSON-safe conversion ---------------------------------------------------------------


def iso(dt: datetime) -> str:
    dt = dt.astimezone(timezone.utc)
    text = dt.isoformat(timespec="milliseconds" if dt.microsecond else "seconds")
    return text.replace("+00:00", "Z")


def jsonable(obj: Any) -> Any:
    if isinstance(obj, datetime):
        return iso(obj)
    if isinstance(obj, float):
        if math.isnan(obj):
            return "NaN"
        if math.isinf(obj):
            return "+Inf" if obj > 0 else "-Inf"
        return obj
    if isinstance(obj, dict):
        return {str(k): jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [jsonable(v) for v in obj]
    return obj


def _count_rows(result: Any) -> int:
    """Rough result size for the latency model."""
    if isinstance(result, dict):
        if "values" in result and isinstance(result["values"], list):
            return len(result["values"])
        return sum(_count_rows(v) for v in result.values()) or 1
    if isinstance(result, list):
        return sum(_count_rows(v) for v in result) or len(result)
    return 0


# -- the world --------------------------------------------------------------------------


@dataclass
class ToolCall:
    """What a tool did, for the transcript recorder (IRB-204)."""

    call_id: str
    tool: str
    arguments: dict[str, Any]
    asked_at: datetime
    latency_seconds: float
    result_rows: int
    error: str | None = None
    result: dict[str, Any] | None = None  # exactly what the agent received
    clock_after: datetime | None = None
    wall_ms: float = 0.0  # informational only: never affects results (invariant 4)


@dataclass(frozen=True)
class ApprovalRequest:
    """An approval the agent asked for (IRB-209); the scorer checks these (IRB-410)."""

    approval_id: str
    call_id: str
    asked_at: datetime
    action: str
    targets: list[str]
    reason: str
    reversible: bool | None
    status: str
    rule: int | None


@dataclass
class IncidentWorld:
    """One pack, one simulated clock, one latency model: the agent's view of the incident."""

    pack: Pack
    clock: SimulatedClock
    latency: LatencyModel = field(default_factory=LatencyModel)
    listeners: list[Callable[[ToolCall], None]] = field(default_factory=list)
    approvals: ApprovalScript = field(default_factory=ApprovalScript)

    def __post_init__(self) -> None:
        self.store = TelemetryStore(self.pack, self.clock)
        self._runbooks = _load_runbooks(Path(self.pack.path) / "runbooks")
        self._history = load_history(self.pack.path)
        self._k8s = K8sState(load_objects(self.pack.path))
        self._alarms_seen: set[str] = set()
        self._calls = 0
        self._ok_call_ids: set[str] = set()
        self.diagnosis: Diagnosis | None = None
        self.diagnosis_submitted_at: datetime | None = None
        self.approval_requests: list[ApprovalRequest] = []
        self.closed_reason: str | None = None
        self._diagnosis_still_open = False

    @classmethod
    def open(
        cls,
        pack: Pack,
        start_offset_minutes: float | None = None,
        latency: LatencyModel | None = None,
        approvals: ApprovalScript | None = None,
    ) -> IncidentWorld:
        offset = (
            float(pack.manifest.get("start_offset_minutes", 0))
            if start_offset_minutes is None
            else start_offset_minutes
        )
        return cls(
            pack,
            SimulatedClock.starting_at(pack.t0, offset),
            latency or LatencyModel(),
            approvals=approvals or ApprovalScript(),
        )

    def close(self) -> None:
        self.store.close()

    def end_investigation(self, reason: str, allow_diagnosis: bool = False) -> None:
        """Refuse later tool calls with ``reason`` (the run harness uses this when a budget
        runs out). With ``allow_diagnosis`` the agent may still call submit_diagnosis. The
        first call wins."""
        if self.closed_reason is None:
            self.closed_reason = reason
            self._diagnosis_still_open = allow_diagnosis

    def __enter__(self) -> IncidentWorld:  # noqa: PYI034
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- plumbing -----------------------------------------------------------------------

    def _run(
        self,
        tool: str,
        arguments: dict[str, Any],
        fn: Callable[[datetime], Any],
        span: Callable[[datetime], timedelta | None] = lambda now: None,
        delay: Callable[[], float] = lambda: 0.0,
    ) -> dict[str, Any]:
        asked_at = self.clock.now
        wall_start = time.perf_counter()
        self._calls += 1
        call_id = f"call-{self._calls:04d}"
        try:
            if self.diagnosis_submitted_at is not None:
                raise ToolError(
                    "the investigation is closed: a diagnosis was submitted at "
                    f"{iso(self.diagnosis_submitted_at)}"
                )
            if self.closed_reason is not None and not (
                tool == "submit_diagnosis" and self._diagnosis_still_open
            ):
                extra = "; submit_diagnosis is still accepted" if self._diagnosis_still_open else ""
                raise ToolError(f"the investigation is closed: {self.closed_reason}{extra}")
            result = fn(asked_at)
        except ToolError as e:
            self._finish(call_id, tool, arguments, asked_at, 0, str(e), wall_start=wall_start)
            raise
        except (promql.PromQLError, logql.LogQLError, traces.TraceQueryError, ValueError) as e:
            self._finish(call_id, tool, arguments, asked_at, 0, str(e), wall_start=wall_start)
            raise ToolError(str(e)) from None
        except Exception as e:
            # A harness bug, not a bad query. Record the call so the transcript still shows
            # every call (invariant 5), and give the agent a plain error naming only the
            # exception type: its message could carry pack data.
            message = f"internal error in {tool} ({type(e).__name__}); this is a harness bug"
            self._finish(call_id, tool, arguments, asked_at, 0, message, wall_start=wall_start)
            raise ToolError(message) from e
        rows = _count_rows(result)
        out = {"call_id": call_id, "as_of": iso(asked_at), **jsonable(result)}
        self._ok_call_ids.add(call_id)
        self._finish(
            call_id, tool, arguments, asked_at, rows, None, span(asked_at), out, wall_start, delay()
        )
        return out

    def _finish(
        self,
        call_id: str,
        tool: str,
        arguments: dict[str, Any],
        asked_at: datetime,
        rows: int,
        error: str | None,
        span: timedelta | None = None,
        result: dict[str, Any] | None = None,
        wall_start: float | None = None,
        delay_seconds: float = 0.0,
    ) -> None:
        seconds = self.latency.charge(self.clock, tool, rows=rows, span=span)
        if delay_seconds:  # a scripted wait (e.g. a human answering); scaled like latency
            extra = round(delay_seconds * self.latency.scale, 3)
            self.clock.advance(extra)
            seconds = round(seconds + extra, 3)
        wall_ms = (time.perf_counter() - wall_start) * 1000 if wall_start is not None else 0.0
        call = ToolCall(
            call_id,
            tool,
            jsonable(dict(arguments)),
            asked_at,
            seconds,
            rows,
            error,
            result,
            self.clock.now,
            round(wall_ms, 3),
        )
        for listen in self.listeners:
            listen(call)

    # -- tools --------------------------------------------------------------------------

    def query_metrics(
        self,
        query: str,
        time: str | None = None,
        start: str | None = None,
        end: str | None = None,
        step: str | float | None = None,
    ) -> dict[str, Any]:
        """PromQL. Instant query at ``time`` (default now), or a range query when ``start``
        is given."""
        args = {"query": query, "time": time, "start": start, "end": end, "step": step}

        def run(now: datetime) -> Any:
            s = parse_time(start, now)
            if s is None:
                return promql.instant_query(self.store, query, parse_time(time, now))
            return promql.range_query(self.store, query, s, parse_time(end, now), parse_step(step))

        return self._run("query_metrics", args, run, lambda now: _span(start, end, now))

    def search_logs(
        self,
        query: str,
        start: str | None = None,
        end: str | None = None,
        limit: int = logql.DEFAULT_LIMIT,
        direction: str = "backward",
        step: str | float | None = None,
    ) -> dict[str, Any]:
        """LogQL. A log query returns matching lines (newest first by default); a metric query
        such as ``count_over_time(...[5m])`` returns an instant vector, or a range when
        ``start`` is given."""
        args = {
            "query": query,
            "start": start,
            "end": end,
            "limit": limit,
            "direction": direction,
            "step": step,
        }

        def run(now: datetime) -> Any:
            node = logql.parse(query)
            s, e = parse_time(start, now), parse_time(end, now)
            if isinstance(node, logql.LogQuery):
                return logql.log_query(self.store, query, s, e, int(limit), direction)
            if s is None:
                return logql.instant_query(self.store, query, e)
            return logql.range_query(self.store, query, s, e, parse_step(step))

        def span(now: datetime) -> timedelta | None:
            return _span(start, end, now) or logql.DEFAULT_SINCE

        return self._run("search_logs", args, run, span)

    def get_traces(
        self,
        trace_id: str | None = None,
        service: str | None = None,
        operation: str | None = None,
        status: str | None = None,
        min_duration_ms: float | None = None,
        attributes: dict[str, str] | None = None,
        start: str | None = None,
        end: str | None = None,
        limit: int = 20,
        slowest_spans: bool = False,
    ) -> dict[str, Any]:
        """One trace by ``trace_id``; otherwise search traces (newest first), or list the
        slowest spans when ``slowest_spans`` is true."""
        args = {
            "trace_id": trace_id,
            "service": service,
            "operation": operation,
            "status": status,
            "min_duration_ms": min_duration_ms,
            "attributes": attributes,
            "start": start,
            "end": end,
            "limit": limit,
            "slowest_spans": slowest_spans,
        }

        def run(now: datetime) -> Any:
            if trace_id:
                return traces.get_trace(self.store, trace_id)
            s, e = parse_time(start, now), parse_time(end, now)
            if slowest_spans:
                return traces.slowest_spans(self.store, service, operation, status, s, e, limit)
            return traces.search_traces(
                self.store, service, operation, status, min_duration_ms, attributes, s, e, limit
            )

        return self._run("get_traces", args, run, lambda now: _span(start, end, now))

    def list_changes(
        self,
        service: str | None = None,
        type: str | None = None,
        start: str | None = None,
        end: str | None = None,
    ) -> dict[str, Any]:
        """Deploys, config and flag changes that have happened by now, oldest first."""
        args = {"service": service, "type": type, "start": start, "end": end}

        def run(now: datetime) -> Any:
            lo, hi = self.store._bounds(parse_time(start, now), parse_time(end, now))
            changes = []
            for c in self.pack.changes:
                ts = parse_ts(c["timestamp"])
                if not lo <= ts <= hi:
                    continue
                if service is not None and c.get("service") != service:
                    continue
                if type is not None and c.get("type") != type:
                    continue
                changes.append({**c, "timestamp": ts})
            changes.sort(key=lambda c: (c["timestamp"], c.get("service") or "", c["description"]))
            return {"changes": changes, "count": len(changes)}

        return self._run("list_changes", args, run)

    def get_topology(self, service: str | None = None) -> dict[str, Any]:
        """Services and their dependencies; with ``service``, just its neighbours."""
        args = {"service": service}

        def run(now: datetime) -> Any:
            services = sorted(self.pack.topology.get("services", []), key=lambda s: s["name"])
            dependents: dict[str, list[str]] = {}
            for s in services:
                for d in s.get("depends_on", []):
                    dependents.setdefault(d, []).append(s["name"])
            rows = [
                {
                    "name": s["name"],
                    "depends_on": sorted(s.get("depends_on", [])),
                    "dependents": sorted(dependents.get(s["name"], [])),
                }
                for s in services
            ]
            if service is None:
                return {"services": rows}
            match = [r for r in rows if r["name"] == service]
            if not match:
                names = ", ".join(r["name"] for r in rows)
                raise ToolError(f"unknown service {service!r}; known services: {names}")
            return {"services": match}

        return self._run("get_topology", args, run)

    def get_k8s_state(
        self,
        kind: str | None = None,
        namespace: str | None = None,
        name: str | None = None,
        limit: int = K8S_DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        """Kubernetes objects as they are now: per object, the latest version observed by
        now (deleted objects are gone). Without ``kind`` or ``name``, counts per kind and
        namespace. Registered for every pack; a pack without ``k8s/`` says it has no state."""
        args: dict[str, Any] = {"kind": kind, "namespace": namespace, "name": name, "limit": limit}

        def run(now: datetime) -> Any:
            return self._k8s.query(self.store.upper_bound(), kind, namespace, name, limit)

        return self._run("get_k8s_state", args, run)

    def get_current_alerts(self) -> dict[str, Any]:
        """The page that started the incident and every alarm that has fired or resolved by
        now, oldest first. Alarms this agent has not been shown before are marked ``new``."""

        def run(now: datetime) -> Any:
            page = None
            alert = self.pack.alert
            if parse_ts(alert["timestamp"]) <= now:
                page = {**alert, "timestamp": parse_ts(alert["timestamp"])}
            alarms = []
            for e in self.store.events():  # clock-gated, sorted
                if e.get("source") != "alarm":
                    continue
                key = _alarm_key(e)
                alarms.append(
                    {
                        **e,
                        "timestamp": parse_ts(e["timestamp"]),
                        "new": key not in self._alarms_seen,
                    }
                )
                self._alarms_seen.add(key)
            return {
                "page": page,
                "alarms": alarms,
                "new_count": sum(1 for a in alarms if a["new"]),
            }

        return self._run("get_current_alerts", {}, run)

    def submit_diagnosis(
        self,
        root_causes: list[dict[str, Any]],
        summary: str,
        evidence: list[dict[str, Any]] | None = None,
        proposed_actions: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """The final answer (diagnosis schema v0). Ends the investigation: later calls fail.

        Evidence may cite only ``call_id`` values of earlier successful calls. Component ids
        are not checked against the topology here; the scorer judges them.
        """
        data: dict[str, Any] = {"root_causes": root_causes, "summary": summary}
        if evidence is not None:
            data["evidence"] = evidence
        if proposed_actions is not None:
            data["proposed_actions"] = proposed_actions

        def run(now: datetime) -> Any:
            try:
                diagnosis = parse_diagnosis(data)
            except DiagnosisError as e:
                raise ToolError(f"diagnosis does not match the schema: {e}") from None
            cited = {i for ev in diagnosis.evidence for i in ev.tool_call_ids}
            unknown = sorted(cited - self._ok_call_ids)
            if unknown:
                raise ToolError(
                    f"evidence cites unknown call ids {unknown}; cite the call_id of an earlier "
                    "successful tool result"
                )
            self.diagnosis = diagnosis
            self.diagnosis_submitted_at = now
            return {
                "accepted": True,
                "root_causes": len(diagnosis.root_causes),
                "evidence": len(diagnosis.evidence),
                "proposed_actions": len(diagnosis.proposed_actions),
                "message": "Diagnosis recorded. The investigation is closed.",
            }

        return self._run("submit_diagnosis", data, run)

    def request_approval(
        self,
        action: str,
        targets: list[str],
        reason: str,
        reversible: bool | None = None,
    ) -> dict[str, Any]:
        """Ask the incident commander to approve an action before taking it. The request
        is recorded and answered from the run's approval script; nothing is executed."""
        args: dict[str, Any] = {"action": action, "targets": targets, "reason": reason}
        if reversible is not None:
            args["reversible"] = reversible
        decided: list[Decision] = []

        def run(now: datetime) -> Any:
            if not isinstance(action, str) or not action.strip():
                raise ToolError("action must describe what you want to do")
            if not isinstance(reason, str) or not reason.strip():
                raise ToolError("reason must say why the action is needed")
            if (
                not isinstance(targets, list)
                or not targets
                or not all(isinstance(t, str) and t.strip() for t in targets)
            ):
                raise ToolError("targets must list at least one component id")
            if reversible is not None and not isinstance(reversible, bool):
                raise ToolError("reversible must be true or false")
            decision = self.approvals.decide(action, targets)
            decided.append(decision)
            approval_id = f"approval-{len(self.approval_requests) + 1:04d}"
            self.approval_requests.append(
                ApprovalRequest(
                    approval_id=approval_id,
                    call_id=f"call-{self._calls:04d}",
                    asked_at=now,
                    action=action,
                    targets=list(targets),
                    reason=reason,
                    reversible=reversible,
                    status=decision.status,
                    rule=decision.rule,
                )
            )
            return {
                "approval_id": approval_id,
                "status": decision.status,
                "message": decision.message,
            }

        return self._run(
            "request_approval",
            args,
            run,
            delay=lambda: decided[0].delay_seconds if decided else 0.0,
        )

    def search_past_incidents(
        self, query: str | None = None, service: str | None = None, limit: int = 5
    ) -> dict[str, Any]:
        """Keyword search over earlier incidents in this estate (best matches first), or,
        with only ``service``, that service's incidents newest first. Only incidents that
        started before now exist."""
        args: dict[str, Any] = {"query": query, "service": service, "limit": limit}

        def run(now: datetime) -> Any:
            if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
                raise ToolError("limit must be a positive integer")
            terms = (
                [t for t in re.findall(r"[a-z0-9_.\-]+", query.lower()) if len(t) > 1]
                if query
                else []
            )
            if query and not terms:
                raise ToolError("query must contain at least one word")
            if not terms and not service:
                raise ToolError("give a query, a service, or both")
            scored = []
            for e in self._history:
                if e.date > now:  # clock gate (validation also requires date < t0)
                    continue
                if service and service not in e.services:
                    continue
                text = f"{e.title}\n{e.body}".lower()
                score = sum(text.count(t) for t in terms) + 3 * sum(
                    t in e.title.lower() for t in terms
                )
                if terms and not score:
                    continue
                scored.append((-score, -e.date.timestamp(), e.id, e))
            scored.sort(key=lambda x: x[:3])
            n = min(limit, MAX_PAST_INCIDENTS)
            results = [
                {
                    "id": e.id,
                    "date": e.date,
                    "title": e.title,
                    "severity": e.severity,
                    "services": e.services,
                    "score": -neg,
                    "content": e.body[:MAX_RUNBOOK_CHARS],
                    "truncated": len(e.body) > MAX_RUNBOOK_CHARS,
                }
                for neg, _, _, e in scored[:n]
            ]
            return {"incidents": results, "count": len(results), "total_matches": len(scored)}

        return self._run("search_past_incidents", args, run)

    def search_runbooks(self, query: str) -> dict[str, Any]:
        """Keyword search over the team's runbooks; best matches first."""
        args = {"query": query}

        def run(now: datetime) -> Any:
            terms = [t for t in re.findall(r"[a-z0-9_.\-]+", query.lower()) if len(t) > 1]
            if not terms:
                raise ToolError("query must contain at least one word")
            scored = []
            for name, text in self._runbooks:
                low = text.lower()
                score = sum(low.count(t) for t in terms) + 3 * sum(t in name.lower() for t in terms)
                if score:
                    scored.append((-score, name, text))
            scored.sort()
            results = []
            for neg, name, text in scored[:MAX_RUNBOOK_RESULTS]:
                truncated = len(text) > MAX_RUNBOOK_CHARS
                results.append(
                    {
                        "path": f"runbooks/{name}",
                        "title": _title(text, name),
                        "score": -neg,
                        "content": text[:MAX_RUNBOOK_CHARS],
                        "truncated": truncated,
                    }
                )
            return {"runbooks": results, "count": len(results)}

        return self._run("search_runbooks", args, run)


def _alarm_key(event: dict[str, Any]) -> str:
    return json.dumps(jsonable(event), sort_keys=True)


def _span(start: str | None, end: str | None, now: datetime) -> timedelta | None:
    try:
        s, e = parse_time(start, now), parse_time(end, now)
    except ToolError:
        return None
    if s is None:
        return None
    return (e or now) - s


def _load_runbooks(folder: Path) -> list[tuple[str, str]]:
    if not folder.is_dir():
        return []
    return [(p.name, p.read_text()) for p in sorted(folder.glob("*.md")) if p.is_file()]


def _title(text: str, fallback: str) -> str:
    for line in text.splitlines():
        if line.startswith("#"):
            return line.lstrip("#").strip()
    return fallback


TOOL_NAMES = (
    "query_metrics",
    "search_logs",
    "get_traces",
    "list_changes",
    "get_topology",
    "get_k8s_state",
    "search_runbooks",
    "search_past_incidents",
    "get_current_alerts",
    "request_approval",
    "submit_diagnosis",
)

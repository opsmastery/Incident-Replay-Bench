"""``bench pack import itbench``: an ITBench-Lite SRE snapshot to an incident pack (IRB-505b).

ITBench-Lite (Hugging Face ``ibm-research/ITBench-Lite``, Apache 2.0) ships each SRE
scenario as a folder of raw exports from an OpenTelemetry Demo cluster with an injected
fault. The layout and its quirks are in ``docs/IMPORTERS-SPIKE.md``. This module maps one
scenario folder onto the pack format:

==============================  =================================================
ITBench file                    pack file
==============================  =================================================
``alerts/alerts_at_*.json``     ``alert.json`` (first paging alert after the fault's onset, sets ``t0``);
                                every alert seen firing, as ``alarm`` events
``metrics/pod_*_raw.tsv``       ``telemetry/metrics.parquet`` (service from pod)
``metrics/service_*_raw.tsv``   ``telemetry/metrics.parquet``
``otel_logs_raw.tsv``           ``telemetry/logs.parquet``
``otel_traces_raw.tsv``         ``telemetry/traces.parquet``; service edges become
                                ``topology.json``
``k8s_events_raw.tsv``          ``telemetry/events.json`` (one per event uid);
                                deployment scaling becomes ``changes.json``
``k8s_objects_raw.tsv``         ``k8s/objects.jsonl`` (see :func:`k8s_objects`);
                                ConfigMap data changes become ``changes.json``
``ground_truth.yaml``           ``truth.yaml`` (see :func:`truth_from_ground_truth`)
==============================  =================================================

Mechanical only: every truth field is copied or derived from ``ground_truth.yaml``, never
written by hand (invariant 7). The pack is ``review: pending`` until a second reviewer
checks the mapping.

TSV timestamps carry no zone; ITBench alert times are UTC (``Z``) and the TSVs line up
with them, so TSV times are read as UTC. Dict-shaped columns are Python literals, parsed
with :func:`ast.literal_eval`, never ``eval``. Operator-side: never imported by
``bench serve``.
"""

from __future__ import annotations

import ast
import csv
import json
import math
import re
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from . import k8s
from .canary import make_canary
from .telemetry_layout import write_table

DATASET_URL = "https://huggingface.co/datasets/ibm-research/ITBench-Lite"
DEFAULT_SNAPSHOT = "v0.2-B96DF826-4BB2-4B62-97AB-6D84254C53D7"
# Prometheus housekeeping alerts that are always on; they never start an incident.
ALWAYS_ON_ALERTS = frozenset({"Watchdog", "InfoInhibitor"})
SPAN_KIND = {
    "client": "client",
    "server": "server",
    "internal": "internal",
    "producer": "producer",
    "consumer": "consumer",
}
SPAN_STATUS = {"error": "error", "ok": "ok", "unset": "unset"}
COUNTER_SUFFIXES = ("_total", "_count", "_sum", "_bucket")
# Kubernetes kinds that belong to the fault injector, hidden by ``hide_fault_objects``.
FAULT_KIND = k8s.FAULT_KIND
FAULT_NAMESPACES = k8s.FAULT_NAMESPACES
WATCH_TYPES = frozenset({"ADDED", "MODIFIED", "DELETED"})
_POD = re.compile(r"^(?P<svc>.+?)-[a-z0-9]{6,10}-[a-z0-9]{5}$")
_STATEFUL = re.compile(r"^(?P<svc>.+)-\d+$")
_SNAPSHOT_TIME = re.compile(r"alerts_at_(\d{4}-\d\d-\d\dT\d\d-\d\d-\d\d)")
_STATE_TIME = re.compile(r"alerts_in_alerting_state_(\d{4}-\d\d-\d\d)T(\d\d)(\d\d)(\d\d)")


class ImportError_(ValueError):
    """The scenario folder is missing something or is not ITBench-shaped."""


@dataclass
class ImportReport:
    pack: Path
    t0: datetime
    rows: dict[str, int] = field(default_factory=dict)
    hidden_events: int = 0
    hidden_objects: int = 0
    withheld_objects: int = 0
    review: list[str] = field(default_factory=list)
    fault_onset: datetime | None = None
    repeated_samples: int = 0


# ---------------------------------------------------------------- parsing helpers


def parse_ts(value: str) -> datetime:
    """A TSV timestamp (``2025-12-15 17:29:22.148794667``, no zone) as aware UTC.
    Nanoseconds are cut to microseconds."""
    text = value.strip().replace("T", " ").rstrip("Z")
    if "." in text:
        head, frac = text.split(".", 1)
        text = f"{head}.{frac[:6].ljust(6, '0')}"  # 3.10 needs 6 digits
    dt = datetime.fromisoformat(text)
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def parse_zulu(value: str) -> datetime:
    """An alert time (``2025-12-15T17:57:06.824140828Z``) as aware UTC."""
    return parse_ts(value)


def literal_dict(value: str) -> dict[str, str]:
    """A Python-literal dict column as ``{str: str}``; anything else gives ``{}``."""
    if not value or not value.strip():
        return {}
    return dict(_literal_items(value))


@lru_cache(maxsize=65536)
def _literal_items(value: str) -> tuple[tuple[str, str], ...]:
    # Label sets repeat on every sample of a series, so parsing each distinct one once
    # makes a scenario import minutes faster.
    try:
        data = ast.literal_eval(value)
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        return ()
    if not isinstance(data, dict):
        return ()
    return tuple((str(k), "" if v is None else str(v)) for k, v in data.items())


def read_tsv(path: Path) -> Iterator[dict[str, str]]:
    """Rows of a ClickHouse TSV export; quoted fields may span lines."""
    csv.field_size_limit(1 << 30)
    with path.open(newline="", encoding="utf-8") as f:
        yield from csv.DictReader(f, delimiter="\t")


def service_of_pod(pod: str) -> str:
    """The workload name behind a pod: ``ad-554b849958-fcl25`` → ``ad``,
    ``kafka-0`` → ``kafka``."""
    for pattern in (_POD, _STATEFUL):
        m = pattern.match(pod)
        if m:
            return m.group("svc")
    return pod


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _metric_type(name: str) -> str:
    return "counter" if name.endswith(COUNTER_SUFFIXES) else "gauge"


def _labels(tags: dict[str, str], service: str | None) -> dict[str, str]:
    """Labels with ``service`` set to the emitting service. The scraper's own ``service``
    label (e.g. the kubelet or collector) moves to ``scrape_service``."""
    out = dict(tags)
    scraped = out.pop("service", None)
    if scraped and scraped != service:
        out["scrape_service"] = scraped
    if service:
        out["service"] = service
    return out


# ---------------------------------------------------------------- alerts


def _snapshot_time(path: Path) -> datetime | None:
    m = _SNAPSHOT_TIME.search(path.name)
    if m:
        day, clock = m.group(1).split("T")
        stamp = f"{day}T{clock.replace('-', ':')}"
    else:
        m = _STATE_TIME.search(path.name)
        if not m:
            return None
        stamp = f"{m.group(1)}T{m.group(2)}:{m.group(3)}:{m.group(4)}"
    return datetime.fromisoformat(stamp).replace(tzinfo=timezone.utc)


def alert_files(scenario: Path) -> list[Path]:
    """Alert snapshots, oldest first. Most scenarios have per-minute ``alerts_at_*.json``
    under ``alerts/``; some have only one ``alerts_in_alerting_state_*.json``, under
    ``alerts/`` or at the top level, which is used only when there is nothing else."""
    folders = [scenario / "alerts", scenario]
    per_minute = [p for d in folders if d.is_dir() for p in d.glob("alerts_at_*.json")]
    found = per_minute or [
        p for d in folders if d.is_dir() for p in d.glob("alerts_in_alerting_state_*.json")
    ]
    return sorted(
        (p for p in found if _snapshot_time(p)), key=lambda p: (_snapshot_time(p), p.name)
    )


def load_ground_truth(path: Path) -> dict[str, Any]:
    """``ground_truth.yaml``, unwrapped from the Kubernetes-style envelope some scenarios
    use (``apiVersion``, ``kind: GroundTruth``, the content under ``spec``)."""
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ImportError_(f"{path.name}: not a mapping")
    if data.get("kind") == "GroundTruth" and isinstance(data.get("spec"), dict):
        return data["spec"]
    return data


def _alert_service(labels: dict[str, Any]) -> str | None:
    for key in ("service_name", "service", "job"):
        if labels.get(key):
            return str(labels[key])
    return None


def firing_alerts(scenario: Path) -> list[dict[str, Any]]:
    """Each alert the first time a snapshot shows it firing, oldest first. Always-on and
    ``severity: none`` alerts are dropped."""
    seen: dict[tuple, dict[str, Any]] = {}
    for path in alert_files(scenario):
        at = _snapshot_time(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        state_file = isinstance(data, dict)  # one capture, possibly long after the alert began
        if state_file:
            data = (data.get("data") or {}).get("alerts") or []
        for alert in data if isinstance(data, list) else []:
            labels = alert.get("labels") or {}
            name = labels.get("alertname")
            if alert.get("state") != "firing" or not name or name in ALWAYS_ON_ALERTS:
                continue
            if labels.get("severity") == "none":
                continue
            service = _alert_service(labels)
            key = (name, service, alert.get("activeAt"))
            if key in seen:
                continue
            ann = alert.get("annotations") or {}
            seen[key] = {
                "timestamp": _active_at(alert, at) if state_file else at,
                "name": str(name),
                "service": service,
                "severity": labels.get("severity"),
                "summary": str(ann.get("summary") or ann.get("description") or name).strip(),
                "labels": {
                    k: str(v)
                    for k, v in sorted(labels.items())
                    if k not in ("alertname", "severity")
                },
            }
    return sorted(seen.values(), key=lambda a: (a["timestamp"], a["name"], a["service"] or ""))


def app_namespaces(gt: dict[str, Any]) -> frozenset[str]:
    """The namespaces the ground truth's groups live in, minus the fault injector's."""
    found = {
        str(g["namespace"])
        for g in gt.get("groups") or []
        if isinstance(g, dict) and g.get("namespace")
    }
    return frozenset(found - FAULT_NAMESPACES) or frozenset({"otel-demo"})


def _active_at(alert: dict[str, Any], fallback: datetime) -> datetime:
    """When a state-file alert became active, no later than the capture itself."""
    try:
        return min(parse_zulu(str(alert["activeAt"])), fallback)
    except (KeyError, ValueError):
        return fallback


def _root_patterns(gt: dict[str, Any]) -> tuple[list[str], list[str]]:
    """``(root, near)``: name patterns of the groups the fault sits in (``root_cause`` or
    the fault's entity), and of the groups one propagation hop away from them."""
    groups = [g for g in gt.get("groups") or [] if isinstance(g, dict) and g.get("id")]
    faults = [f for f in gt.get("fault") or [] if isinstance(f, dict)]
    root_ids = {g["id"] for g in groups if g.get("root_cause")}
    root_ids |= {g["id"] for g in groups for f in faults if _fault_matches(f, g)}
    near_ids = {
        str(p.get("target"))
        for p in gt.get("propagations") or []
        if isinstance(p, dict) and p.get("source") in root_ids
    } - root_ids
    for alias in gt.get("aliases") or []:  # an alias of a nearby group is nearby too
        if isinstance(alias, list) and near_ids & set(alias):
            near_ids |= set(alias) - root_ids
    by_id = {g["id"]: g for g in groups}
    root = [p for i in sorted(root_ids) for p in _filters(by_id[i]) or [i]]
    near = [p for i in sorted(near_ids) if i in by_id for p in _filters(by_id[i])]
    return root, near


def _name_matches(patterns: list[str], name: str) -> bool:
    for p in patterns:
        try:
            if re.match(p, name):
                return True
        except re.error:
            if name == p or name.startswith(p + "-"):
                return True
    return False


def fault_onset(
    gt: dict[str, Any],
    events: list[dict[str, Any]],
    spans: list[dict[str, Any]],
    since: datetime | None = None,
) -> datetime | None:
    """The first sign of the fault: the earliest Kubernetes event on an object of the
    fault's own groups, a rollout (``ScalingReplicaSet``) of a workload one propagation hop
    away or named as a fault entity (a flag change makes the service restart), or the
    earliest error span from a service in or one hop from the fault's groups. None when
    nothing shows up. Signs before ``since`` (the first telemetry row) are ignored: the
    lab deploys every workload before recording starts, and those events are setup, not
    the fault. Operator-side: it reads the ground truth, and only ever moves ``t0`` later."""
    root, near = _root_patterns(gt)
    entities = [
        re.escape(str((f.get("entity") or {}).get("name")))
        for f in gt.get("fault") or []
        if isinstance(f, dict) and (f.get("entity") or {}).get("name")
    ]
    found: list[datetime] = []
    for e in events:
        obj = str(e.get("object") or "")
        name = obj.split("/", 1)[-1]
        rollout = str(e.get("message") or "").startswith("ScalingReplicaSet")
        if obj and (
            _name_matches(root, name)
            or (rollout and _name_matches(near + [rf"{n}\b" for n in entities], name))
        ):
            found.append(parse_ts(e["timestamp"]))
    for s in spans:
        service = s["service"]
        # pod-shaped filters (``ad-.*``) name a service's pods: try the name as a pod prefix
        if s["status_code"] == "error" and (
            _name_matches(root + near, service) or _name_matches(root + near, service + "-")
        ):
            found.append(s["start_time"])
    found = [t for t in found if since is None or t >= since]
    return min(found) if found else None


def entry_alert(
    alerts: list[dict[str, Any]], gt: dict[str, Any], onset: datetime | None = None
) -> dict[str, Any]:
    """The alert that pages: the first firing alert the ground truth lists as an expected
    symptom (``alerts[].id``) on the service it names, else with that name anywhere, else
    the first in an application namespace, else the first. Cluster housekeeping alerts
    (Prometheus, the kubelet) fire too, but nobody is paged for them.

    With ``onset``, only alerts that first fire at or after it count (when any do): the
    lab's alerts flap on background noise before the fault, and an incident that starts
    there shows the agent nothing of the cause."""
    if onset is not None:
        after = [a for a in alerts if a["timestamp"] >= onset]
        alerts = after or alerts
    groups = {g.get("id"): g for g in gt.get("groups") or [] if isinstance(g, dict)}
    listed = [a for a in gt.get("alerts") or [] if isinstance(a, dict)]
    pairs = {
        (str(a.get("id")), _entity_name(f))
        for a in listed
        for f in _filters(groups.get(a.get("group_id")) or {})
    }
    for a in alerts:
        if (a["name"], a["service"]) in pairs:
            return a
    expected = {str(a.get("id")) for a in listed}
    for a in alerts:
        if a["name"] in expected:
            return a
    for a in alerts:
        if a["labels"].get("namespace") not in (None, "prometheus", "kube-system"):
            return a
    return alerts[0]


# ---------------------------------------------------------------- telemetry


def _in_window(ts: datetime, window: tuple[datetime, datetime]) -> bool:
    return window[0] <= ts <= window[1]


def metric_rows(scenario: Path, window: tuple[datetime, datetime]) -> list[dict[str, Any]]:
    rows = []
    for path in sorted((scenario / "metrics").glob("*_raw.tsv")):
        is_pod = path.name.startswith("pod_")
        for r in read_tsv(path):
            try:
                ts = parse_ts(r["timestamp"])
                value = float(r["value"])
            except (KeyError, ValueError):
                continue
            if not math.isfinite(value) or not _in_window(ts, window):
                continue
            tags = literal_dict(r.get("tags", ""))
            if is_pod:
                service = service_of_pod(r.get("pod_name") or tags.get("pod", ""))
            else:
                service = r.get("service_name") or tags.get("service_name") or None
            if r.get("bucket_le") and "le" not in tags:
                tags["le"] = r["bucket_le"]
            name = r["metric_name"]
            rows.append(
                {
                    "timestamp": ts,
                    "metric": name,
                    "type": _metric_type(name),
                    "value": value,
                    "service": service,
                    "labels": _labels(tags, service),
                }
            )
    return rows


def drop_repeated_samples(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Metric rows with repeats of a series at one timestamp removed, keeping the first
    (as Prometheus does), and how many were dropped. ITBench exports some series two to
    four times over; in the lab data the copies always agree."""
    seen: set[tuple] = set()
    kept = []
    for r in rows:
        key = (r["metric"], r["service"], tuple(sorted(r["labels"].items())), r["timestamp"])
        if key in seen:
            continue
        seen.add(key)
        kept.append(r)
    return kept, len(rows) - len(kept)


def log_rows(scenario: Path, window: tuple[datetime, datetime]) -> list[dict[str, Any]]:
    rows = []
    path = scenario / "otel_logs_raw.tsv"
    if not path.is_file():
        return rows
    for r in read_tsv(path):
        try:
            ts = parse_ts(r["Timestamp"])
        except (KeyError, ValueError):
            continue
        body = r.get("Body") or ""
        if not body or not _in_window(ts, window):
            continue
        labels = literal_dict(r.get("ResourceAttributes", ""))
        labels.update(literal_dict(r.get("LogAttributes", "")))
        service = r.get("ServiceName") or labels.get("service.name") or None
        rows.append(
            {
                "timestamp": ts,
                "service": service,
                "severity": r.get("SeverityText") or None,
                "body": body,
                "labels": labels,
                "trace_id": r.get("TraceId") or None,
                "span_id": r.get("SpanId") or None,
            }
        )
    return rows


def trace_rows(scenario: Path, window: tuple[datetime, datetime]) -> list[dict[str, Any]]:
    rows = []
    path = scenario / "otel_traces_raw.tsv"
    if not path.is_file():
        return rows
    for r in read_tsv(path):
        try:
            start = parse_ts(r["Timestamp"])
            duration_ns = int(r["Duration"])
        except (KeyError, ValueError):
            continue
        end = start + timedelta(microseconds=duration_ns // 1000)
        if not r.get("TraceId") or not r.get("SpanId") or not _in_window(end, window):
            continue
        rows.append(
            {
                "trace_id": r["TraceId"],
                "span_id": r["SpanId"],
                "parent_span_id": r.get("ParentSpanId") or None,
                "service": r.get("ServiceName") or "unknown",
                "name": r.get("SpanName") or "",
                "kind": SPAN_KIND.get((r.get("SpanKind") or "").lower(), "internal"),
                "start_time": start,
                "end_time": end,
                "duration_ms": duration_ns / 1e6,
                "status_code": SPAN_STATUS.get((r.get("StatusCode") or "").lower(), "unset"),
                "status_message": r.get("StatusMessage") or None,
                "attributes": literal_dict(r.get("SpanAttributes", "")),
            }
        )
    return rows


def topology_from_spans(spans: list[dict[str, Any]], services: set[str]) -> dict[str, Any]:
    """Services and ``depends_on`` edges: a span whose parent is in another service means
    the parent's service calls this one."""
    by_id = {(s["trace_id"], s["span_id"]): s["service"] for s in spans}
    edges: dict[str, set[str]] = {s: set() for s in services}
    for s in spans:
        edges.setdefault(s["service"], set())
        parent = by_id.get((s["trace_id"], s["parent_span_id"])) if s["parent_span_id"] else None
        if parent and parent != s["service"]:
            edges.setdefault(parent, set()).add(s["service"])
    return {
        "services": [{"name": n, "depends_on": sorted(d)} for n, d in sorted(edges.items())],
    }


# ---------------------------------------------------------------- kubernetes events


def _event_time(obj: dict[str, Any], fallback: datetime) -> datetime:
    for key in ("lastTimestamp", "deprecatedLastTimestamp", "eventTime", "firstTimestamp"):
        value = obj.get(key)
        if value:
            try:
                return parse_zulu(str(value))
            except ValueError:
                continue
    return fallback


def k8s_events(
    scenario: Path,
    window: tuple[datetime, datetime],
    hide_fault_objects: bool,
    app_namespaces: frozenset[str] = frozenset({"otel-demo"}),
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    """``(events, changes, hidden)``: one event per Kubernetes event uid (the export
    repeats each as ADDED/MODIFIED/DELETED and in two API versions), deployment scaling in
    the application namespaces as changes (scaling elsewhere is cluster or recording
    tooling), and how many events were hidden as fault-injector objects."""
    path = scenario / "k8s_events_raw.tsv"
    latest: dict[str, tuple[datetime, dict[str, Any]]] = {}
    if path.is_file():
        for r in read_tsv(path):
            try:
                body = json.loads(r.get("Body") or "")
                fallback = parse_ts(r["Timestamp"])
            except (ValueError, KeyError):
                continue
            obj = body.get("object") if isinstance(body, dict) else None
            if not isinstance(obj, dict) or obj.get("kind") != "Event":
                continue
            uid = (obj.get("metadata") or {}).get("uid")
            if not uid or body.get("type") == "DELETED" and uid in latest:
                continue
            ts = _event_time(obj, fallback)
            if uid not in latest or ts >= latest[uid][0]:
                latest[uid] = (ts, obj)
    events, changes, hidden = [], [], 0
    for ts, obj in sorted(latest.values(), key=lambda x: (x[0], x[1]["metadata"]["uid"])):
        if not _in_window(ts, window):
            continue
        about = obj.get("involvedObject") or obj.get("regarding") or {}
        kind, name = str(about.get("kind") or ""), str(about.get("name") or "")
        namespace = str(about.get("namespace") or (obj.get("metadata") or {}).get("namespace"))
        if hide_fault_objects and (FAULT_KIND.search(kind) or namespace in FAULT_NAMESPACES):
            hidden += 1
            continue
        reason = str(obj.get("reason") or "")
        note = str(obj.get("message") or obj.get("note") or "").strip()
        message = f"{reason}: {note}" if reason and note else (note or reason)
        if not message:
            continue
        event: dict[str, Any] = {
            "timestamp": _iso(ts),
            "source": "kubernetes",
            "message": message,
        }
        if obj.get("type"):
            event["type"] = str(obj["type"])
        if kind and name:
            event["object"] = f"{kind.lower()}/{name}"
        if kind in ("Pod",):
            event["service"] = service_of_pod(name)
        elif kind in ("Deployment", "StatefulSet", "DaemonSet"):
            event["service"] = name
        elif kind == "ReplicaSet":
            event["service"] = service_of_pod(f"{name}-xxxxx")
        events.append(event)
        if reason == "ScalingReplicaSet" and kind == "Deployment" and namespace in app_namespaces:
            changes.append(
                {
                    "timestamp": event["timestamp"],
                    "type": "infra",
                    "service": name,
                    "description": note,
                }
            )
    return events, changes, hidden


# ---------------------------------------------------------------- kubernetes objects


@dataclass
class K8sImport:
    objects: list[k8s.K8sObject]
    hidden: int = 0
    withheld: int = 0  # objects never imported (kind Secret)


def _object_rows(path: Path) -> Iterator[tuple[datetime, str, dict[str, Any]]]:
    """``(observed_at, watch type, object)`` per row. A row's ``Body`` is a watch event
    (``{"type": "MODIFIED", "object": {...}}``) or a bare object from a periodic dump, whose
    type may sit in ``EventName``; with neither, it is a ``SNAPSHOT``."""
    for r in read_tsv(path):
        try:
            body = json.loads(r.get("Body") or "")
            ts = parse_ts(r["Timestamp"])
        except (ValueError, KeyError):
            continue
        if not isinstance(body, dict):
            continue
        if isinstance(body.get("object"), dict):
            obj, kind = body["object"], str(body.get("type") or "")
        else:
            obj, kind = body, ""
        kind = (kind or r.get("EventName") or "").upper()
        yield ts, kind if kind in WATCH_TYPES else "SNAPSHOT", obj


def _scrubbed(versions: list[k8s.K8sObject]) -> list[k8s.K8sObject]:
    """Versions with the injector's traces scrubbed (:func:`k8s.scrub_fault_traces`).
    Scrubbing can make two versions of a uid identical, so repeats are dropped again."""
    out: list[k8s.K8sObject] = []
    last: dict[str, tuple[bool, str]] = {}
    for v in sorted(versions, key=lambda v: v.observed_at):
        obj = k8s.scrub_fault_traces(v.object)
        if obj is not v.object:
            v = replace(v, object=obj)
        fingerprint = (v.deleted, json.dumps(v.object, sort_keys=True))
        if last.get(v.uid) == fingerprint:
            continue
        last[v.uid] = fingerprint
        out.append(v)
    return out


def k8s_objects(
    scenario: Path, window: tuple[datetime, datetime], hide_fault_objects: bool
) -> K8sImport:
    """Object versions from ``k8s_objects_raw.tsv``, streamed.

    Kept: every version observed inside ``window``, plus, per uid, the latest version
    before it (the state the incident starts from; dropped if it was a delete). A delete is
    a ``deleted: true`` version; a version identical to the previous one of the same uid is
    dropped; when a uid shows up under two API versions, the first one seen is kept.
    Events are skipped (they go to ``events.json``). Secrets are dropped whole;
    ``managedFields`` and the last-applied annotation are stripped (:func:`k8s.sanitize`).
    With ``hide_fault_objects``, Chaos Mesh objects (its experiments, CRDs and namespace),
    and objects whose labels or annotations name Chaos Mesh or one of its experiments, are
    dropped too; Node image lists and ConfigMap lines that name it are scrubbed.
    """
    path = scenario / "k8s_objects_raw.tsv"
    result = K8sImport([])
    if not path.is_file():
        return result
    before: dict[str, k8s.K8sObject] = {}
    inside: list[k8s.K8sObject] = []
    api_of: dict[str, str] = {}
    withheld: set[str] = set()
    for ts, watch, raw in _object_rows(path):
        kind = str(raw.get("kind") or "")
        meta = raw.get("metadata") if isinstance(raw.get("metadata"), dict) else {}
        uid, name = str(meta.get("uid") or ""), str(meta.get("name") or "")
        if not kind or not uid or not name or kind == "Event" or ts > window[1]:
            continue
        api = str(raw.get("apiVersion") or "")
        if api_of.setdefault(uid, api) != api:
            continue
        clean = k8s.sanitize(raw)
        if clean is None:
            withheld.add(uid)
            continue
        ns = meta.get("namespace")
        version = k8s.K8sObject(
            ts, kind, api, str(ns) if ns else None, name, uid, watch == "DELETED", clean
        )
        if ts >= window[0]:
            inside.append(version)
        elif uid not in before or ts >= before[uid].observed_at:
            before[uid] = version
    candidates = [v for v in before.values() if not v.deleted] + inside
    # file order breaks ties at the same instant: the last row seen wins
    by_uid: dict[str, list[k8s.K8sObject]] = {}
    for v in sorted(candidates, key=lambda v: v.observed_at):
        versions = by_uid.setdefault(v.uid, [])
        if versions and versions[-1].observed_at == v.observed_at:
            versions[-1] = v
        else:
            versions.append(v)
    kept: list[k8s.K8sObject] = []
    for versions in by_uid.values():
        last: tuple[bool, str] | None = None
        for v in versions:
            fingerprint = (v.deleted, json.dumps(v.object, sort_keys=True))
            if fingerprint != last:
                kept.append(v)
            last = fingerprint
    if hide_fault_objects:
        names = k8s.fault_names(kept)
        visible = [v for v in kept if not k8s.is_fault_object(v, names)]
        result.hidden = len({v.uid for v in kept}) - len({v.uid for v in visible})
        kept = _scrubbed(visible)
    result.objects = sorted(kept, key=k8s.K8sObject.sort_key)
    result.withheld = len(withheld)
    return result


def config_changes(
    objects: list[k8s.K8sObject],
    window: tuple[datetime, datetime],
    app_namespaces: frozenset[str] = frozenset({"otel-demo"}),
) -> list[dict[str, Any]]:
    """ConfigMaps in the application namespaces whose ``data`` or ``binaryData`` changed
    inside ``window``, as ``config`` changes. The description names the keys that changed,
    not their values: the new contents stay in ``k8s/objects.jsonl``, as a real change feed
    links to the object rather than quoting it. Label and annotation changes (leader
    election, Helm bookkeeping) are not changes."""
    by_uid: dict[str, list[k8s.K8sObject]] = {}
    for o in objects:
        if o.kind == "ConfigMap" and o.namespace in app_namespaces:
            by_uid.setdefault(o.uid, []).append(o)
    changes: list[dict[str, Any]] = []
    for versions in by_uid.values():
        versions.sort(key=k8s.K8sObject.sort_key)
        before: dict[str, Any] | None = None
        for v in versions:
            data = {} if v.deleted else _config_data(v.object)
            if before is None and not v.deleted and not _created_in(v, window):
                before = data  # first sight of an older object: its starting state
                continue
            if v.observed_at >= window[0] and before != data:
                ref = f"ConfigMap {v.namespace}/{v.name}"
                if v.deleted:
                    what = f"{ref} deleted"
                elif before is None:
                    what = f"{ref} created"
                else:
                    keys = sorted(
                        k for k in before.keys() | data.keys() if before.get(k) != data.get(k)
                    )
                    what = f"{ref} updated: " + ", ".join(keys)
                changes.append(
                    {"timestamp": _iso(v.observed_at), "type": "config", "description": what}
                )
            before = None if v.deleted else data
    return sorted(changes, key=lambda c: (c["timestamp"], c["description"]))


def _created_in(o: k8s.K8sObject, window: tuple[datetime, datetime]) -> bool:
    stamp = (o.object.get("metadata") or {}).get("creationTimestamp")
    try:
        created = parse_ts(str(stamp)) if stamp else None
    except ValueError:
        created = None
    return created is not None and created >= window[0]


def _config_data(obj: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for field_name in ("data", "binaryData"):
        values = obj.get(field_name)
        if isinstance(values, dict):
            out.update(values)
    return out


# ---------------------------------------------------------------- truth


def _entity_name(filter_regex: str) -> str:
    """A readable name from a ground-truth group filter (``ad\\b`` → ``ad``,
    ``frontend-.*`` → ``frontend``)."""
    text = re.sub(r"\\b|\.\*|\$|\^", "", filter_regex)
    return text.rstrip("-").replace("\\", "")


def _filters(group: dict[str, Any]) -> list[str]:
    """A group's name patterns: ``filter``, or its ``name`` when it has no filter."""
    found = [str(f) for f in group.get("filter") or []]
    return found or ([str(group["name"])] if group.get("name") else [])


def _fault_matches(fault: dict[str, Any], group: dict[str, Any]) -> bool:
    entity = fault.get("entity") or {}
    if entity.get("group_id"):
        return entity["group_id"] == group["id"]
    return entity.get("name") in {group["id"], group.get("name")}


def truth_from_ground_truth(gt: dict[str, Any], services: set[str]) -> tuple[dict, list[str]]:
    """``(truth, review notes)``. The root-cause group becomes the root cause. When it is
    not a service (a chaos object, a quota), the cause is attributed to the first service
    the ground truth's ``propagations`` reach from it, and a review note says so."""
    groups = {g["id"]: g for g in gt.get("groups") or [] if isinstance(g, dict) and "id" in g}
    roots = [g for g in groups.values() if g.get("root_cause")]
    if not roots:
        raise ImportError_("ground_truth.yaml: no group has root_cause: true")
    aliases: dict[str, set[str]] = {}
    for alias_set in gt.get("aliases") or []:
        for a in alias_set:
            aliases.setdefault(a, set()).update(alias_set)
    props = [p for p in gt.get("propagations") or [] if isinstance(p, dict)]
    faults = [f for f in gt.get("fault") or [] if isinstance(f, dict)]
    notes: list[str] = []

    def service_for(group_id: str, seen: frozenset[str] = frozenset()) -> str | None:
        for gid in sorted(aliases.get(group_id, set()) | {group_id}):
            g = groups.get(gid) or {}
            if g.get("kind") in ("Service", "Pod", "Deployment", "StatefulSet"):
                for f in _filters(g):
                    name = _entity_name(str(f))
                    if name in services:
                        return name
        for p in props:
            if p.get("source") == group_id and p.get("target") not in seen:
                found = service_for(p["target"], seen | {group_id})
                if found:
                    return found
        return None

    root_causes = []
    for g in roots:
        fault = next((f for f in faults if _fault_matches(f, g)), None)
        if fault is None:  # the fault may sit on an alias or a same-filter group
            related = (
                aliases.get(g["id"], set())
                | {gid for gid, other in groups.items() if _filters(other) == _filters(g)}
            ) - {g["id"]}
            fault = next(
                (f for f in faults for gid in sorted(related) if _fault_matches(f, groups[gid])),
                faults[0] if len(faults) == 1 else {},
            )
        component = service_for(g["id"])
        if component is None:
            raise ImportError_(f"ground_truth.yaml: cannot map root cause {g['id']} to a service")
        if g.get("kind") not in ("Service", "Pod", "Deployment", "StatefulSet"):
            notes.append(
                f"root cause {g['id']} is a {g.get('kind')} in {g.get('namespace')}; "
                f"attributed to service {component}, the first service it propagates to"
            )
        mechanism = str(fault.get("fault_mechanism") or "").replace("_", " ").strip()
        condition = str(fault.get("condition") or "").strip()
        if mechanism.lower().startswith("custom"):
            mechanism = ""  # e.g. custom(flagd): names the tool, not the failure
        phrasings = [p for p in (condition, mechanism) if p]
        root_causes.append(
            {
                "component": component,
                "failure_mode": mechanism or condition or str(g.get("kind")),
                "trigger": f"{g.get('kind')} {g['id']}",
                "accepted_phrasings": phrasings,
            }
        )
    evidence = [str(p["effect"]) for p in props if p.get("effect")]
    truth: dict[str, Any] = {"root_causes": root_causes, "red_herrings": []}
    if evidence:
        truth["expected_evidence"] = evidence
    return truth, notes


# ---------------------------------------------------------------- the pack


def _window_minutes(start: datetime, end: datetime) -> int:
    return max(1, math.ceil((end - start).total_seconds() / 60))


def _dump_yaml(data: dict[str, Any], header: str) -> str:
    return header + yaml.safe_dump(data, sort_keys=False, width=10_000, allow_unicode=True)


def import_scenario(
    scenario: str | Path,
    out: str | Path,
    *,
    snapshot: str | None = None,
    hide_fault_objects: bool = False,
    canary_guid: str | None = None,
) -> ImportReport:
    """Write the pack for one ITBench-Lite SRE scenario folder to ``out`` (a new folder;
    its name is the pack id)."""
    scenario, out = Path(scenario), Path(out)
    snapshot = snapshot or DEFAULT_SNAPSHOT
    gt_path = scenario / "ground_truth.yaml"
    if not gt_path.is_file() or not alert_files(scenario):
        raise ImportError_(f"{scenario}: not an ITBench SRE scenario (ground_truth.yaml, alerts)")
    if out.exists():
        raise ImportError_(f"{out} already exists")
    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", out.name):
        raise ImportError_(f"{out.name}: the pack id must be kebab-case")
    gt = load_ground_truth(gt_path)

    alerts = firing_alerts(scenario)
    if not alerts:
        raise ImportError_("no firing alert in alerts/: nothing starts the incident")
    everything = (
        datetime.min.replace(tzinfo=timezone.utc),
        datetime.max.replace(tzinfo=timezone.utc),
    )
    metrics, repeated = drop_repeated_samples(metric_rows(scenario, everything))
    logs = log_rows(scenario, everything)
    spans = trace_rows(scenario, everything)
    recorded = [r["timestamp"] for r in metrics] + [r["timestamp"] for r in logs]
    recorded += [s["start_time"] for s in spans]
    raw_events = k8s_events(scenario, everything, False, app_namespaces(gt))[0]
    onset = fault_onset(gt, raw_events, spans, since=min(recorded) if recorded else None)
    first = entry_alert(alerts, gt, onset)
    t0 = first["timestamp"]
    stamps = [r["timestamp"] for r in metrics] + [r["timestamp"] for r in logs]
    stamps += [s["end_time"] for s in spans] + [a["timestamp"] for a in alerts]
    if not stamps:
        raise ImportError_("no telemetry rows in the scenario")
    start, end = min(min(stamps), t0), max(max(stamps), t0)
    before, after = _window_minutes(start, t0), _window_minutes(t0, end)
    window = (t0 - timedelta(minutes=before), t0 + timedelta(minutes=after))
    events, changes, hidden = k8s_events(scenario, window, hide_fault_objects, app_namespaces(gt))
    objects = k8s_objects(scenario, window, hide_fault_objects)
    changes += config_changes(objects.objects, window, app_namespaces(gt))
    changes.sort(key=lambda c: (c["timestamp"], c.get("type", ""), c["description"]))
    for a in alerts:
        events.append(
            {
                "timestamp": _iso(a["timestamp"]),
                "source": "alarm",
                "message": f"{a['name']} firing: {a['summary']}",
                "type": "firing",
                **({"service": a["service"]} if a["service"] else {}),
                **({"severity": a["severity"]} if a["severity"] else {}),
            }
        )
    events.sort(key=lambda e: (e["timestamp"], e["source"], e["message"]))

    services = {r["service"] for r in metrics + logs if r["service"]}
    services |= {s["service"] for s in spans}
    topology = topology_from_spans(spans, services)
    truth, review = truth_from_ground_truth(gt, {s["name"] for s in topology["services"]})

    name = scenario.name
    canary = make_canary(canary_guid)
    tags = ["imported", "itbench", "kubernetes", "otel-demo", "fault-injection"]
    category = next((f.get("category") for f in gt.get("fault") or [] if f.get("category")), None)
    if category:
        tags.append(str(category).lower())
    if hide_fault_objects:
        tags.append("fault-objects-hidden")
    manifest = {
        "spec_version": "0",
        "id": out.name,
        "title": f"ITBench SRE {name}: {first['name']} on {first['service'] or 'the cluster'}",
        "severity": "sev2",
        "t0": _iso(t0),
        "duration_minutes": after,
        "telemetry_window_before_minutes": before,
        "source": f"{DATASET_URL}/tree/main/snapshots/sre/{snapshot}/{name}",
        "review": "pending",
        "telemetry_provenance": "imported",
        "entry_point": "alert",
        "tags": tags,
        "canary": canary,
    }
    truth["canary"] = canary
    alert = {
        "timestamp": _iso(t0),
        "name": first["name"],
        "summary": first["summary"],
        **({"service": first["service"]} if first["service"] else {}),
        **({"severity": first["severity"]} if first["severity"] else {}),
        "labels": first["labels"],
    }

    out.mkdir(parents=True)
    tel = out / "telemetry"
    report = ImportReport(
        pack=out,
        t0=t0,
        hidden_events=hidden,
        hidden_objects=objects.hidden,
        withheld_objects=objects.withheld,
        review=review,
        fault_onset=onset,
        repeated_samples=repeated,
    )
    report.rows["metrics"] = len(metrics)
    report.rows["logs"] = len(logs)
    report.rows["traces"] = len(spans)
    report.rows["events"] = len(events)
    report.rows["changes"] = len(changes)
    if objects.objects:
        report.rows["k8s_objects"] = k8s.write_objects(out / k8s.OBJECTS_FILE, objects.objects)
    write_table("metrics", metrics, tel / "metrics.parquet")
    write_table("logs", logs, tel / "logs.parquet")
    write_table("traces", spans, tel / "traces.parquet")
    _write_json(tel / "events.json", events)
    _write_json(out / "alert.json", alert)
    _write_json(out / "changes.json", changes)
    _write_json(out / "topology.json", topology)
    header = (
        f"# Imported from ITBench-Lite ({DATASET_URL}), Apache License 2.0.\n"
        f"# Scenario {name}, snapshot {snapshot}. Generated by bench pack import itbench.\n"
    )
    (out / "manifest.yaml").write_text(_dump_yaml(manifest, header), encoding="utf-8")
    (out / "truth.yaml").write_text(
        _dump_yaml(
            truth,
            header
            + "# SEALED: never shown to the agent. Derived from ground_truth.yaml.\n"
            + "".join(f"# review: {n}\n" for n in review),
        ),
        encoding="utf-8",
    )
    (out / "README.md").write_text(_readme(name, snapshot, bool(objects.objects)), encoding="utf-8")
    if not changes:
        report.review.append(
            "no deployment or ConfigMap changes in the window: changes.json is empty"
        )
    return report


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=False) + "\n", encoding="utf-8")


def _readme(name: str, snapshot: str, has_k8s: bool = False) -> str:
    """Attribution and import facts. Agent-visible like every pack file but truth.yaml,
    so it never mentions the cause (review notes about the mapping go in truth.yaml)."""
    lines = [
        f"# ITBench-Lite {name} (imported)",
        "",
        f"Imported from [ITBench-Lite]({DATASET_URL}) snapshot `{snapshot}`, scenario `{name}`,",
        "with `bench pack import itbench`. ITBench-Lite is licensed under the Apache License",
        "2.0; this pack is a derived work under the same license. Telemetry was converted to the",
        "pack layout and windowed to the incident. `t0` is the first paging alert at or after",
        "the fault's first sign in the Kubernetes events or traces.",
        "",
        "The pack stays `review: pending` until a second reviewer checks it.",
        "",
        "Not imported: runbooks, incident history, owner team and human timeline.",
        "",
    ]
    if has_k8s:
        lines[-1:-1] = [
            "Kubernetes object state from `k8s_objects_raw.tsv` is in `k8s/objects.jsonl`,",
            "without Secrets, `managedFields` or last-applied annotations.",
            "",
        ]
    return "\n".join(lines)

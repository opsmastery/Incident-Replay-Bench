"""Kubernetes object state in a pack: ``k8s/objects.jsonl`` (IRB-310a).

The file is optional and agent-visible. Each line is one **observed version** of one
Kubernetes object::

    {"observed_at": "2025-12-15T10:00:30Z", "kind": "Pod", "api_version": "v1",
     "namespace": "otel-demo", "name": "ad-554b849958-fcl25", "uid": "...",
     "deleted": false, "object": {...}}

Lines are sorted by ``(observed_at, kind, namespace, name, uid)`` (invariant 4). The state
the agent sees at ``now`` is, per uid, the latest version observed at or before ``now``,
minus objects whose latest visible version is a delete (invariant 2). Kubernetes events stay
in ``telemetry/events.json``.

This module never reads ``truth.yaml``. Core dependencies only (JSON Lines, no Parquet).
"""

from __future__ import annotations

import copy
import json
import re
from bisect import bisect_right
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .schema import schema_problems

OBJECTS_FILE = "k8s/objects.jsonl"
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
MAX_PROBLEMS = 20
LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"

# Fault injectors (Chaos Mesh, as ITBench uses it). Their objects name the experiment.
FAULT_API_GROUP = "chaos-mesh.org"
FAULT_KIND = re.compile(r"Chaos$|^Schedule$|^Workflow")
FAULT_NAMESPACES = frozenset({"chaos-mesh"})
# The injector's install leaves traces in objects that are not its own: Helm labels on its
# RBAC objects, its images in a Node's image list, its kinds in other tools' configs.
FAULT_PROJECT = "chaos-mesh"

# kubectl short names; plural and case variants are derived from the kinds present.
SHORT_NAMES = {
    "cm": "ConfigMap",
    "cj": "CronJob",
    "deploy": "Deployment",
    "ds": "DaemonSet",
    "ep": "Endpoints",
    "hpa": "HorizontalPodAutoscaler",
    "ing": "Ingress",
    "netpol": "NetworkPolicy",
    "no": "Node",
    "ns": "Namespace",
    "pdb": "PodDisruptionBudget",
    "po": "Pod",
    "pv": "PersistentVolume",
    "pvc": "PersistentVolumeClaim",
    "quota": "ResourceQuota",
    "rs": "ReplicaSet",
    "sa": "ServiceAccount",
    "sts": "StatefulSet",
    "svc": "Service",
}


@dataclass(frozen=True)
class K8sObject:
    """One observed version of a Kubernetes object."""

    observed_at: datetime
    kind: str
    api_version: str
    namespace: str | None
    name: str
    uid: str
    deleted: bool
    object: dict[str, Any]

    def sort_key(self) -> tuple[datetime, str, str, str, str]:
        return (self.observed_at, self.kind, self.namespace or "", self.name, self.uid)

    def to_line(self) -> dict[str, Any]:
        return {
            "observed_at": iso(self.observed_at),
            "kind": self.kind,
            "api_version": self.api_version,
            "namespace": self.namespace,
            "name": self.name,
            "uid": self.uid,
            "deleted": self.deleted,
            "object": self.object,
        }


def iso(dt: datetime) -> str:
    """UTC ISO 8601 with ``Z``, exact: seconds, milliseconds or microseconds as needed. Never
    rounds, so a file written in sort order still reads back in sort order."""
    dt = dt.astimezone(timezone.utc)
    spec = "seconds" if not dt.microsecond else "milliseconds"
    if dt.microsecond % 1000:
        spec = "microseconds"
    text = dt.isoformat(timespec=spec)
    return text.replace("+00:00", "Z")


def _parse_aware(value: Any) -> datetime:
    if not isinstance(value, str):
        raise TypeError("not a string")
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("no timezone")
    return dt


def objects_path(root: str | Path) -> Path:
    return Path(root) / OBJECTS_FILE


def _lines(path: Path) -> Iterator[tuple[int, str]]:
    with path.open(encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            if line.strip():
                yield n, line


def from_line(data: dict[str, Any]) -> K8sObject:
    return K8sObject(
        observed_at=_parse_aware(data["observed_at"]),
        kind=data["kind"],
        api_version=data["api_version"],
        namespace=data["namespace"],
        name=data["name"],
        uid=data["uid"],
        deleted=bool(data.get("deleted", False)),
        object=data["object"],
    )


def load_objects(root: str | Path) -> list[K8sObject]:
    """Every version in a pack's ``k8s/objects.jsonl``, in file order; ``[]`` without one.
    Assumes the pack is valid (see :func:`k8s_problems`)."""
    path = objects_path(root)
    if not path.is_file():
        return []
    return [from_line(json.loads(line)) for _, line in _lines(path)]


def write_objects(path: Path, objects: Iterable[K8sObject]) -> int:
    """Write sorted JSON Lines; returns the number of lines."""
    ordered = sorted(objects, key=K8sObject.sort_key)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for o in ordered:
            f.write(json.dumps(o.to_line(), sort_keys=True, ensure_ascii=False) + "\n")
    return len(ordered)


# -- validation --------------------------------------------------------------------------


def k8s_problems(root: str | Path, window_end: datetime | None = None) -> list[str]:
    """Located problems in ``k8s/objects.jsonl`` (``k8s/objects.jsonl:3: ...``). A pack
    without the file has none. Versions before the telemetry window are allowed: they are
    the state the incident starts from. Versions after its end are not."""
    path = objects_path(root)
    if not path.is_file():
        return []
    problems: list[str] = []
    previous: tuple | None = None
    for n, line in _lines(path):
        if len(problems) >= MAX_PROBLEMS:
            problems.append(f"{OBJECTS_FILE}: stopped after {MAX_PROBLEMS} problems")
            break
        where = f"{OBJECTS_FILE}:{n}"
        try:
            data = json.loads(line)
        except json.JSONDecodeError as e:
            problems.append(f"{where}: not valid JSON ({e.msg})")
            continue
        found = schema_problems(where, "k8s-object", data)
        if found:
            problems += found
            continue
        try:
            obj = from_line(data)
        except (TypeError, ValueError):
            problems.append(f"{where}: observed_at must be ISO 8601 with a timezone")
            continue
        if window_end is not None and obj.observed_at > window_end:
            problems.append(f"{where}: observed_at falls after the telemetry window")
        if obj.kind == "Secret" and ({"data", "stringData"} & obj.object.keys()):
            problems.append(f"{where}: Secret data must never be in a pack; drop data/stringData")
        created = (obj.object.get("metadata") or {}).get("creationTimestamp")
        if isinstance(created, str):
            try:
                if _parse_aware(created) > obj.observed_at:
                    problems.append(f"{where}: metadata.creationTimestamp is after observed_at")
            except (TypeError, ValueError):
                pass  # the object as the API returned it; not ours to police
        key = obj.sort_key()
        if previous is not None:
            if key < previous:
                problems.append(
                    f"{where}: lines must be sorted by observed_at, kind, namespace, name, uid"
                )
            elif key == previous:
                problems.append(f"{where}: two versions of uid {obj.uid} at the same observed_at")
        previous = key
    return problems


# -- import helpers ----------------------------------------------------------------------


def sanitize(obj: dict[str, Any]) -> dict[str, Any] | None:
    """An object fit for a pack, or ``None`` to drop it. Secrets are dropped whole (their
    data must never reach a pack). ``metadata.managedFields`` (noise) and the
    ``last-applied-configuration`` annotation (a copy of the spec that can carry fault
    details) are stripped."""
    if obj.get("kind") == "Secret":
        return None
    out = copy.deepcopy(obj)
    meta = out.get("metadata")
    if isinstance(meta, dict):
        meta.pop("managedFields", None)
        ann = meta.get("annotations")
        if isinstance(ann, dict):
            ann.pop(LAST_APPLIED, None)
            if not ann:
                meta.pop("annotations")
    return out


def is_fault_kind(kind: str, api_version: str, namespace: str | None) -> bool:
    """A fault injector's own object (a Chaos Mesh experiment, schedule or workflow)."""
    group = api_version.split("/", 1)[0] if "/" in api_version else ""
    return (
        group == FAULT_API_GROUP
        or group.endswith("." + FAULT_API_GROUP)
        or bool(FAULT_KIND.search(kind))
        or namespace in FAULT_NAMESPACES
    )


def fault_names(objects: Iterable[K8sObject]) -> frozenset[str]:
    """Names of the fault-injection objects among ``objects``."""
    return frozenset(o.name for o in objects if is_fault_kind(o.kind, o.api_version, o.namespace))


def marks_fault(obj: dict[str, Any], names: Iterable[str]) -> bool:
    """Labels or annotations that name the fault injector or one of its experiments."""
    meta = obj.get("metadata") or {}
    needles = [FAULT_API_GROUP, *(n for n in names if n)]
    for field in ("labels", "annotations"):
        marks = meta.get(field)
        if not isinstance(marks, dict):
            continue
        for k, v in marks.items():
            text = f"{k}={v}"
            if any(needle in text for needle in needles):
                return True
    return False


def _is_fault_install(o: K8sObject) -> bool:
    """The injector's install: its CRDs and its namespace."""
    if o.kind == "CustomResourceDefinition":
        group = str((o.object.get("spec") or {}).get("group") or "")
        return o.name.endswith("." + FAULT_API_GROUP) or group == FAULT_API_GROUP
    return o.kind == "Namespace" and o.name in FAULT_NAMESPACES


def is_fault_object(o: K8sObject, names: Iterable[str] = ()) -> bool:
    return (
        is_fault_kind(o.kind, o.api_version, o.namespace)
        or _is_fault_install(o)
        or marks_fault(o.object, [FAULT_PROJECT, *names])
    )


def _is_fault_image(name: Any) -> bool:
    return isinstance(name, str) and f"/{FAULT_PROJECT}/" in name


def scrub_fault_traces(obj: dict[str, Any]) -> dict[str, Any]:
    """``obj`` without the injector's traces in an object that is otherwise kept: a Node's
    image list loses the injector's images, and a ConfigMap's data loses the lines that
    name the injector's API group. Anything else is returned unchanged."""
    kind = obj.get("kind")
    if kind == "Node":
        images = (obj.get("status") or {}).get("images")
        if isinstance(images, list) and any(
            any(_is_fault_image(n) for n in (i.get("names") or [])) for i in images
        ):
            out = copy.deepcopy(obj)
            out["status"]["images"] = [
                i for i in images if not any(_is_fault_image(n) for n in (i.get("names") or []))
            ]
            return out
    elif kind == "ConfigMap":
        data = obj.get("data")
        if isinstance(data, dict) and any(
            isinstance(v, str) and FAULT_API_GROUP in v for v in data.values()
        ):
            out = copy.deepcopy(obj)
            out["data"] = {
                k: "\n".join(line for line in v.split("\n") if FAULT_API_GROUP not in line)
                if isinstance(v, str)
                else v
                for k, v in data.items()
            }
            return out
    return obj


def has_fault_traces(obj: dict[str, Any]) -> bool:
    """``obj`` carries traces :func:`scrub_fault_traces` would remove."""
    return scrub_fault_traces(obj) is not obj


# -- the agent's view --------------------------------------------------------------------


def summary(objects: list[K8sObject]) -> dict[str, Any]:
    """For ``pack info``: line and object counts and the kinds present (no object data)."""
    return {
        "versions": len(objects),
        "objects": len({o.uid for o in objects}),
        "kinds": sorted({o.kind for o in objects}),
    }


def _plural(word: str) -> str:
    if word.endswith("y") and word[-2:-1] not in "aeiou":
        return word[:-1] + "ies"
    if word.endswith(("s", "x", "ch", "sh")):
        return word + "es"
    return word + "s"


def resolve_kind(text: str, kinds: Iterable[str]) -> str | None:
    """``pods``, ``Pod``, ``po`` → ``Pod`` when a kind of that name is among ``kinds``."""
    want = text.strip().lower()
    if not want:
        return None
    for kind in sorted(kinds):
        low = kind.lower()
        if want in (low, _plural(low)) or SHORT_NAMES.get(want) == kind:
            return kind
    return None


class K8sState:
    """Clock-gated reads over one pack's object versions."""

    def __init__(self, objects: list[K8sObject]) -> None:
        self._objects = sorted(objects, key=K8sObject.sort_key)
        self._times = [o.observed_at for o in self._objects]

    @property
    def available(self) -> bool:
        return bool(self._objects)

    def at(self, now: datetime) -> list[K8sObject]:
        """Per uid, the latest version observed at or before ``now``; deleted ones dropped.
        Sorted by kind, namespace, name, uid."""
        latest: dict[str, K8sObject] = {}
        for o in self._objects[: bisect_right(self._times, now)]:
            latest[o.uid] = o  # sorted by time, so the last one wins
        live = [o for o in latest.values() if not o.deleted]
        return sorted(live, key=lambda o: (o.kind, o.namespace or "", o.name, o.uid))

    def query(
        self,
        now: datetime,
        kind: str | None = None,
        namespace: str | None = None,
        name: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> dict[str, Any]:
        """What ``get_k8s_state`` returns, without ``call_id`` and ``as_of``."""
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer")
        if not self._objects:
            return {
                "available": False,
                "objects": [],
                "count": 0,
                "message": "no Kubernetes cluster state is available for this environment",
            }
        live = self.at(now)
        kinds_present = sorted({o.kind for o in live})
        if namespace:
            live = [o for o in live if o.namespace == namespace]
        if name:
            live = [o for o in live if o.name == name]
        if kind is None and not name:
            counts: dict[tuple[str, str | None], int] = {}
            for o in live:
                counts[(o.kind, o.namespace)] = counts.get((o.kind, o.namespace), 0) + 1
            return {
                "available": True,
                "summary": [
                    {"kind": k, "namespace": ns, "count": c}
                    for (k, ns), c in sorted(counts.items(), key=lambda x: (x[0][0], x[0][1] or ""))
                ],
                "total": len(live),
                "hint": "give kind (e.g. pods, deployments), and namespace or name, to see objects",
            }
        if kind is not None:
            resolved = resolve_kind(kind, kinds_present)
            if resolved is None:
                return {
                    "available": True,
                    "objects": [],
                    "count": 0,
                    "kinds_present": kinds_present,
                    "message": f"no objects of kind {kind!r}; kinds present: "
                    + (", ".join(kinds_present) or "none"),
                }
            live = [o for o in live if o.kind == resolved]
        n = min(limit, MAX_LIMIT)
        out: dict[str, Any] = {
            "available": True,
            "objects": [
                {
                    "kind": o.kind,
                    "api_version": o.api_version,
                    "namespace": o.namespace,
                    "name": o.name,
                    "uid": o.uid,
                    "observed_at": iso(o.observed_at),
                    "object": o.object,
                }
                for o in live[:n]
            ],
            "count": min(n, len(live)),
            "total": len(live),
            "truncated": len(live) > n,
        }
        if out["truncated"]:
            out["hint"] = f"showing {n} of {len(live)}: narrow with namespace or name"
        return out

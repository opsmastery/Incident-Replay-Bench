"""A read-only fake Kubernetes API server over a fixed list of objects (IRB-310b).

K8sGPT reads a live API server only (DEVLOG 2026-12-09). The K8sGPT adapter fetches the
cluster state through the run's ``get_k8s_state`` tool, so every read is in the
transcript, then serves that snapshot here on 127.0.0.1 for one ``k8sgpt analyze``.

What it serves, as plain JSON (client-go falls back from aggregated discovery and
protobuf when the server only offers JSON):

- ``/version``, ``/api``, ``/apis`` and per group-version resource lists (discovery);
- LIST for every resource in :data:`RESOURCES`, cluster-wide and per namespace, with
  ``labelSelector`` (``=``, ``==``, ``!=``, bare keys) and ``fieldSelector``
  (``metadata.name``, ``metadata.namespace``, ``involvedObject.*``, ``spec.nodeName``);
- GET of one object by name.

Everything else gets a Kubernetes ``Status`` 404, or 405 for writes. Kinds with no
objects are empty lists, which is how a cluster without them looks.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

K8S_VERSION = {
    "major": "1",
    "minor": "30",
    "gitVersion": "v1.30.0",
    "gitCommit": "irb-replay",
    "gitTreeState": "clean",
    "buildDate": "2024-04-17T00:00:00Z",
    "goVersion": "go1.22.2",
    "compiler": "gc",
    "platform": "linux/amd64",
}


@dataclass(frozen=True)
class Resource:
    group: str  # "" for the core group
    version: str
    kind: str
    plural: str
    namespaced: bool
    short_names: tuple[str, ...] = ()

    @property
    def group_version(self) -> str:
        return f"{self.group}/{self.version}" if self.group else self.version


# What K8sGPT's analyzers read (pkg/analyzer, v0.4.41), plus the kinds an ITBench
# snapshot carries, so discovery looks like a small real cluster.
RESOURCES: tuple[Resource, ...] = (
    Resource("", "v1", "Pod", "pods", True, ("po",)),
    Resource("", "v1", "Service", "services", True, ("svc",)),
    Resource("", "v1", "Endpoints", "endpoints", True, ("ep",)),
    Resource("", "v1", "ConfigMap", "configmaps", True, ("cm",)),
    Resource("", "v1", "Secret", "secrets", True),
    Resource("", "v1", "Event", "events", True, ("ev",)),
    Resource("", "v1", "Namespace", "namespaces", False, ("ns",)),
    Resource("", "v1", "Node", "nodes", False, ("no",)),
    Resource("", "v1", "PersistentVolume", "persistentvolumes", False, ("pv",)),
    Resource("", "v1", "PersistentVolumeClaim", "persistentvolumeclaims", True, ("pvc",)),
    Resource("", "v1", "ServiceAccount", "serviceaccounts", True, ("sa",)),
    Resource("", "v1", "LimitRange", "limitranges", True, ("limits",)),
    Resource("", "v1", "ReplicationController", "replicationcontrollers", True, ("rc",)),
    Resource("apps", "v1", "Deployment", "deployments", True, ("deploy",)),
    Resource("apps", "v1", "ReplicaSet", "replicasets", True, ("rs",)),
    Resource("apps", "v1", "StatefulSet", "statefulsets", True, ("sts",)),
    Resource("apps", "v1", "DaemonSet", "daemonsets", True, ("ds",)),
    Resource("batch", "v1", "Job", "jobs", True),
    Resource("batch", "v1", "CronJob", "cronjobs", True, ("cj",)),
    Resource("networking.k8s.io", "v1", "Ingress", "ingresses", True, ("ing",)),
    Resource("networking.k8s.io", "v1", "IngressClass", "ingressclasses", False),
    Resource("networking.k8s.io", "v1", "NetworkPolicy", "networkpolicies", True, ("netpol",)),
    Resource("policy", "v1", "PodDisruptionBudget", "poddisruptionbudgets", True, ("pdb",)),
    Resource("autoscaling", "v2", "HorizontalPodAutoscaler", "horizontalpodautoscalers", True),
    Resource("storage.k8s.io", "v1", "StorageClass", "storageclasses", False, ("sc",)),
    Resource(
        "admissionregistration.k8s.io",
        "v1",
        "ValidatingWebhookConfiguration",
        "validatingwebhookconfigurations",
        False,
    ),
    Resource(
        "admissionregistration.k8s.io",
        "v1",
        "MutatingWebhookConfiguration",
        "mutatingwebhookconfigurations",
        False,
    ),
)
BY_KIND = {r.kind: r for r in RESOURCES}


def _status(code: int, reason: str, message: str) -> dict[str, Any]:
    return {
        "kind": "Status",
        "apiVersion": "v1",
        "metadata": {},
        "status": "Failure",
        "message": message,
        "reason": reason,
        "code": code,
    }


def _get(obj: dict[str, Any], dotted: str) -> Any:
    cur: Any = obj
    for part in dotted.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def _label_match(labels: dict[str, str], selector: str) -> bool:
    for term in filter(None, (t.strip() for t in selector.split(","))):
        if "!=" in term:
            k, v = (s.strip() for s in term.split("!=", 1))
            if labels.get(k) == v:
                return False
        elif "=" in term:
            k, v = (s.strip() for s in term.replace("==", "=").split("=", 1))
            if labels.get(k) != v:
                return False
        elif term.startswith("!"):
            if term[1:].strip() in labels:
                return False
        elif term not in labels:
            return False
    return True


def _field_match(obj: dict[str, Any], selector: str) -> bool:
    for term in filter(None, (t.strip() for t in selector.split(","))):
        neg = "!=" in term
        k, v = (s.strip() for s in term.replace("==", "=").replace("!=", "=").split("=", 1))
        got = _get(obj, k)
        got = "" if got is None else str(got)
        if (got == v) == neg:
            return False
    return True


class Snapshot:
    """Objects (full Kubernetes JSON) indexed by resource, namespace and name."""

    def __init__(self, objects: list[dict[str, Any]]) -> None:
        self._by: dict[str, list[dict[str, Any]]] = {r.plural: [] for r in RESOURCES}
        for o in objects:
            r = BY_KIND.get(o.get("kind", ""))
            if r is None:
                continue
            o = {**o, "apiVersion": r.group_version, "kind": r.kind}
            self._by[r.plural].append(o)
        for items in self._by.values():
            items.sort(
                key=lambda o: (_get(o, "metadata.namespace") or "", _get(o, "metadata.name") or "")
            )

    def list(
        self, r: Resource, namespace: str | None, labels: str = "", fields: str = ""
    ) -> list[dict[str, Any]]:
        out = []
        for o in self._by[r.plural]:
            if namespace is not None and _get(o, "metadata.namespace") != namespace:
                continue
            if labels and not _label_match(_get(o, "metadata.labels") or {}, labels):
                continue
            if fields and not _field_match(o, fields):
                continue
            out.append(o)
        return out


def _discovery(group_version: str) -> dict[str, Any] | None:
    rs = [r for r in RESOURCES if r.group_version == group_version]
    if not rs:
        return None
    return {
        "kind": "APIResourceList",
        "apiVersion": "v1",
        "groupVersion": group_version,
        "resources": [
            {
                "name": r.plural,
                "singularName": r.kind.lower(),
                "namespaced": r.namespaced,
                "kind": r.kind,
                "verbs": ["get", "list"],
                **({"shortNames": list(r.short_names)} if r.short_names else {}),
            }
            for r in rs
        ],
    }


def _groups() -> dict[str, Any]:
    versions: dict[str, list[str]] = {}
    for r in RESOURCES:
        if r.group and r.version not in versions.setdefault(r.group, []):
            versions[r.group].append(r.version)
    return {
        "kind": "APIGroupList",
        "apiVersion": "v1",
        "groups": [
            {
                "name": g,
                "versions": [{"groupVersion": f"{g}/{v}", "version": v} for v in vs],
                "preferredVersion": {"groupVersion": f"{g}/{vs[0]}", "version": vs[0]},
            }
            for g, vs in sorted(versions.items())
        ],
    }


def route(snapshot: Snapshot, path: str, query: dict[str, list[str]]) -> tuple[int, Any]:
    """The response (status code, JSON body) for one GET."""
    parts = [p for p in path.split("/") if p]
    if parts == ["version"]:
        return 200, K8S_VERSION
    if parts == ["api"]:
        return 200, {"kind": "APIVersions", "versions": ["v1"], "serverAddressByClientCIDRs": []}
    if parts == ["apis"]:
        return 200, _groups()
    if parts[:1] == ["api"] and len(parts) >= 2:
        gv, rest = parts[1], parts[2:]
    elif parts[:1] == ["apis"] and len(parts) >= 3:
        gv, rest = f"{parts[1]}/{parts[2]}", parts[3:]
    else:
        return 404, _status(404, "NotFound", f"the server could not find {path}")
    if not rest:
        body = _discovery(gv)
        return (200, body) if body else (404, _status(404, "NotFound", f"no group {gv}"))
    namespace = None
    if rest[0] == "namespaces" and len(rest) >= 3:
        namespace, rest = rest[1], rest[2:]
    by_plural = {r.plural: r for r in RESOURCES if r.group_version == gv}
    r = by_plural.get(rest[0])
    if r is None or len(rest) > 2:
        return 404, _status(404, "NotFound", f"the server could not find {path}")
    labels = (query.get("labelSelector") or [""])[0]
    fields = (query.get("fieldSelector") or [""])[0]
    if len(rest) == 2:
        found = [o for o in snapshot.list(r, namespace) if _get(o, "metadata.name") == rest[1]]
        if not found:
            what = f"{r.plural} {rest[1]!r}"
            return 404, _status(404, "NotFound", f"{what} not found")
        return 200, found[0]
    items = snapshot.list(r, namespace, labels, fields)
    return 200, {
        "kind": f"{r.kind}List",
        "apiVersion": r.group_version,
        "metadata": {"resourceVersion": "1"},
        "items": items,
    }


class FakeApiServer:
    """Serves a :class:`Snapshot` on 127.0.0.1 in a background thread. Records each
    request path (for the run's metadata and for tests)."""

    def __init__(self, snapshot: Snapshot) -> None:
        self.snapshot = snapshot
        self.requests: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                url = urlsplit(self.path)
                outer.requests.append(url.path)
                code, body = route(outer.snapshot, url.path, parse_qs(url.query))
                self._send(code, body)

            def _refuse(self) -> None:
                self._send(405, _status(405, "MethodNotAllowed", "this API server is read-only"))

            do_POST = do_PUT = do_PATCH = do_DELETE = _refuse  # noqa: N815

            def _send(self, code: int, body: Any) -> None:
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args: Any) -> None:
                pass

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        host, port = self._httpd.server_address[:2]
        return f"http://{host}:{port}"

    def start(self) -> FakeApiServer:
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def kubeconfig(self) -> str:
        """A kubeconfig (YAML is a superset of JSON) pointing only at this server."""
        return json.dumps(
            {
                "apiVersion": "v1",
                "kind": "Config",
                "clusters": [{"name": "replay", "cluster": {"server": self.url}}],
                "users": [{"name": "replay", "user": {}}],
                "contexts": [
                    {"name": "replay", "context": {"cluster": "replay", "user": "replay"}}
                ],
                "current-context": "replay",
            },
            indent=2,
        )

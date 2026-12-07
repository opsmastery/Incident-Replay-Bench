"""``bench pack capture`` (IRB-604): export a live stack's telemetry into a pack.

Reads, for the pack's telemetry window (from its ``manifest.yaml``):

- metrics: Prometheus ``/api/v1/query_range`` (chunked to stay under 11,000 points/series)
- logs: Loki ``/loki/api/v1/query_range`` (paged forward)
- traces: Tempo ``/api/search`` then ``/api/traces/<id>`` (OTLP JSON, v1 or v2 shape)
- changes: Grafana ``/api/annotations`` tagged ``irb-change`` (written by the injector)

and writes ``telemetry/{metrics,logs,traces}.parquet`` and ``changes.json`` in the PACK-SPEC
layout, plus ``topology.json`` derived from cross-service spans if the pack has none.
Every row is clipped to the window. Existing files are never overwritten.

Credentials come from environment variables only (``PROMETHEUS_TOKEN``, ``LOKI_TOKEN``,
``TEMPO_TOKEN``, ``GRAFANA_TOKEN`` as bearer tokens; ``LOKI_ORG_ID`` / ``TEMPO_ORG_ID`` as
``X-Scope-OrgID``). They are sent as headers and never written anywhere.

Operator-side: the same code serves a design partner's real stack later. Captured data
can contain sensitive values; scrub before publishing (ADR 0005).
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yaml

from ..pack import parse_ts
from .injector import ANNOTATION_TAG

PROM_MAX_POINTS = 11_000
COUNTER_SUFFIXES = ("_total", "_count", "_sum", "_bucket")
SPAN_KINDS = {
    "SPAN_KIND_INTERNAL": "internal", "SPAN_KIND_SERVER": "server", "SPAN_KIND_CLIENT": "client",
    "SPAN_KIND_PRODUCER": "producer", "SPAN_KIND_CONSUMER": "consumer",
    1: "internal", 2: "server", 3: "client", 4: "producer", 5: "consumer",
}  # fmt: skip
STATUS = {"STATUS_CODE_OK": "ok", "STATUS_CODE_ERROR": "error", 1: "ok", 2: "error"}
CHANGE_TYPES = ("deploy", "config", "flag", "infra")
_CONFIG_KEYS = {
    "prometheus_url", "loki_url", "tempo_url", "grafana_url", "service_labels",
    "metrics", "logs", "traces", "step_seconds", "max_log_lines", "max_traces",
    "compose_file", "dependency_metrics", "headers",
}  # fmt: skip
BACKENDS = ("prometheus", "loki", "tempo", "grafana")
# Headers that carry credentials or tenancy: environment variables only (auth_headers).
_RESERVED_HEADERS = frozenset({"authorization", "x-scope-orgid", "cookie", "proxy-authorization"})

Get = Callable[[str, dict[str, Any], dict[str, str]], Any]


class CaptureError(RuntimeError):
    pass


def urllib_get(url: str, params: dict[str, Any], headers: dict[str, str]) -> Any:
    full = f"{url}?{urllib.parse.urlencode(params)}" if params else url
    req = urllib.request.Request(full, headers={"Accept": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read() or b"null")


@dataclass(frozen=True)
class CaptureConfig:
    prometheus_url: str | None = None
    loki_url: str | None = None
    tempo_url: str | None = None
    grafana_url: str | None = None
    service_labels: tuple[str, ...] = ("service_name", "service", "job")
    metrics: tuple[dict[str, Any], ...] = ()
    logs: tuple[dict[str, Any], ...] = ()
    traces: tuple[dict[str, Any], ...] = ()
    step_seconds: int = 15
    max_log_lines: int = 200_000
    max_traces: int = 500
    compose_file: Path | None = None  # depends_on edges for topology.json
    dependency_metrics: tuple[dict[str, Any], ...] = ()  # client/server label edges
    # Extra, non-secret request headers per backend, e.g. a query tag that marks the
    # lab's checks and captures as not usage (IRB-609). Credentials stay in env vars.
    headers: dict[str, dict[str, str]] = field(default_factory=dict)

    @classmethod
    def from_mapping(cls, data: dict[str, Any], base: Path | None = None) -> CaptureConfig:
        if not isinstance(data, dict):
            raise CaptureError("capture config must be a mapping")
        if any(w in str(k).lower() for k in data for w in ("token", "password", "secret")):
            raise CaptureError("credentials go in environment variables, not the config")
        unknown = set(data) - _CONFIG_KEYS
        if unknown:
            raise CaptureError(f"unknown capture config keys {sorted(unknown)}")
        urls = {}
        for key in ("prometheus_url", "loki_url", "tempo_url", "grafana_url"):
            v = data.get(key)
            if v is not None and not str(v).startswith(("http://", "https://")):
                raise CaptureError(f"{key} must be an http(s) URL")
            urls[key] = str(v).rstrip("/") if v else None
        lists = {}
        for key, needs in (("metrics", "query"), ("logs", "query"), ("traces", "query")):
            items = data.get(key) or []
            if not isinstance(items, list) or not all(
                isinstance(i, dict) and isinstance(i.get(needs), str) for i in items
            ):
                raise CaptureError(f"{key} must be a list of mappings with a '{needs}'")
            lists[key] = tuple(items)
        for key, url in (
            ("metrics", "prometheus_url"),
            ("logs", "loki_url"),
            ("traces", "tempo_url"),
        ):
            if lists[key] and not urls[url]:
                raise CaptureError(f"{key} queries need {url}")
        step = int(data.get("step_seconds", 15))
        if step < 1:
            raise CaptureError("step_seconds must be at least 1")
        labels = data.get("service_labels") or ["service_name", "service", "job"]
        deps = data.get("dependency_metrics") or []
        if not isinstance(deps, list) or not all(
            isinstance(d, dict)
            and all(isinstance(d.get(k), str) for k in ("query", "client_label", "server_label"))
            for d in deps
        ):
            raise CaptureError(
                "dependency_metrics must be a list of mappings with query, client_label and "
                "server_label"
            )
        if deps and not urls["prometheus_url"]:
            raise CaptureError("dependency_metrics need prometheus_url")
        headers = _parse_headers(data.get("headers"))
        compose = data.get("compose_file")
        if compose is not None:
            compose = Path(str(compose))
            if not compose.is_absolute() and base is not None:
                compose = base / compose  # relative to the capture config file
        return cls(
            **urls,
            service_labels=tuple(labels),
            **lists,
            step_seconds=step,
            max_log_lines=int(data.get("max_log_lines", 200_000)),
            max_traces=int(data.get("max_traces", 500)),
            compose_file=compose,
            dependency_metrics=tuple(deps),
            headers=headers,
        )

    @classmethod
    def load(cls, path: str | Path) -> CaptureConfig:
        path = Path(path)
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return cls.from_mapping(data, base=path.parent)


def _parse_headers(value: Any) -> dict[str, dict[str, str]]:
    if value is None:
        return {}
    if not isinstance(value, dict) or set(value) - set(BACKENDS):
        raise CaptureError(f"headers must map a backend ({', '.join(BACKENDS)}) to headers")
    out = {}
    for backend, hdrs in sorted(value.items()):
        if not isinstance(hdrs, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in hdrs.items()
        ):
            raise CaptureError(f"headers.{backend} must map header names to strings")
        for name in hdrs:
            lowered = name.lower()
            if lowered in _RESERVED_HEADERS or any(
                w in lowered for w in ("token", "password", "secret", "key")
            ):
                raise CaptureError(
                    f"headers.{backend}: {name} carries credentials; use environment variables"
                )
        out[backend] = dict(hdrs)
    return out


def auth_headers(backend: str, env: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ if env is None else env
    headers = {}
    token = env.get(f"{backend.upper()}_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    org = env.get(f"{backend.upper()}_ORG_ID")
    if org:
        headers["X-Scope-OrgID"] = org
    return headers


@dataclass
class CaptureReport:
    window: tuple[datetime, datetime]
    counts: dict[str, int] = field(default_factory=dict)
    written: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)  # data is missing: read before using


# -- helpers -----------------------------------------------------------------------------


def _ns(dt: datetime) -> int:
    return int(dt.timestamp() * 1_000_000_000)


def _from_ns(value: Any) -> datetime:
    ns = int(value)
    return datetime.fromtimestamp(ns // 1_000_000_000, tz=timezone.utc) + timedelta(
        microseconds=(ns % 1_000_000_000) // 1000
    )


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _service(labels: dict[str, str], keys: tuple[str, ...]) -> str | None:
    for k in keys:
        if labels.get(k):
            return labels[k]
    return None


def _hex_id(value: Any, nbytes: int) -> str | None:
    """OTLP JSON ids are hex; some Tempo versions return base64. Normalise to hex."""
    if not value:
        return None
    s = str(value)
    if len(s) == nbytes * 2:
        try:
            int(s, 16)
            return s.lower()
        except ValueError:
            pass
    try:
        raw = base64.b64decode(s, validate=True)
    except (binascii.Error, ValueError):
        raise CaptureError(f"span/trace id {s!r} is neither hex nor base64") from None
    if len(raw) != nbytes:
        raise CaptureError(f"id {s!r} decodes to {len(raw)} bytes, expected {nbytes}")
    return raw.hex()


def _search_trace_id(value: Any) -> str:
    """Tempo search returns hex trace ids, sometimes without leading zeros."""
    s = str(value or "")
    if s and len(s) <= 32 and all(c in "0123456789abcdefABCDEF" for c in s):
        return s.rjust(32, "0").lower()
    return _hex_id(s, 16) or ""


def _attr_value(v: dict[str, Any]) -> str:
    for key in ("stringValue", "intValue", "doubleValue", "boolValue"):
        if key in v:
            val = v[key]
            return str(val).lower() if key == "boolValue" else str(val)
    if "arrayValue" in v:
        return json.dumps([_attr_value(x) for x in v["arrayValue"].get("values", [])])
    return json.dumps(v, sort_keys=True)


def _attrs(items: list[dict[str, Any]] | None) -> dict[str, str]:
    return {a["key"]: _attr_value(a.get("value") or {}) for a in items or [] if "key" in a}


# -- capture -----------------------------------------------------------------------------


class Capturer:
    def __init__(
        self,
        config: CaptureConfig,
        get: Get = urllib_get,
        env: dict[str, str] | None = None,
    ) -> None:
        self.config = config
        self.get = get
        self.env = env

    def _call(self, backend: str, url: str, params: dict[str, Any]) -> Any:
        try:
            headers = {**self.config.headers.get(backend, {}), **auth_headers(backend, self.env)}
            return self.get(url, params, headers)
        except CaptureError:
            raise
        except (
            OSError,
            ValueError,
        ) as e:  # URLError/HTTPError are OSErrors; bad JSON is ValueError
            raise CaptureError(f"{backend} request to {url} failed: {e}") from None

    # dependencies without traces

    def dependency_edges(self, end: datetime) -> set[tuple[str, str]]:
        """``(caller, callee)`` pairs from Prometheus series that carry a client and a
        server label (service-graph or service-mesh metrics), evaluated at ``end``. The
        query should cover the window itself, e.g.
        ``sum by (client, server) (increase(traces_service_graph_request_total[2h]))``."""
        edges: set[tuple[str, str]] = set()
        for spec in self.config.dependency_metrics:
            data = self._call(
                "prometheus",
                f"{self.config.prometheus_url}/api/v1/query",
                {"query": spec["query"], "time": end.timestamp()},
            )
            if not isinstance(data, dict) or data.get("status") != "success":
                raise CaptureError(f"prometheus query {spec['query']!r} failed: {data!r:.200}")
            for series in data["data"].get("result", []):
                labels = series.get("metric", {})
                client = str(labels.get(spec["client_label"]) or "")
                server = str(labels.get(spec["server_label"]) or "")
                if client and server and client != server:
                    edges.add((client, server))
        return edges

    # metrics

    def metrics(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        step = self.config.step_seconds
        chunk = timedelta(seconds=step * (PROM_MAX_POINTS - 1))
        rows: dict[tuple, dict[str, Any]] = {}
        for spec in self.config.metrics:
            t = start
            while t <= end:
                t_end = min(end, t + chunk)
                data = self._call(
                    "prometheus",
                    f"{self.config.prometheus_url}/api/v1/query_range",
                    {
                        "query": spec["query"],
                        "start": t.timestamp(),
                        "end": t_end.timestamp(),
                        "step": step,
                    },
                )
                if not isinstance(data, dict) or data.get("status") != "success":
                    raise CaptureError(f"prometheus query {spec['query']!r} failed: {data!r:.200}")
                for series in data["data"].get("result", []):
                    labels = {k: str(v) for k, v in series.get("metric", {}).items()}
                    name = labels.pop("__name__", None) or spec.get("name")
                    if not name:
                        raise CaptureError(
                            f"query {spec['query']!r} returns series without a name; add 'name'"
                        )
                    mtype = spec.get("type") or (
                        "counter" if name.endswith(COUNTER_SUFFIXES) else "gauge"
                    )
                    service = _service(labels, self.config.service_labels)
                    for ts, value in series.get("values", []):
                        when = datetime.fromtimestamp(float(ts), tz=timezone.utc)
                        key = (name, tuple(sorted(labels.items())), when)
                        rows[key] = {
                            "timestamp": when, "metric": name, "type": mtype,
                            "value": float(value), "service": service, "labels": labels,
                        }  # fmt: skip
                t = t_end + timedelta(seconds=step)
        return [r for r in rows.values() if start <= r["timestamp"] <= end]

    # logs

    def logs(self, start: datetime, end: datetime, report: CaptureReport) -> list[dict[str, Any]]:
        rows: dict[tuple, dict[str, Any]] = {}
        full = False
        for spec in self.config.logs:
            limit = int(spec.get("limit", 5000))
            cursor = _ns(start)
            while cursor <= _ns(end):
                data = self._call(
                    "loki",
                    f"{self.config.loki_url}/loki/api/v1/query_range",
                    {"query": spec["query"], "start": cursor, "end": _ns(end),
                     "limit": limit, "direction": "forward"},
                )  # fmt: skip
                if not isinstance(data, dict) or data.get("status") != "success":
                    raise CaptureError(f"loki query {spec['query']!r} failed: {data!r:.200}")
                got, newest = 0, cursor
                for stream in data["data"].get("result", []):
                    labels = {k: str(v) for k, v in stream.get("stream", {}).items()}
                    for value in stream.get("values", []):
                        ts, line = int(value[0]), value[1]
                        meta = value[2] if len(value) > 2 and isinstance(value[2], dict) else {}
                        all_labels = {**labels, **{k: str(v) for k, v in meta.items()}}
                        key = (ts, line, tuple(sorted(all_labels.items())))
                        rows[key] = {
                            "timestamp": _from_ns(ts),
                            "service": _service(all_labels, self.config.service_labels),
                            "severity": all_labels.get("level")
                            or all_labels.get("severity_text")
                            or all_labels.get("detected_level"),
                            "body": line,
                            "labels": all_labels,
                            "trace_id": all_labels.get("trace_id") or all_labels.get("traceid"),
                            "span_id": all_labels.get("span_id") or all_labels.get("spanid"),
                        }
                        got += 1
                        newest = max(newest, ts)
                if len(rows) >= self.config.max_log_lines:
                    full = True
                    reached = _from_ns(newest).isoformat().replace("+00:00", "Z")
                    report.warnings.append(
                        f"logs stopped at max_log_lines ({self.config.max_log_lines}) "
                        f"while reading {spec['query']!r}: reached {reached}, window ends "
                        f"{end.isoformat().replace('+00:00', 'Z')}; the end of the window "
                        "(where the incident is) is missing. Narrow the queries"
                    )
                    break
                if got < limit:
                    break
                cursor = newest + 1
            if full:
                break  # later queries would only add more rows past the cap
        out = [r for r in rows.values() if start <= r["timestamp"] <= end]
        # keep the earliest lines: paging is forward, so the cap cuts off the end
        out.sort(key=lambda r: (r["timestamp"], r["service"] or "", r["body"]))
        return out[: self.config.max_log_lines]

    # traces

    def traces(self, start: datetime, end: datetime, report: CaptureReport) -> list[dict[str, Any]]:
        ids: list[str] = []
        for spec in self.config.traces:
            data = self._call(
                "tempo",
                f"{self.config.tempo_url}/api/search",
                {"q": spec["query"], "start": int(start.timestamp()), "end": int(end.timestamp()),
                 "limit": int(spec.get("limit", self.config.max_traces))},
            )  # fmt: skip
            for t in (data or {}).get("traces", []):
                tid = _search_trace_id(t.get("traceID"))
                if tid not in ids:
                    ids.append(tid)
        if len(ids) > self.config.max_traces:
            report.notes.append(f"traces stopped at max_traces ({self.config.max_traces})")
            ids = ids[: self.config.max_traces]
        spans: dict[tuple[str, str], dict[str, Any]] = {}
        for tid in sorted(ids):
            data = self._call("tempo", f"{self.config.tempo_url}/api/traces/{tid}", {})
            for span in _otlp_spans(data):
                if start <= span["end_time"] <= end:
                    spans[(span["trace_id"], span["span_id"])] = span
        return list(spans.values())

    # changes

    def changes(self, start: datetime, end: datetime) -> list[dict[str, Any]]:
        if not self.config.grafana_url:
            return []
        data = self._call(
            "grafana",
            f"{self.config.grafana_url}/api/annotations",
            {"from": int(start.timestamp() * 1000), "to": int(end.timestamp() * 1000),
             "tags": ANNOTATION_TAG, "limit": 1000},
        )  # fmt: skip
        out = []
        for a in data or []:
            tags = a.get("tags") or []
            if ANNOTATION_TAG not in tags:
                continue
            tagmap = dict(t.split(":", 1) for t in tags if ":" in t)
            when = datetime.fromtimestamp(int(a["time"]) / 1000, tz=timezone.utc)
            if not start <= when <= end:
                continue
            entry = {"timestamp": _iso(when), "type": tagmap.get("type", "infra")}
            if tagmap.get("service"):
                entry["service"] = tagmap["service"]
            entry["description"] = str(a.get("text", "")).strip()
            out.append(entry)
        out.sort(key=lambda c: (c["timestamp"], c.get("service", ""), c["description"]))
        return out


def _otlp_spans(data: Any) -> list[dict[str, Any]]:
    """Spans from a Tempo trace response: v1 ``{"batches": [...]}`` or v2
    ``{"trace": {"resourceSpans": [...]}}`` / ``{"resourceSpans": [...]}``."""
    if isinstance(data, dict) and "trace" in data:
        data = data["trace"]
    batches = (data or {}).get("batches") or (data or {}).get("resourceSpans") or []
    out = []
    for batch in batches:
        resource = _attrs((batch.get("resource") or {}).get("attributes"))
        service = resource.get("service.name", "unknown")
        scopes = batch.get("scopeSpans") or batch.get("instrumentationLibrarySpans") or []
        for scope in scopes:
            for s in scope.get("spans", []):
                start, end = _from_ns(s["startTimeUnixNano"]), _from_ns(s["endTimeUnixNano"])
                status = s.get("status") or {}
                code = STATUS.get(status.get("code"), "unset")
                out.append(
                    {
                        "trace_id": _hex_id(s.get("traceId"), 16),
                        "span_id": _hex_id(s.get("spanId"), 8),
                        "parent_span_id": _hex_id(s.get("parentSpanId"), 8),
                        "service": service,
                        "name": s.get("name", ""),
                        "kind": SPAN_KINDS.get(s.get("kind"), "internal"),
                        "start_time": start,
                        "end_time": end,
                        "duration_ms": (end - start).total_seconds() * 1000,
                        "status_code": code,
                        "status_message": status.get("message") or None,
                        "attributes": _attrs(s.get("attributes")),
                    }
                )
    return out


def compose_edges(path: str | Path) -> set[tuple[str, str]]:
    """``(service, dependency)`` pairs from a Docker Compose file's ``depends_on`` (list or
    mapping form). Compose service names are used as they are; they should match the
    service labels in the telemetry."""
    try:
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    except OSError as e:
        raise CaptureError(f"compose_file {path}: {e.strerror or e}") from None
    except yaml.YAMLError as e:
        raise CaptureError(f"compose_file {path}: not valid YAML ({e})") from None
    services = data.get("services") if isinstance(data, dict) else None
    if not isinstance(services, dict):
        raise CaptureError(f"compose_file {path}: no services mapping")
    edges = set()
    for name, svc in services.items():
        deps = (svc or {}).get("depends_on") or []
        for dep in deps if isinstance(deps, (list, dict)) else []:
            if str(dep) != str(name):
                edges.add((str(name), str(dep)))
    return edges


def derive_topology(
    spans: list[dict[str, Any]],
    services: set[str],
    edges: set[tuple[str, str]] | frozenset[tuple[str, str]] = frozenset(),
) -> dict[str, Any]:
    """Services and dependencies. From spans: a span whose parent belongs to another
    service means the parent's service calls this one. ``edges`` adds ``(caller, callee)``
    pairs from sources without traces (Compose ``depends_on``, client/server metrics)."""
    by_id = {(s["trace_id"], s["span_id"]): s for s in spans}
    deps: dict[str, set[str]] = {s: set() for s in services}
    for s in spans:
        deps.setdefault(s["service"], set())
        parent = by_id.get((s["trace_id"], s["parent_span_id"]))
        if parent and parent["service"] != s["service"]:
            deps.setdefault(parent["service"], set()).add(s["service"])
    for caller, callee in edges:
        deps.setdefault(caller, set()).add(callee)
        deps.setdefault(callee, set())
    return {
        "services": [
            {"name": name, "depends_on": sorted(d)} for name, d in sorted(deps.items()) if name
        ]
    }


def capture_pack(pack: str | Path, capturer: Capturer) -> CaptureReport:
    """Capture telemetry, changes and (if missing) topology into ``pack``."""
    from ..telemetry_layout import write_table

    root = Path(pack)
    manifest = yaml.safe_load((root / "manifest.yaml").read_text(encoding="utf-8")) or {}
    try:
        t0 = parse_ts(manifest["t0"])
        start = t0 - timedelta(minutes=int(manifest.get("telemetry_window_before_minutes", 0)))
        end = t0 + timedelta(minutes=int(manifest["duration_minutes"]))
    except (KeyError, TypeError, ValueError):
        raise CaptureError(
            "manifest.yaml needs t0 and duration_minutes to set the window"
        ) from None
    targets = [root / "telemetry" / f"{n}.parquet" for n in ("metrics", "logs", "traces")]
    existing = [str(p.relative_to(root)) for p in targets if p.exists()]
    if existing:
        raise CaptureError(f"{', '.join(existing)} already exist; capture into a fresh pack")

    report = CaptureReport((start, end))
    cfg = capturer.config
    metrics = capturer.metrics(start, end) if cfg.metrics else []
    logs = capturer.logs(start, end, report) if cfg.logs else []
    spans = capturer.traces(start, end, report) if cfg.traces else []
    changes = capturer.changes(start, end)
    report.counts = {
        "metrics": len(metrics),
        "logs": len(logs),
        "spans": len(spans),
        "changes": len(changes),
    }

    for table, rows in (("metrics", metrics), ("logs", logs), ("traces", spans)):
        if rows:
            path = write_table(table, rows, root / "telemetry" / f"{table}.parquet")
            report.written.append(str(path.relative_to(root)))
        elif getattr(cfg, table):
            report.notes.append(f"{table}: queries returned nothing in the window")

    changes_path = root / "changes.json"
    if cfg.grafana_url:
        rendered = json.loads(changes_path.read_text()) if changes_path.exists() else []
        if rendered and rendered != changes:
            report.notes.append(
                "changes.json from the scenario differs from Grafana annotations; kept the "
                "rendered file (compare them before publishing)"
            )
        elif not rendered:
            changes_path.write_text(json.dumps(changes, indent=2) + "\n", encoding="utf-8")
            report.written.append("changes.json")

    topo = root / "topology.json"
    if not topo.exists():
        services = {r["service"] for r in metrics + logs if r.get("service")}
        edges: set[tuple[str, str]] = set()
        sources = ["spans"] if spans else []
        if cfg.compose_file is not None:
            edges |= compose_edges(cfg.compose_file)
            sources.append("compose depends_on")
        if cfg.dependency_metrics:
            edges |= capturer.dependency_edges(end)
            sources.append("client/server metrics")
        topo.write_text(
            json.dumps(derive_topology(spans, services, edges), indent=2) + "\n",
            encoding="utf-8",
        )
        how = ", ".join(sources) if sources else "service labels only: no dependencies"
        report.written.append(f"topology.json (derived from {how})")
        if not sources:
            report.notes.append(
                "topology.json has no dependencies: add traces, compose_file or "
                "dependency_metrics to the capture config (docs/CAPTURE.md)"
            )
    return report

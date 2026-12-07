"""IRB-604: bench pack capture turns Prometheus/Loki/Tempo/Grafana responses into a pack.

No network: a fake GET serves canned API responses keyed by path.
"""

import base64
import json
from datetime import datetime, timedelta, timezone
from itertools import pairwise
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml

pytest.importorskip("duckdb")
pytest.importorskip("pyarrow")

from replay_bench.agent_tools import IncidentWorld
from replay_bench.cli import main
from replay_bench.lab import capture as capture_mod
from replay_bench.lab.capture import (
    CaptureConfig,
    CaptureError,
    Capturer,
    auth_headers,
    capture_pack,
    compose_edges,
    derive_topology,
)
from replay_bench.latency import LatencyModel
from replay_bench.pack import load_pack_for_agent, validate_pack
from replay_bench.scenario import load_scenario, render, write_rendered

ROOT = Path(__file__).parent.parent
SCENARIO = ROOT / "lab" / "scenarios" / "example-payment-flag.yaml"
FAULT_AT = datetime(2026, 1, 10, 14, 0, tzinfo=timezone.utc)
ALERT_AT = datetime(2026, 1, 10, 14, 4, 30, tzinfo=timezone.utc)
START = ALERT_AT - timedelta(minutes=35)  # rendered window: 35 min before t0
END = ALERT_AT + timedelta(minutes=45)
TRACE_A = "0af7651916cd43dd8448eb211c80319c"
TRACE_B = "00000000000000000000000000abcdef"
CONFIG = {
    "prometheus_url": "http://prom.test",
    "loki_url": "http://loki.test",
    "tempo_url": "http://tempo.test",
    "grafana_url": "http://grafana.test",
    "metrics": [{"query": '{__name__=~"http_requests_total|process_cpu_ratio"}'}],
    "logs": [{"query": '{service_name=~".+"}', "limit": 2}],
    "traces": [{"query": "{}"}],
    "step_seconds": 60,
}


def _ns(dt):
    return str(int(dt.timestamp() * 1e9))


def _b64(hexid):
    return base64.b64encode(bytes.fromhex(hexid)).decode()


def _prom(params):
    start, end, step = float(params["start"]), float(params["end"]), int(params["step"])
    times = [start + i * step for i in range(int((end - start) // step) + 1)]
    return {
        "status": "success",
        "data": {
            "resultType": "matrix",
            "result": [
                {
                    "metric": {
                        "__name__": "http_requests_total",
                        "service_name": "checkout",
                        "code": "500",
                    },
                    "values": [[t, str(int(t) % 1000)] for t in times],
                },
                {
                    "metric": {"__name__": "process_cpu_ratio", "service_name": "payment"},
                    "values": [[t, "0.25"] for t in times],
                },
                {  # outside the window: must be dropped
                    "metric": {"__name__": "process_cpu_ratio", "service_name": "ad"},
                    "values": [[(START - timedelta(hours=1)).timestamp(), "0.1"]],
                },
            ],
        },
    }


LOG_LINES = [  # (time, service, line)
    (FAULT_AT + timedelta(seconds=5), "payment", "charge failed: injected failure"),
    (FAULT_AT + timedelta(seconds=6), "checkout", "payment call returned 500"),
    (FAULT_AT + timedelta(seconds=7), "checkout", "payment call returned 500"),
    (FAULT_AT + timedelta(seconds=9), "payment", "charge failed: injected failure"),
    (FAULT_AT + timedelta(seconds=11), "checkout", "retrying payment"),
]


def _loki(params):
    start, limit = int(params["start"]), int(params["limit"])
    picked = [x for x in LOG_LINES if int(_ns(x[0])) >= start][:limit]
    streams = {}
    for t, svc, line in picked:
        streams.setdefault(svc, []).append(
            [_ns(t), line, {"trace_id": TRACE_A}] if svc == "payment" else [_ns(t), line]
        )
    return {
        "status": "success",
        "data": {
            "resultType": "streams",
            "result": [
                {"stream": {"service_name": svc, "level": "error"}, "values": vals}
                for svc, vals in sorted(streams.items())
            ],
        },
    }


def _span(trace, span, parent, name, kind, start, ms, error=False, b64=False):
    enc = _b64 if b64 else (lambda x: x)
    out = {
        "traceId": enc(trace),
        "spanId": enc(span),
        "name": name,
        "kind": kind,
        "startTimeUnixNano": _ns(start),
        "endTimeUnixNano": _ns(start + timedelta(milliseconds=ms)),
        "attributes": [
            {"key": "http.status_code", "value": {"intValue": "500" if error else "200"}}
        ],
        "status": {"code": "STATUS_CODE_ERROR", "message": "charge declined"} if error else {},
    }
    if parent:
        out["parentSpanId"] = enc(parent)
    return out


def _tempo_trace(tid):
    t = FAULT_AT + timedelta(seconds=30)
    if tid == TRACE_A:  # v1 shape, base64 ids
        return {
            "batches": [
                {
                    "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "checkout"}}]},
                    "scopeSpans": [{"spans": [
                        _span(TRACE_A, "1111111111111111", None, "PlaceOrder", "SPAN_KIND_SERVER", t, 900, b64=True),
                    ]}],
                },
                {
                    "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "payment"}}]},
                    "instrumentationLibrarySpans": [{"spans": [
                        _span(TRACE_A, "2222222222222222", "1111111111111111", "Charge", 2, t, 800, True, b64=True),
                    ]}],
                },
            ]
        }  # fmt: skip
    return {  # v2 shape, hex ids
        "trace": {
            "resourceSpans": [
                {
                    "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "frontend"}}]},
                    "scopeSpans": [{"spans": [
                        _span(TRACE_B, "3333333333333333", None, "GET /", "SPAN_KIND_SERVER", t, 50),
                        _span(TRACE_B, "4444444444444444", "3333333333333333", "GetCart", "SPAN_KIND_CLIENT", t, 20),
                    ]}],
                }
            ]
        }
    }  # fmt: skip


ANNOTATIONS = [
    {"time": int((FAULT_AT - timedelta(minutes=14)).timestamp() * 1000), "text": "ad v1.8.0: new banner copy",
     "tags": ["irb-change", "service:ad", "type:deploy"]},
    {"time": int(FAULT_AT.timestamp() * 1000), "text": "Flag rollout: payment-retry-tuning variant enabled",
     "tags": ["irb-change", "service:payment", "type:flag"]},
    {"time": int(FAULT_AT.timestamp() * 1000), "text": "someone's dashboard note", "tags": ["manual"]},
]  # fmt: skip


class FakeStack:
    def __init__(self):
        self.calls = []

    def __call__(self, url, params, headers):
        self.calls.append((url, dict(params), dict(headers)))
        if url == "http://prom.test/api/v1/query_range":
            return _prom(params)
        if url == "http://loki.test/loki/api/v1/query_range":
            return _loki(params)
        if url == "http://tempo.test/api/search":
            return {"traces": [{"traceID": TRACE_A}, {"traceID": "abcdef"}]}
        if url.startswith("http://tempo.test/api/traces/"):
            return _tempo_trace(url.rsplit("/", 1)[1])
        if url == "http://grafana.test/api/annotations":
            return ANNOTATIONS
        raise AssertionError(f"unexpected URL {url}")


def _pack(tmp_path, with_changes=True, name="lab-capture"):
    files = render(load_scenario(SCENARIO), FAULT_AT, ALERT_AT, pack_id=name)
    if not with_changes:
        files.pop("changes.json")
    return write_rendered(files, tmp_path / name)


def _capture(pack, config=None, stack=None, env=None):
    stack = stack or FakeStack()
    cap = Capturer(CaptureConfig.from_mapping(config or CONFIG), get=stack, env=env or {})
    return capture_pack(pack, cap), stack


# -- end to end --------------------------------------------------------------------------


def test_captured_pack_validates_and_serves(tmp_path):
    pack = _pack(tmp_path)
    report, _ = _capture(pack)
    assert report.window == (START, END)
    assert (
        report.counts["logs"] == 5 and report.counts["spans"] == 4 and report.counts["changes"] == 2
    )
    assert set(report.written) >= {
        "telemetry/metrics.parquet",
        "telemetry/logs.parquet",
        "telemetry/traces.parquet",
        "topology.json (derived from spans)",
    }
    assert validate_pack(pack) == []
    with IncidentWorld.open(load_pack_for_agent(pack), latency=LatencyModel.off()) as w:
        q = w.query_metrics("process_cpu_ratio")
        assert q["result"][0]["metric"]["service_name"] == "payment"
        logs = w.search_logs('{service_name="payment"} |= "charge failed"')
        assert sum(len(s["values"]) for s in logs["result"]) == 2
        trace = w.get_traces(trace_id=TRACE_A)
        assert {s["service"] for s in trace["spans"]} == {"checkout", "payment"}


def test_metrics_shape_and_window(tmp_path):
    import pyarrow.parquet as pq

    pack = _pack(tmp_path)
    _capture(pack)
    rows = pq.read_table(pack / "telemetry" / "metrics.parquet").to_pylist()
    types = {r["metric"]: r["type"] for r in rows}
    assert types == {"http_requests_total": "counter", "process_cpu_ratio": "gauge"}
    assert all(START <= r["timestamp"] <= END for r in rows)
    assert {r["service"] for r in rows} == {"checkout", "payment"}  # 'ad' row was outside
    assert dict(rows[0]["labels"]).get("__name__") is None


def test_prometheus_queries_are_chunked(tmp_path, monkeypatch):
    monkeypatch.setattr(capture_mod, "PROM_MAX_POINTS", 20)
    pack = _pack(tmp_path)
    _, stack = _capture(pack)
    prom = [c for c in stack.calls if "query_range" in c[0] and "prom" in c[0]]
    assert len(prom) == 5  # 80 minutes of 1-minute steps in 19-step chunks
    spans = [(float(c[1]["start"]), float(c[1]["end"])) for c in prom]
    assert spans[0][0] == START.timestamp() and spans[-1][1] == END.timestamp()
    for (_, e1), (s2, _) in pairwise(spans):
        assert s2 == e1 + 60  # no gaps, no overlaps


def test_loki_pages_forward(tmp_path):
    import pyarrow.parquet as pq

    pack = _pack(tmp_path)
    _, stack = _capture(pack)
    loki = [c for c in stack.calls if "loki" in c[0]]
    assert len(loki) == 3  # limit 2: pages of 2, 2, 1
    rows = pq.read_table(pack / "telemetry" / "logs.parquet").to_pylist()
    assert [r["body"] for r in rows][:2] == [
        "charge failed: injected failure",
        "payment call returned 500",
    ]
    payment = [r for r in rows if r["service"] == "payment"]
    assert all(r["trace_id"] == TRACE_A and r["severity"] == "error" for r in payment)


def test_log_cap_warns_with_the_time_reached_and_keeps_the_earliest_lines(tmp_path):
    import pyarrow.parquet as pq

    pack = _pack(tmp_path)
    second = '{service_name="ad"}'
    config = {
        **CONFIG,
        "max_log_lines": 3,
        "logs": [CONFIG["logs"][0], {"query": second, "limit": 2}],
    }
    report, stack = _capture(pack, config)
    (warning,) = report.warnings
    assert "max_log_lines (3)" in warning and "reached 2026-01-10T14:00:09Z" in warning
    assert "window ends" in warning and "missing" in warning
    assert not any(c[1].get("query") == second for c in stack.calls)  # stopped all queries
    rows = pq.read_table(pack / "telemetry" / "logs.parquet").to_pylist()
    assert [r["body"] for r in rows] == [
        "charge failed: injected failure",
        "payment call returned 500",
        "payment call returned 500",
    ]


def test_traces_v1_v2_base64_and_hex(tmp_path):
    import pyarrow.parquet as pq

    pack = _pack(tmp_path)
    _capture(pack)
    rows = {
        r["span_id"]: r for r in pq.read_table(pack / "telemetry" / "traces.parquet").to_pylist()
    }
    charge = rows["2222222222222222"]
    assert (charge["trace_id"], charge["parent_span_id"]) == (TRACE_A, "1111111111111111")
    assert (charge["kind"], charge["status_code"], charge["status_message"]) == (
        "server",
        "error",
        "charge declined",
    )
    assert charge["duration_ms"] == pytest.approx(800)
    assert dict(charge["attributes"])["http.status_code"] == "500"
    assert rows["4444444444444444"]["trace_id"] == TRACE_B  # short search id padded
    assert rows["3333333333333333"]["parent_span_id"] is None


def test_topology_from_spans(tmp_path):
    pack = _pack(tmp_path)
    _capture(pack)
    topo = json.loads((pack / "topology.json").read_text())
    by_name = {s["name"]: s["depends_on"] for s in topo["services"]}
    assert by_name["checkout"] == ["payment"]
    assert by_name["payment"] == []
    assert "frontend" in by_name


def test_derive_topology_includes_services_without_spans():
    assert derive_topology([], {"b", "a"}) == {
        "services": [{"name": "a", "depends_on": []}, {"name": "b", "depends_on": []}]
    }


COMPOSE = """
services:
  frontend:
    image: x
    depends_on: [checkout, frontend]
  checkout:
    depends_on:
      payment: {condition: service_started}
      cart: {condition: service_healthy}
  payment: {}
  cart:
"""


class GraphStack(FakeStack):
    """FakeStack plus a service-graph instant query."""

    def __call__(self, url, params, headers):
        if url == "http://prom.test/api/v1/query":
            self.calls.append((url, dict(params), dict(headers)))
            result = [
                {"metric": {"client": "checkout", "server": "currency"}, "value": [0, "4"]},
                {"metric": {"client": "checkout", "server": "checkout"}, "value": [0, "1"]},
                {"metric": {"client": "", "server": "ad"}, "value": [0, "1"]},
            ]
            return {"status": "success", "data": {"resultType": "vector", "result": result}}
        return super().__call__(url, params, headers)


def test_compose_edges_list_and_mapping_forms(tmp_path):
    path = tmp_path / "compose.yaml"
    path.write_text(COMPOSE)
    assert compose_edges(path) == {
        ("frontend", "checkout"),
        ("checkout", "payment"),
        ("checkout", "cart"),
    }  # self-dependencies are dropped


@pytest.mark.parametrize("text, message", [("services: []\n", "no services"), (":\n  - [", "YAML")])
def test_bad_compose_files(tmp_path, text, message):
    path = tmp_path / "compose.yaml"
    path.write_text(text)
    with pytest.raises(CaptureError, match=message):
        compose_edges(path)
    with pytest.raises(CaptureError, match="compose_file"):
        compose_edges(tmp_path / "missing.yaml")


def test_topology_without_traces_from_compose_and_metrics(tmp_path):
    pack = _pack(tmp_path)
    (tmp_path / "compose.yaml").write_text(COMPOSE)
    cfg_file = tmp_path / "capture.yaml"
    config = {
        **{k: v for k, v in CONFIG.items() if k not in ("tempo_url", "traces")},
        "compose_file": "compose.yaml",  # relative to the config file
        "dependency_metrics": [
            {"query": "sum by (client, server) (x)", "client_label": "client",
             "server_label": "server"}
        ],
    }  # fmt: skip
    cfg_file.write_text(yaml.safe_dump(config))
    stack = GraphStack()
    cap = Capturer(CaptureConfig.load(cfg_file), get=stack, env={})
    report = capture_pack(pack, cap)
    topo = json.loads((pack / "topology.json").read_text())
    by_name = {s["name"]: s["depends_on"] for s in topo["services"]}
    assert by_name["checkout"] == ["cart", "currency", "payment"]
    assert by_name["frontend"] == ["checkout"] and by_name["currency"] == []
    assert (
        "topology.json (derived from compose depends_on, client/server metrics)" in report.written
    )
    (query,) = [c for c in stack.calls if c[0].endswith("/api/v1/query")]
    assert query[1]["time"] == END.timestamp()


def test_topology_without_any_dependency_source_says_so(tmp_path):
    pack = _pack(tmp_path)
    config = {k: v for k, v in CONFIG.items() if k not in ("tempo_url", "traces")}
    report, _ = _capture(pack, config)
    assert "topology.json (derived from service labels only: no dependencies)" in report.written
    assert any("no dependencies" in n for n in report.notes)


@pytest.mark.parametrize(
    "extra, message",
    [
        ({"dependency_metrics": [{"query": "x"}]}, "client_label and server_label"),
        ({"dependency_metrics": "x"}, "must be a list"),
    ],
)
def test_dependency_metric_config(extra, message):
    with pytest.raises(CaptureError, match=message):
        CaptureConfig.from_mapping({**CONFIG, **extra})
    spec = [{"query": "x", "client_label": "c", "server_label": "s"}]
    with pytest.raises(CaptureError, match="need prometheus_url"):
        CaptureConfig.from_mapping({"dependency_metrics": spec})


# -- changes -----------------------------------------------------------------------------


def test_changes_from_annotations_when_none_rendered(tmp_path):
    pack = _pack(tmp_path, with_changes=False)
    report, _ = _capture(pack)
    changes = json.loads((pack / "changes.json").read_text())
    assert changes == [
        {"timestamp": "2026-01-10T13:46:00Z", "type": "deploy", "service": "ad",
         "description": "ad v1.8.0: new banner copy"},
        {"timestamp": "2026-01-10T14:00:00Z", "type": "flag", "service": "payment",
         "description": "Flag rollout: payment-retry-tuning variant enabled"},
    ]  # fmt: skip
    assert "changes.json" in report.written


def test_rendered_changes_are_kept_and_differences_noted(tmp_path):
    pack = _pack(tmp_path)
    before = (pack / "changes.json").read_text()
    report, _ = _capture(pack)
    assert (pack / "changes.json").read_text() == before
    assert any(
        "differs from Grafana annotations" in n for n in report.notes
    )  # one decoy not annotated


# -- safety ------------------------------------------------------------------------------


def test_credentials_come_from_env_only(tmp_path):
    env = {"PROMETHEUS_TOKEN": "p-tok", "LOKI_ORG_ID": "tenant-1", "GRAFANA_TOKEN": "g-tok"}
    assert auth_headers("prometheus", env) == {"Authorization": "Bearer p-tok"}
    assert auth_headers("loki", env) == {"X-Scope-OrgID": "tenant-1"}
    assert auth_headers("tempo", env) == {}
    pack = _pack(tmp_path)
    _, stack = _capture(pack, env=env)
    grafana = next(c for c in stack.calls if "grafana" in c[0])
    assert grafana[2]["Authorization"] == "Bearer g-tok"
    written = "".join(p.read_bytes().decode("latin-1") for p in pack.rglob("*") if p.is_file())
    assert "p-tok" not in written and "g-tok" not in written


@pytest.mark.parametrize(
    ("config", "message"),
    [
        ({"prometheus_url": "http://p", "prometheus_token": "x"}, "environment variables"),
        ({"loki": "x"}, "unknown capture config keys"),
        ({"prometheus_url": "prom:9090"}, "must be an http"),
        ({"metrics": [{"query": "up"}]}, "metrics queries need prometheus_url"),
        ({"prometheus_url": "http://p", "metrics": ["up"]}, "list of mappings"),
        ({"step_seconds": 0}, "step_seconds"),
    ],
)
def test_bad_capture_configs(config, message):
    with pytest.raises(CaptureError, match=message):
        CaptureConfig.from_mapping(config)


def test_never_overwrites_telemetry(tmp_path):
    pack = _pack(tmp_path)
    _capture(pack)
    with pytest.raises(CaptureError, match="already exist"):
        _capture(pack)


def test_backend_errors_name_the_backend(tmp_path):
    def down(url, params, headers):
        raise OSError("connection refused")

    pack = _pack(tmp_path)
    with pytest.raises(
        CaptureError, match="prometheus request to http://prom.test/api/v1/query_range failed"
    ):
        _capture(pack, stack=down)


def test_failed_query_is_reported(tmp_path):
    def bad_prom(url, params, headers):
        return {"status": "error", "error": "parse error"}

    with pytest.raises(CaptureError, match="prometheus query"):
        _capture(_pack(tmp_path), config={**CONFIG, "logs": [], "traces": []}, stack=bad_prom)


def test_unnamed_series_need_a_name(tmp_path):
    def prom(url, params, headers):
        return {
            "status": "success",
            "data": {"result": [{"metric": {"job": "x"}, "values": [[START.timestamp(), "1"]]}]},
        }

    cfg = {"prometheus_url": "http://prom.test", "metrics": [{"query": "sum(rate(x[5m]))"}]}
    with pytest.raises(CaptureError, match="add 'name'"):
        _capture(_pack(tmp_path), config=cfg, stack=prom)
    cfg["metrics"][0]["name"] = "x_rate"
    report, _ = _capture(_pack(tmp_path, name="lab-two"), config=cfg, stack=prom)
    assert report.counts["metrics"] == 1


def test_needs_a_window(tmp_path):
    pack = tmp_path / "p"
    pack.mkdir()
    (pack / "manifest.yaml").write_text(yaml.safe_dump({"id": "p"}))
    with pytest.raises(CaptureError, match="window"):
        _capture(pack)


def test_cli_reports_failures(tmp_path, capsys):
    cfg = tmp_path / "capture.yaml"
    cfg.write_text(yaml.safe_dump({"prometheus_url": "nope"}))
    assert main(["pack", "capture", str(_pack(tmp_path)), "--config", str(cfg)]) == 1
    assert "must be an http" in capsys.readouterr().out


def test_extra_headers_go_to_their_backend_only(tmp_path):
    """IRB-609: a non-secret query tag (e.g. so a lab's usage logs skip capture queries)."""
    config = {**CONFIG, "headers": {"prometheus": {"X-Query-Tags": "Source=tvt"}}}
    env = {"PROMETHEUS_TOKEN": "p-tok"}
    _, stack = _capture(_pack(tmp_path), config=config, env=env)
    prom = [c for c in stack.calls if urlsplit(c[0]).hostname == "prom.test"]
    others = [c for c in stack.calls if urlsplit(c[0]).hostname != "prom.test"]
    assert prom and all(c[2]["X-Query-Tags"] == "Source=tvt" for c in prom)
    assert all(c[2]["Authorization"] == "Bearer p-tok" for c in prom)  # env still wins
    assert others and all("X-Query-Tags" not in c[2] for c in others)


def test_manifestation_check_sends_the_extra_headers():
    from replay_bench.lab.seed import prometheus_query

    calls = []

    def get(url, params, headers):
        calls.append(headers)
        return {"status": "success", "data": {"result": [{"value": [0, "5"]}]}}

    config = CaptureConfig.from_mapping(
        {"prometheus_url": "http://prom.test", "headers": {"prometheus": {"X-Query-Tags": "a=b"}}}
    )
    query = prometheus_query(Capturer(config, get=get, env={}))
    assert query("up", datetime(2026, 1, 1, tzinfo=timezone.utc)) == 5.0
    assert calls == [{"X-Query-Tags": "a=b"}]


@pytest.mark.parametrize(
    ("headers", "message"),
    [
        ({"prom": {"X-A": "b"}}, "must map a backend"),
        ({"loki": ["X-A"]}, "header names to strings"),
        ({"loki": {"X-A": 1}}, "header names to strings"),
        ({"prometheus": {"Authorization": "Bearer x"}}, "carries credentials"),
        ({"loki": {"X-Scope-OrgID": "t"}}, "carries credentials"),
        ({"tempo": {"X-Api-Key": "k"}}, "carries credentials"),
    ],
)
def test_bad_extra_headers(headers, message):
    with pytest.raises(CaptureError, match=message):
        CaptureConfig.from_mapping({"headers": headers})

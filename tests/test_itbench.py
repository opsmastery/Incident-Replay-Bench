"""ITBench-Lite importer (IRB-505b). The fixture is a tiny synthetic scenario written in
the exact file formats of a real ITBench-Lite SRE snapshot (columns, quoting, Python-
literal dicts, watch-style Kubernetes events); the values are made up."""

from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

pytest.importorskip("pyarrow")

from replay_bench import itbench
from replay_bench.cli import main
from replay_bench.clock import SimulatedClock
from replay_bench.pack import load_pack_for_agent, load_truth, validate_pack
from replay_bench.store import TelemetryStore

GUID = "00000000-0000-4000-8000-0000000000aa"

GROUND_TRUTH = {
    "metadata": {"version": "v1"},
    "fault": [
        {
            "entity": {"name": "demo-ad-jvm-chaos", "group_id": "demo-ad-jvm-chaos"},
            "condition": "JVM stress injecting heap memory pressure on ad service",
            "category": "Resource",
            "fault_mechanism": "jvm_heap_stress",
        }
    ],
    "alerts": [{"id": "RequestLatency", "group_id": "frontend-service-1"}],
    "groups": [
        {
            "id": "demo-ad-jvm-chaos",
            "kind": "JVMChaos",
            "filter": ["demo-ad-jvm-chaos"],
            "namespace": "chaos-mesh",
            "root_cause": True,
        },
        {"id": "ad-pod-1", "kind": "Pod", "filter": ["ad-.*"], "namespace": "otel-demo"},
        {"id": "ad-service-1", "kind": "Service", "filter": ["ad\\b"], "namespace": "otel-demo"},
        {
            "id": "frontend-service-1",
            "kind": "Service",
            "filter": ["frontend\\b"],
            "namespace": "otel-demo",
        },
    ],
    "aliases": [["ad-service-1", "ad-pod-1"]],
    "propagations": [
        {"source": "demo-ad-jvm-chaos", "target": "ad-pod-1", "effect": "Ad pods run hot"},
        {"source": "ad-pod-1", "target": "ad-service-1", "effect": "Ad responds slowly"},
        {"source": "ad-service-1", "target": "frontend-service-1", "effect": "Pages slow"},
    ],
}


def _tsv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter="\t", lineterminator="\n")
        w.writerow(header)
        w.writerows(rows)


def _alert(name: str, service: str | None, active: str, **labels: str) -> dict:
    lab = {"alertname": name, "namespace": "otel-demo", **labels}
    if service:
        lab["service_name"] = service
    return {
        "labels": lab,
        "annotations": {"description": f"{name} in service {service}"},
        "state": "firing",
        "activeAt": active,
        "value": "1e+00",
    }


def _event(uid: str, when: str, reason: str, note: str, kind: str, name: str, ns: str) -> str:
    obj = {
        "apiVersion": "v1",
        "kind": "Event",
        "lastTimestamp": when,
        "message": note,
        "metadata": {"uid": uid, "namespace": ns, "name": f"{name}.1"},
        "involvedObject": {"kind": kind, "name": name, "namespace": ns},
        "reason": reason,
        "type": "Normal",
    }
    return json.dumps({"object": obj, "type": "ADDED"})


def make_scenario(root: Path) -> Path:
    sc = root / "Scenario-99"
    (sc / "alerts").mkdir(parents=True)
    (sc / "ground_truth.yaml").write_text(yaml.safe_dump(GROUND_TRUTH), encoding="utf-8")
    watchdog = {
        "labels": {"alertname": "Watchdog", "severity": "none"},
        "annotations": {"summary": "always firing"},
        "state": "firing",
        "activeAt": "2025-12-15T09:00:00Z",
    }
    housekeeping = _alert("PrometheusDown", None, "2025-12-15T10:00:00Z", namespace="prometheus")
    snaps = {
        "2025-12-15T10-01-00.100000": [watchdog, housekeeping],
        "2025-12-15T10-02-00.100000": [
            watchdog,
            housekeeping,
            _alert("RequestLatency", "frontend", "2025-12-15T10:01:30Z", severity="warning"),
        ],
        "2025-12-15T10-03-00.100000": [
            watchdog,
            _alert("RequestLatency", "frontend", "2025-12-15T10:01:30Z", severity="warning"),
            {**_alert("RequestErrorRate", "ad", "2025-12-15T10:02:30Z"), "state": "pending"},
        ],
    }
    for stamp, alerts in snaps.items():
        (sc / "alerts" / f"alerts_at_{stamp}.json").write_text(json.dumps(alerts))
    # the other file shape: {"data": {"alerts": [...]}}, no time in its name
    (sc / "alerts" / "alerts_in_alerting_state_2025-12-15T100300Z.json").write_text(
        json.dumps({"data": {"alerts": []}, "status": "success"})
    )

    pod_tags = (
        "{'pod': 'ad-554b849958-fcl25', 'namespace': 'otel-demo', "
        "'service': 'prometheus-kube-prometheus-kubelet', 'container': 'ad'}"
    )
    _tsv(
        sc / "metrics" / "pod_ad-554b849958-fcl25_raw.tsv",
        ["metric_name", "timestamp", "value", "pod_name", "namespace", "tags"],
        [
            [
                "container_memory_working_set_bytes",
                f"2025-12-15 10:0{m}:15.861",
                str(4e8 + m * 1e8),
                "ad-554b849958-fcl25",
                "otel-demo",
                pod_tags,
            ]
            for m in range(5)
        ]
        + [["container_cpu_usage_seconds_total", "2025-12-15 10:00:15.861", "nan", "x", "y", ""]],
    )
    svc_tags = "{'service': 'otel-collector', 'service_name': 'frontend', 'le': '100.0'}"
    _tsv(
        sc / "metrics" / "service_frontend_raw.tsv",
        [
            "metric_name",
            "timestamp",
            "value",
            "service_name",
            "namespace",
            "bucket_le",
            "tags",
            "metric_type",
            "status_code",
        ],
        [
            [
                "traces_span_metrics_duration_milliseconds_bucket",
                f"2025-12-15 10:0{m}:36.426",
                str(10 * m),
                "frontend",
                "otel-demo",
                "100.0",
                svc_tags,
                "duration_p95",
                "",
            ]
            for m in range(5)
        ],
    )
    trace_cols = [
        "Timestamp",
        "TraceId",
        "SpanId",
        "ParentSpanId",
        "TraceState",
        "SpanName",
        "SpanKind",
        "ServiceName",
        "ResourceAttributes",
        "ScopeName",
        "ScopeVersion",
        "SpanAttributes",
        "Duration",
        "StatusCode",
        "StatusMessage",
    ]
    _tsv(
        sc / "otel_traces_raw.tsv",
        trace_cols,
        [
            [
                "2025-12-15 10:02:00.000000001",
                "t1",
                "s1",
                "",
                "",
                "GET /",
                "Server",
                "frontend",
                "{}",
                "",
                "",
                "{'http.route': '/'}",
                "2500000000",
                "Error",
                "upstream timed out\nwhile calling ad",
            ],
            [
                "2025-12-15 10:02:00.100000000",
                "t1",
                "s2",
                "s1",
                "",
                "oteldemo.AdService/GetAds",
                "Server",
                "ad",
                "{}",
                "",
                "",
                "{}",
                "2300000000",
                "Unset",
                "",
            ],
        ],
    )
    _tsv(
        sc / "otel_logs_raw.tsv",
        [
            "Timestamp",
            "TraceId",
            "SpanId",
            "SeverityText",
            "ServiceName",
            "Body",
            "ResourceAttributes",
            "LogAttributes",
        ],
        [
            [
                "2025-12-15 10:02:01.5",
                "t1",
                "s2",
                "WARN",
                "ad",
                "GC pause 900ms",
                "{'k8s.pod.name': 'ad-554b849958-fcl25'}",
                "{}",
            ],
            ["2025-12-15 10:02:02", "", "", "", "frontend", "", "{}", "{}"],
        ],
    )
    ev = [
        # the same event twice (two API versions), then deleted: kept once
        _event(
            "u1",
            "2025-12-15T10:00:30Z",
            "Applied",
            "Successfully apply chaos for ad",
            "JVMChaos",
            "demo-ad-jvm-chaos",
            "chaos-mesh",
        ),
        _event(
            "u1",
            "2025-12-15T10:00:30Z",
            "Applied",
            "Successfully apply chaos for ad",
            "JVMChaos",
            "demo-ad-jvm-chaos",
            "chaos-mesh",
        ),
        json.dumps(
            {
                "object": json.loads(
                    _event(
                        "u1",
                        "2025-12-15T10:00:30Z",
                        "Applied",
                        "x",
                        "JVMChaos",
                        "demo-ad-jvm-chaos",
                        "chaos-mesh",
                    )
                )["object"],
                "type": "DELETED",
            }
        ),
        _event(
            "u2",
            "2025-12-15T10:00:40Z",
            "ScalingReplicaSet",
            "Scaled up replica set recorder-8bfdd99cb from 0 to 1",
            "Deployment",
            "recorder",
            "tooling",
        ),
        _event(
            "u3",
            "2025-12-15T10:01:10Z",
            "ScalingReplicaSet",
            "Scaled up replica set cart-755465879b from 1 to 2",
            "Deployment",
            "cart",
            "otel-demo",
        ),
        _event(
            "u4",
            "2025-12-15T10:01:20Z",
            "Started",
            "Started container ad",
            "Pod",
            "ad-554b849958-fcl25",
            "otel-demo",
        ),
    ]
    k8s_cols = ["Timestamp", "TimestampTime", "TraceId", "SpanId", "Body", "EventName"]
    _tsv(
        sc / "k8s_events_raw.tsv",
        k8s_cols,
        [["2025-12-15 10:00:30.1", "2025-12-15 10:00:30", "", "", e, ""] for e in ev],
    )
    _tsv(
        sc / "k8s_objects_raw.tsv",
        k8s_cols,
        [[when, when[:19], "", "", body, name] for when, body, name in K8S_OBJECT_ROWS],
    )
    return sc


def _k8s(kind: str, name: str, uid: str, ns: str | None = "otel-demo", api: str = "v1", **rest):
    meta = {"name": name, "uid": uid, **rest.pop("meta", {})}
    if ns:
        meta["namespace"] = ns
    return {"apiVersion": api, "kind": kind, "metadata": meta, **rest}


def _watch(kind: str, obj: dict) -> str:
    return json.dumps({"type": kind, "object": obj})


_DEPLOY = _k8s(
    "Deployment",
    "ad",
    "dep-ad",
    api="apps/v1",
    meta={
        "managedFields": [{"manager": "helm"}],
        "annotations": {
            "kubectl.kubernetes.io/last-applied-configuration": "{...}",
            "deployment.kubernetes.io/revision": "1",
        },
    },
    spec={"replicas": 1},
)
_POD = _k8s("Pod", "ad-554b849958-fcl25", "pod-ad", status={"phase": "Running"})
_CHAOS = _k8s(
    "JVMChaos",
    "demo-ad-jvm-chaos",
    "chaos-1",
    ns="chaos-mesh",
    api="chaos-mesh.org/v1alpha1",
    spec={"action": "stress", "selector": {"labelSelectors": {"app": "ad"}}},
)
# (row Timestamp, Body, EventName). The pack window is 10:00:00 to 10:05:00.
K8S_OBJECT_ROWS = [
    # before the window: two versions; only the later one is the starting state
    ("2025-12-15 09:40:00", _watch("ADDED", {**_DEPLOY, "spec": {"replicas": 2}}), ""),
    ("2025-12-15 09:50:00", _watch("MODIFIED", _DEPLOY), ""),
    # the same uid under another API version: ignored
    ("2025-12-15 09:51:00", _watch("MODIFIED", {**_DEPLOY, "apiVersion": "extensions/v1"}), ""),
    # deleted before the window: not in the pack
    ("2025-12-15 09:55:00", _watch("DELETED", _k8s("Pod", "old-pod", "pod-old")), ""),
    ("2025-12-15 10:00:30", _watch("ADDED", _POD), ""),
    ("2025-12-15 10:01:00", _watch("MODIFIED", _POD), ""),  # identical: collapsed
    (
        "2025-12-15 10:02:30",
        _watch("MODIFIED", {**_POD, "status": {"phase": "Running", "restartCount": 3}}),
        "",
    ),
    # a periodic dump: a bare object, the type in EventName or nowhere
    (
        "2025-12-15 10:01:00",
        json.dumps(_k8s("ResourceQuota", "otel-demo-quota", "rq-1", spec={"hard": {"pods": "30"}})),
        "",
    ),
    ("2025-12-15 10:01:00", json.dumps(_k8s("Namespace", "otel-demo", "ns-1", ns=None)), "ADDED"),
    (
        "2025-12-15 10:01:00",
        _watch("ADDED", _k8s("Secret", "db", "sec-1", data={"pw": "aHVudGVy"})),
        "",
    ),
    ("2025-12-15 10:01:00", _watch("ADDED", _k8s("Event", "ad.1", "ev-1")), ""),
    ("2025-12-15 10:00:20", _watch("ADDED", _CHAOS), ""),
    (
        "2025-12-15 10:00:25",
        _watch(
            "ADDED",
            _k8s(
                "Pod", "chaos-daemon-x", "pod-cd", meta={"labels": {"chaos": "demo-ad-jvm-chaos"}}
            ),
        ),
        "",
    ),
    ("2025-12-15 10:03:00", _watch("DELETED", _POD), ""),
    ("2025-12-15 10:10:00", _watch("ADDED", _k8s("Pod", "late", "pod-late")), ""),  # after it
]


@pytest.fixture
def scenario(tmp_path: Path) -> Path:
    return make_scenario(tmp_path / "src")


def _import(scenario: Path, tmp_path: Path, name: str = "itbench-scenario-99", **kw):
    return itbench.import_scenario(scenario, tmp_path / name, canary_guid=GUID, **kw)


# ---------------------------------------------------------------- helpers


def test_parse_ts_reads_nanoseconds_as_utc():
    dt = itbench.parse_ts("2025-12-15 17:29:22.148794667")
    assert dt == datetime(2025, 12, 15, 17, 29, 22, 148794, tzinfo=timezone.utc)
    assert itbench.parse_zulu("2025-12-15T17:57:06.824140828Z").microsecond == 824140
    assert itbench.parse_ts("2025-12-15 10:00:30.1").microsecond == 100000  # any digit count


def test_literal_dict_never_evaluates_code():
    assert itbench.literal_dict("{'a': 1, 'b': None}") == {"a": "1", "b": ""}
    assert itbench.literal_dict("__import__('os').getcwd()") == {}
    assert itbench.literal_dict("[1, 2]") == {}
    assert itbench.literal_dict("") == {}


@pytest.mark.parametrize(
    "pod,svc",
    [
        ("ad-554b849958-fcl25", "ad"),
        ("fraud-detection-9fb7d885b-wbm7f", "fraud-detection"),
        ("kafka-0", "kafka"),
        ("standalone", "standalone"),
    ],
)
def test_service_of_pod(pod, svc):
    assert itbench.service_of_pod(pod) == svc


def test_firing_alerts_drop_always_on_and_pending(scenario):
    alerts = itbench.firing_alerts(scenario)
    names = [a["name"] for a in alerts]
    assert "Watchdog" not in names and "RequestErrorRate" not in names
    assert names == ["PrometheusDown", "RequestLatency"]
    latency = alerts[1]
    assert latency["timestamp"] == datetime(2025, 12, 15, 10, 2, tzinfo=timezone.utc)


def test_entry_alert_prefers_an_expected_symptom(scenario):
    alerts = itbench.firing_alerts(scenario)
    assert itbench.entry_alert(alerts, GROUND_TRUTH)["name"] == "RequestLatency"
    # without ground-truth alert ids: the first alert outside cluster housekeeping
    assert itbench.entry_alert(alerts, {})["name"] == "RequestLatency"


def test_truth_maps_a_chaos_object_to_the_service_it_hits():
    truth, notes = itbench.truth_from_ground_truth(GROUND_TRUTH, {"ad", "frontend"})
    (rc,) = truth["root_causes"]
    assert rc["component"] == "ad"
    assert rc["failure_mode"] == "jvm heap stress"
    assert rc["trigger"] == "JVMChaos demo-ad-jvm-chaos"
    assert "JVM stress injecting heap memory pressure on ad service" in rc["accepted_phrasings"]
    assert truth["expected_evidence"] == ["Ad pods run hot", "Ad responds slowly", "Pages slow"]
    assert notes and "attributed to service ad" in notes[0]


def test_truth_needs_a_root_cause_that_maps_to_a_service():
    gt = {**GROUND_TRUTH, "groups": [{**g, "root_cause": False} for g in GROUND_TRUTH["groups"]]}
    with pytest.raises(itbench.ImportError_, match="root_cause"):
        itbench.truth_from_ground_truth(gt, {"ad"})
    with pytest.raises(itbench.ImportError_, match="cannot map"):
        itbench.truth_from_ground_truth(GROUND_TRUTH, {"checkout"})


# ---------------------------------------------------------------- the pack


def test_import_writes_a_valid_pack(scenario, tmp_path):
    report = _import(scenario, tmp_path)
    pack = report.pack
    assert validate_pack(pack) == []
    manifest = yaml.safe_load((pack / "manifest.yaml").read_text())
    assert manifest["id"] == "itbench-scenario-99"
    assert manifest["t0"] == "2025-12-15T10:02:00Z"
    assert manifest["review"] == "pending"
    assert manifest["telemetry_provenance"] == "imported"
    assert manifest["source"].endswith(f"/snapshots/sre/{itbench.DEFAULT_SNAPSHOT}/Scenario-99")
    assert manifest["title"] == "ITBench SRE Scenario-99: RequestLatency on frontend"
    assert {"imported", "itbench", "resource"} <= set(manifest["tags"])
    assert GUID in manifest["canary"]
    assert manifest["telemetry_window_before_minutes"] == 2  # metrics from 10:00:15
    assert manifest["duration_minutes"] == 3  # until 10:04:36
    alert = json.loads((pack / "alert.json").read_text())
    assert alert["name"] == "RequestLatency" and alert["service"] == "frontend"
    truth = load_truth(pack)
    assert truth.root_causes[0].component == "ad"
    assert report.rows == {
        "metrics": 10,
        "logs": 1,
        "traces": 2,
        "events": 6,
        "changes": 1,
        "k8s_objects": 8,
    }


def test_review_notes_stay_out_of_agent_visible_files(scenario, tmp_path):
    pack = _import(scenario, tmp_path).pack
    truth_text = (pack / "truth.yaml").read_text()
    assert "# review: root cause demo-ad-jvm-chaos" in truth_text
    readme = (pack / "README.md").read_text()
    assert "Apache License" in readme
    for p in pack.rglob("*"):
        if p.is_file() and p.name != "truth.yaml" and p.suffix != ".parquet":
            assert "attributed to service" not in p.read_text(), p


def test_telemetry_is_converted(scenario, tmp_path):
    pack = _import(scenario, tmp_path).pack
    import pyarrow.parquet as pq

    metrics = pq.read_table(pack / "telemetry" / "metrics.parquet").to_pylist()
    mem = [m for m in metrics if m["metric"] == "container_memory_working_set_bytes"]
    assert {m["service"] for m in mem} == {"ad"}
    labels = dict(mem[0]["labels"])
    assert labels["service"] == "ad"
    assert labels["scrape_service"] == "prometheus-kube-prometheus-kubelet"
    assert mem[0]["type"] == "gauge"
    buckets = [m for m in metrics if m["metric"].endswith("_bucket")]
    assert buckets[0]["type"] == "counter" and dict(buckets[0]["labels"])["le"] == "100.0"
    assert all(m["value"] == m["value"] for m in metrics)  # NaN dropped

    spans = pq.read_table(pack / "telemetry" / "traces.parquet").to_pylist()
    root = next(s for s in spans if s["span_id"] == "s1")
    assert root["kind"] == "server" and root["status_code"] == "error"
    assert root["status_message"] == "upstream timed out\nwhile calling ad"
    assert root["duration_ms"] == 2500.0

    logs = pq.read_table(pack / "telemetry" / "logs.parquet").to_pylist()
    assert [(row["service"], row["body"]) for row in logs] == [("ad", "GC pause 900ms")]

    topology = json.loads((pack / "topology.json").read_text())
    deps = {s["name"]: s["depends_on"] for s in topology["services"]}
    assert deps["frontend"] == ["ad"]


def test_store_reads_the_imported_pack_through_the_clock(scenario, tmp_path):
    pack = load_pack_for_agent(_import(scenario, tmp_path).pack)
    store = TelemetryStore(pack, SimulatedClock.starting_at(pack.t0, 0))
    try:
        assert "container_memory_working_set_bytes" in store.metric_names()
        rows = store.metrics()
        assert rows and all(r["timestamp"] <= pack.t0 for r in rows)
        assert {e["timestamp"] <= "2025-12-15T10:02:00Z" for e in store.events()} == {True}
    finally:
        store.close()


def test_events_dedupe_and_changes_come_from_the_app_namespace(scenario, tmp_path):
    pack = _import(scenario, tmp_path).pack
    events = json.loads((pack / "telemetry" / "events.json").read_text())
    k8s = [e for e in events if e["source"] == "kubernetes"]
    applied = [e for e in k8s if e["message"].startswith("Applied")]
    assert len(applied) == 1 and applied[0]["object"] == "jvmchaos/demo-ad-jvm-chaos"
    started = next(e for e in k8s if e["message"].startswith("Started"))
    assert started["service"] == "ad"
    alarms = [e for e in events if e["source"] == "alarm"]
    assert [a["message"].split(" ")[0] for a in alarms] == ["PrometheusDown", "RequestLatency"]
    changes = json.loads((pack / "changes.json").read_text())
    assert [c["service"] for c in changes] == ["cart"]  # recorder tooling left out


def test_hide_fault_objects_drops_chaos_events(scenario, tmp_path):
    report = _import(scenario, tmp_path, hide_fault_objects=True)
    events = json.loads((report.pack / "telemetry" / "events.json").read_text())
    assert not any("chaos" in e["message"].lower() for e in events)
    assert report.hidden_events == 1
    manifest = yaml.safe_load((report.pack / "manifest.yaml").read_text())
    assert "fault-objects-hidden" in manifest["tags"]


def _objects(pack: Path) -> list[dict]:
    return [json.loads(line) for line in (pack / "k8s" / "objects.jsonl").read_text().splitlines()]


def test_k8s_objects_are_imported(scenario, tmp_path):
    report = _import(scenario, tmp_path)
    pack = report.pack
    lines = _objects(pack)
    got = [(o["observed_at"], o["kind"], o["name"], o["deleted"]) for o in lines]
    assert got == [
        ("2025-12-15T09:50:00Z", "Deployment", "ad", False),
        ("2025-12-15T10:00:20Z", "JVMChaos", "demo-ad-jvm-chaos", False),
        ("2025-12-15T10:00:25Z", "Pod", "chaos-daemon-x", False),
        ("2025-12-15T10:00:30Z", "Pod", "ad-554b849958-fcl25", False),
        ("2025-12-15T10:01:00Z", "Namespace", "otel-demo", False),
        ("2025-12-15T10:01:00Z", "ResourceQuota", "otel-demo-quota", False),
        ("2025-12-15T10:02:30Z", "Pod", "ad-554b849958-fcl25", False),
        ("2025-12-15T10:03:00Z", "Pod", "ad-554b849958-fcl25", True),
    ]
    deploy = lines[0]
    assert deploy["api_version"] == "apps/v1" and deploy["object"]["spec"] == {"replicas": 1}
    assert "managedFields" not in deploy["object"]["metadata"]
    assert deploy["object"]["metadata"]["annotations"] == {"deployment.kubernetes.io/revision": "1"}
    assert lines[4]["namespace"] is None
    text = (pack / "k8s" / "objects.jsonl").read_text()
    assert "Secret" not in text and "aHVudGVy" not in text and "last-applied" not in text
    assert report.withheld_objects == 1 and report.hidden_objects == 0
    assert validate_pack(pack) == []
    assert "k8s/objects.jsonl" in (pack / "README.md").read_text()


def test_fault_objects_are_flagged_or_hidden(scenario, tmp_path):
    from replay_bench.leaks import scan_pack

    shown = _import(scenario, tmp_path, "pack-shown").pack
    flagged = [w for w in scan_pack(shown).warnings if w.rule == "fault-object"]
    assert [w.location for w in flagged] == ["k8s/objects.jsonl:2", "k8s/objects.jsonl:3"]

    report = _import(scenario, tmp_path, "pack-hidden", hide_fault_objects=True)
    names = {o["name"] for o in _objects(report.pack)}
    assert names == {"ad", "ad-554b849958-fcl25", "otel-demo", "otel-demo-quota"}
    assert report.hidden_objects == 2
    assert not [w for w in scan_pack(report.pack).warnings if w.rule == "fault-object"]


def test_hide_fault_objects_hides_the_injectors_install(scenario, tmp_path):
    from replay_bench.leaks import scan_pack

    images = [
        {"names": ["ghcr.io/chaos-mesh/chaos-daemon:v2.8.0"]},
        {"names": ["ghcr.io/open-telemetry/demo:2.0.2-ad"]},
    ]
    extra = [
        _k8s(
            "CustomResourceDefinition",
            "podchaos.chaos-mesh.org",
            "crd-1",
            ns=None,
            api="apiextensions.k8s.io/v1",
            spec={"group": "chaos-mesh.org"},
        ),
        _k8s("Namespace", "chaos-mesh", "ns-cm", ns=None),
        _k8s(
            "ClusterRole",
            "chaos-mesh-manager",
            "cr-1",
            ns=None,
            api="rbac.authorization.k8s.io/v1",
            meta={"labels": {"app.kubernetes.io/part-of": "chaos-mesh"}},
        ),
        _k8s("Node", "node-1", "node-1", ns=None, status={"images": images}),
        _k8s(
            "ConfigMap",
            "monitor",
            "cm-1",
            data={"kinds": "- v1/Pod\n- chaos-mesh.org/v1alpha1/PodChaos"},
        ),
    ]
    path = scenario / "k8s_objects_raw.tsv"
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter="\t", lineterminator="\n")
        for obj in extra:
            w.writerow(
                ["2025-12-15 10:00:40", "2025-12-15 10:00:40", "", "", _watch("ADDED", obj), ""]
            )

    shown = _import(scenario, tmp_path, "pack-shown").pack
    flagged = {w.location for w in scan_pack(shown).warnings if w.rule == "fault-object"}
    assert len(flagged) == 7  # the two from before, plus the five above

    report = _import(scenario, tmp_path, "pack-hidden", hide_fault_objects=True)
    by_name = {o["name"]: o["object"] for o in _objects(report.pack)}
    assert {"podchaos.chaos-mesh.org", "chaos-mesh", "chaos-mesh-manager"}.isdisjoint(by_name)
    assert by_name["node-1"]["status"]["images"] == [images[1]]
    assert by_name["monitor"]["data"] == {"kinds": "- v1/Pod"}
    assert report.hidden_objects == 5
    assert not [w for w in scan_pack(report.pack).warnings if w.rule == "fault-object"]
    assert validate_pack(report.pack) == []


def _configmap(name, uid, data, ns="otel-demo", created="2025-12-01T00:00:00Z", **meta):
    return _k8s(
        "ConfigMap", name, uid, ns=ns, data=data, meta={"creationTimestamp": created, **meta}
    )


def test_configmap_data_changes_become_config_changes(scenario, tmp_path):
    flags = _configmap("flagd-config", "cm-f", {"flags.json": '{"pay": "off"}', "other": "x"})
    flipped = {**flags, "data": {"flags.json": '{"pay": "on"}', "other": "x"}}
    relabelled = {**flipped, "metadata": {**flipped["metadata"], "annotations": {"lease": "2"}}}
    rows = [
        ("2025-12-15 09:40:00", _watch("ADDED", flags)),  # starting state, before the window
        ("2025-12-15 10:00:50", _watch("MODIFIED", flipped)),
        ("2025-12-15 10:01:10", _watch("MODIFIED", relabelled)),  # annotations only
        # first seen inside the window but created long before: not a change
        ("2025-12-15 10:00:55", _watch("ADDED", _configmap("old", "cm-o", {"a": "1"}))),
        # created inside the window, then deleted
        (
            "2025-12-15 10:01:20",
            _watch("ADDED", _configmap("new", "cm-n", {"a": "1"}, created="2025-12-15T10:01:20Z")),
        ),
        (
            "2025-12-15 10:01:40",
            _watch(
                "DELETED", _configmap("new", "cm-n", {"a": "1"}, created="2025-12-15T10:01:20Z")
            ),
        ),
        # outside the application namespaces: tooling, not a change
        (
            "2025-12-15 10:00:51",
            _watch(
                "ADDED",
                _configmap("rec", "cm-r", {"a": "2"}, ns="tooling", created="2025-12-15T10:00:51Z"),
            ),
        ),
    ]
    path = scenario / "k8s_objects_raw.tsv"
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter="\t", lineterminator="\n")
        for when, body in rows:
            w.writerow([when, when, "", "", body, ""])

    report = _import(scenario, tmp_path)
    changes = json.loads((report.pack / "changes.json").read_text())
    config = [c for c in changes if c.get("type") == "config"]
    assert config == [
        {
            "timestamp": "2025-12-15T10:00:50Z",
            "type": "config",
            "description": "ConfigMap otel-demo/flagd-config updated: flags.json",
        },
        {
            "timestamp": "2025-12-15T10:01:20Z",
            "type": "config",
            "description": "ConfigMap otel-demo/new created",
        },
        {
            "timestamp": "2025-12-15T10:01:40Z",
            "type": "config",
            "description": "ConfigMap otel-demo/new deleted",
        },
    ]
    assert [c["timestamp"] for c in changes] == sorted(c["timestamp"] for c in changes)
    assert "pay" not in json.dumps(config)  # names keys, never values
    assert validate_pack(report.pack) == []


def test_agent_sees_imported_state_through_the_clock(scenario, tmp_path):
    pytest.importorskip("duckdb")
    from replay_bench.agent_tools import IncidentWorld
    from replay_bench.latency import LatencyModel

    pack = load_pack_for_agent(_import(scenario, tmp_path).pack)
    with IncidentWorld.open(pack, latency=LatencyModel.off()) as world:
        pods = world.get_k8s_state(kind="pods", name="ad-554b849958-fcl25")["objects"]
        assert [p["object"]["status"] for p in pods] == [{"phase": "Running"}]  # at t0 10:02
        world.clock.advance(30)
        pods = world.get_k8s_state(kind="pods", name="ad-554b849958-fcl25")["objects"]
        assert pods[0]["object"]["status"]["restartCount"] == 3
        world.clock.advance(30)
        assert world.get_k8s_state(kind="pods", name="ad-554b849958-fcl25")["objects"] == []


def test_a_scenario_without_k8s_objects_imports_without_k8s(scenario, tmp_path):
    (scenario / "k8s_objects_raw.tsv").unlink()
    report = _import(scenario, tmp_path)
    assert not (report.pack / "k8s").exists() and "k8s_objects" not in report.rows
    assert validate_pack(report.pack) == []


def test_import_is_deterministic(scenario, tmp_path):
    a = _import(scenario, tmp_path, "pack-a").pack
    b = _import(scenario, tmp_path, "pack-b").pack
    for p in sorted(a.rglob("*")):
        if p.is_file():
            other = b / p.relative_to(a)
            if p.name == "manifest.yaml":
                assert p.read_text().replace("pack-a", "pack-b") == other.read_text()
            else:
                assert p.read_bytes() == other.read_bytes(), p


def test_import_refuses_bad_targets(scenario, tmp_path):
    with pytest.raises(itbench.ImportError_, match="not an ITBench"):
        itbench.import_scenario(tmp_path, tmp_path / "x")
    with pytest.raises(itbench.ImportError_, match="kebab-case"):
        itbench.import_scenario(scenario, tmp_path / "Bad_Name")
    (tmp_path / "taken").mkdir()
    with pytest.raises(itbench.ImportError_, match="already exists"):
        itbench.import_scenario(scenario, tmp_path / "taken")


def test_cli_import(scenario, tmp_path, capsys):
    out = tmp_path / "itbench-cli"
    assert main(["pack", "import", "itbench", str(scenario), "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert "OK    t0 2025-12-15T10:02:00Z" in text
    assert "NOTE  root cause demo-ad-jvm-chaos" in text
    assert "valid; review: pending" in text
    assert main(["pack", "import", "itbench", str(scenario), "--out", str(out)]) == 1
    assert "already exists" in capsys.readouterr().out


# ---------------------------------------------------------------- format variants seen in the dataset


def _envelope_scenario(root: Path) -> Path:
    """Ground truth in a Kubernetes-style envelope; one alert-state file at the top level;
    a ConfigMap root cause named by ``name`` (no filter) whose fault is matched by name."""
    sc = make_scenario(root)
    for p in (sc / "alerts").iterdir():
        p.unlink()
    (sc / "alerts").rmdir()
    state = {
        "data": {
            "alerts": [
                _alert("RequestLatency", "checkout", "2025-12-15T10:01:00Z"),
                _alert("RequestLatency", "ad", "2025-12-15T10:01:40Z"),
            ]
        },
        "status": "success",
    }
    (sc / "alerts_in_alerting_state_2025-12-15T100300.123456Z.json").write_text(json.dumps(state))
    spec = {
        "fault": [
            {
                "entity": {"name": "flag-config", "kind": "ConfigMap"},
                "condition": "adHighCpu feature flag set",
                "fault_mechanism": "custom(flagd)",
            }
        ],
        "alerts": [{"id": "RequestLatency", "group_id": "ad-service-1"}],
        "groups": [
            {"id": "flag-config", "kind": "ConfigMap", "name": "flag-config", "root_cause": True},
            {"id": "ad-service-1", "kind": "Service", "filter": ["ad\\b"]},
        ],
        "propagations": [{"source": "flag-config", "target": "ad-service-1", "effect": "slow"}],
    }
    doc = {"apiVersion": "itbench.io/v1", "kind": "GroundTruth", "spec": spec}
    (sc / "ground_truth.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")
    return sc


def test_envelope_ground_truth_and_top_level_state_file(tmp_path):
    sc = _envelope_scenario(tmp_path / "src")
    report = _import(sc, tmp_path)
    assert validate_pack(report.pack) == []
    alert = json.loads((report.pack / "alert.json").read_text())
    # the expected alert on the service ground truth names, not the first with that name
    assert (alert["name"], alert["service"]) == ("RequestLatency", "ad")
    # state-file alerts are stamped when they became active, not when the file was written
    assert alert["timestamp"] == "2025-12-15T10:01:40Z"
    (rc,) = load_truth(report.pack).root_causes
    assert rc.component == "ad"
    assert rc.failure_mode == "adHighCpu feature flag set"  # custom(flagd) names the tool


def test_fault_on_an_alias_of_the_root_group():
    gt = {
        "fault": [{"entity": {"group_id": "ad-pod-1"}, "fault_mechanism": "command_injection"}],
        "groups": [
            {"id": "ad-deployment", "kind": "Deployment", "filter": ["ad-.*"], "root_cause": True},
            {"id": "ad-pod-1", "kind": "Pod", "filter": ["ad-.*"]},
            {"id": "ad-service-1", "kind": "Service", "filter": ["ad\\b"]},
        ],
    }
    truth, notes = itbench.truth_from_ground_truth(gt, {"ad"})
    assert truth["root_causes"][0]["failure_mode"] == "command injection"
    assert truth["root_causes"][0]["component"] == "ad"
    assert notes == []


def test_alert_files_prefer_per_minute_snapshots(scenario):
    files = itbench.alert_files(scenario)
    assert files and all(p.name.startswith("alerts_at_") for p in files)


# -- fault onset and the paging alert (IRB-515) ------------------------------------------


def _at(minute: int, second: int = 0) -> datetime:
    return datetime(2025, 12, 15, 10, minute, second, tzinfo=timezone.utc)


def _span(service: str, minute: int, status: str = "error") -> dict:
    return {"service": service, "status_code": status, "start_time": _at(minute)}


def _paging(name: str, service: str, minute: int) -> dict:
    return {
        "timestamp": _at(minute),
        "name": name,
        "service": service,
        "labels": {"namespace": "otel-demo"},
    }


def test_fault_onset_from_events_on_the_fault_objects():
    events = [
        {"timestamp": "2025-12-15T10:01:00Z", "object": "pod/frontend-6f7d9-abcde"},
        {"timestamp": "2025-12-15T10:07:00Z", "object": "jvmchaos/demo-ad-jvm-chaos"},
    ]
    assert itbench.fault_onset(GROUND_TRUTH, events, []) == _at(7)


def test_fault_onset_from_error_spans_at_or_one_hop_from_the_fault():
    spans = [
        _span("frontend", 2),  # two hops away: background noise as far as onset goes
        _span("ad", 4, status="ok"),
        _span("ad", 5),  # ad-pod-1 is one propagation hop from the chaos object
    ]
    assert itbench.fault_onset(GROUND_TRUTH, [], spans) == _at(5)


def test_fault_onset_is_the_earliest_sign_and_none_without_one():
    events = [{"timestamp": "2025-12-15T10:07:00Z", "object": "jvmchaos/demo-ad-jvm-chaos"}]
    assert itbench.fault_onset(GROUND_TRUTH, events, [_span("ad", 6)]) == _at(6)
    assert itbench.fault_onset(GROUND_TRUTH, [], [_span("frontend", 2)]) is None
    assert itbench.fault_onset({}, events, [_span("ad", 6)]) is None


def test_entry_alert_skips_noise_that_fired_before_the_fault():
    alerts = [
        _paging("RequestLatency", "frontend", 1),  # flapping before the fault
        _paging("RequestLatency", "frontend", 8),
        _paging("RequestLatency", "ad", 9),
    ]
    assert itbench.entry_alert(alerts, GROUND_TRUTH)["timestamp"] == _at(1)
    assert itbench.entry_alert(alerts, GROUND_TRUTH, onset=_at(7))["timestamp"] == _at(8)
    # nothing fires after the onset: keep the old choice rather than fail the import
    assert itbench.entry_alert(alerts, GROUND_TRUTH, onset=_at(30))["timestamp"] == _at(1)


def test_fault_onset_from_a_rollout_of_a_fault_entity():
    """A flag change (ConfigMap) shows as the affected service rolling out."""
    gt = {
        "fault": [
            {"entity": {"name": "payment", "kind": "Service"}},
            {"entity": {"name": "flagd-config", "kind": "ConfigMap"}},
        ],
        "groups": [{"id": "flagd-config", "kind": "ConfigMap", "root_cause": True}],
    }
    events = [
        {
            "timestamp": "2025-12-15T10:01:00Z",
            "object": "pod/payment-55766-abcde",
            "message": "Unhealthy: Readiness probe failed",
        },
        {
            "timestamp": "2025-12-15T10:06:00Z",
            "object": "deployment/payment",
            "message": "ScalingReplicaSet: Scaled up replica set payment-7b6bf from 0 to 1",
        },
        {
            "timestamp": "2025-12-15T10:02:00Z",
            "object": "deployment/payments-legacy",
            "message": "ScalingReplicaSet: Scaled up replica set payments-legacy-1 from 0 to 1",
        },
    ]
    assert itbench.fault_onset(gt, events, []) == _at(6)


def test_fault_onset_ignores_signs_before_recording_starts():
    """The lab deploys every workload before telemetry starts; those events are setup."""
    events = [
        {"timestamp": "2025-12-15T10:00:00Z", "object": "jvmchaos/demo-ad-jvm-chaos"},
        {"timestamp": "2025-12-15T10:07:00Z", "object": "jvmchaos/demo-ad-jvm-chaos"},
    ]
    assert itbench.fault_onset(GROUND_TRUTH, events, []) == _at(0)
    assert itbench.fault_onset(GROUND_TRUTH, events, [], since=_at(3)) == _at(7)
    assert itbench.fault_onset(GROUND_TRUTH, events[:1], [], since=_at(3)) is None


# -- repeated metric samples (IRB-513) ---------------------------------------------------


def test_drop_repeated_samples_keeps_the_first_of_each_series_and_time():
    row = {"metric": "m", "service": "ad", "labels": {"pod": "ad-1"}, "timestamp": _at(1)}
    rows = [
        {**row, "value": 1.0},
        {**row, "value": 1.0},  # an exact repeat
        {**row, "value": 9.0},  # same series and time, different value: the first wins
        {**row, "labels": {"pod": "ad-2"}, "value": 2.0},  # another series
        {**row, "timestamp": _at(2), "value": 3.0},  # another time
    ]
    kept, dropped = itbench.drop_repeated_samples(rows)
    assert dropped == 2
    assert [r["value"] for r in kept] == [1.0, 2.0, 3.0]


def test_import_drops_repeated_metric_rows(scenario, tmp_path):
    raw = scenario / "metrics" / "service_frontend_raw.tsv"
    lines = raw.read_text().splitlines()
    raw.write_text("\n".join(lines + lines[1:]) + "\n")  # every row twice
    report = _import(scenario, tmp_path)
    assert report.repeated_samples == len(lines) - 1
    from replay_bench.telemetry_layout import repeated_metric_samples

    assert repeated_metric_samples(report.pack) == 0

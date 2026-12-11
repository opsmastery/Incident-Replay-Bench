"""IRB-310b: the K8sGPT adapter and its read-only fake Kubernetes API."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import stat
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from replay_bench import k8s
from replay_bench.adapters.k8s_api import FakeApiServer, Snapshot, route
from replay_bench.adapters.k8sgpt import K8sGptAdapter, K8sGptConfig, build_diagnosis

ROOT = Path(__file__).parent.parent
EXAMPLE = ROOT / "packs" / "example-checkout-latency"


def _o(kind, name, ns="shop", api="v1", labels=None, **extra):
    meta = {"name": name, "uid": f"{kind}-{name}"}
    if ns:
        meta["namespace"] = ns
    if labels:
        meta["labels"] = labels
    return {"apiVersion": api, "kind": kind, "metadata": meta, **extra}


OBJECTS = [
    _o("Namespace", "shop", ns=None),
    _o("Deployment", "checkout-api", api="apps/v1", spec={"replicas": 2}),
    _o("Pod", "checkout-api-7d9f-a", labels={"app": "checkout-api"}, spec={"nodeName": "n1"}),
    _o("Pod", "checkout-api-7d9f-b", labels={"app": "checkout-api", "tier": "web"}),
    _o("Pod", "worker-1", ns="jobs", labels={"app": "worker"}),
    _o("ResourceQuota", "quota"),  # not served: no such resource in the fake API
]


# ---------------------------------------------------------------- the fake API


def test_discovery_lists_core_and_group_resources():
    snap = Snapshot(OBJECTS)
    assert route(snap, "/version", {})[1]["gitVersion"].startswith("v1.")
    assert route(snap, "/api", {})[1]["versions"] == ["v1"]
    groups = {g["name"] for g in route(snap, "/apis", {})[1]["groups"]}
    assert {"apps", "batch", "networking.k8s.io", "admissionregistration.k8s.io"} <= groups
    core = route(snap, "/api/v1", {})[1]
    pods = next(r for r in core["resources"] if r["name"] == "pods")
    assert pods["namespaced"] and pods["kind"] == "Pod" and pods["verbs"] == ["get", "list"]
    assert route(snap, "/apis/nope/v1", {})[0] == 404


def test_list_get_and_selectors():
    snap = Snapshot(OBJECTS)
    code, body = route(snap, "/api/v1/pods", {})
    assert code == 200 and body["kind"] == "PodList"
    assert [i["metadata"]["name"] for i in body["items"]] == [
        "worker-1",
        "checkout-api-7d9f-a",
        "checkout-api-7d9f-b",
    ]  # sorted by namespace, then name
    names = lambda q: [i["metadata"]["name"] for i in route(snap, *q)[1]["items"]]
    assert names(("/api/v1/namespaces/jobs/pods", {})) == ["worker-1"]
    assert names(("/api/v1/pods", {"labelSelector": ["tier=web"]})) == ["checkout-api-7d9f-b"]
    assert names(("/api/v1/namespaces/shop/pods", {"labelSelector": ["app,tier!=web"]})) == [
        "checkout-api-7d9f-a"
    ]
    assert names(("/api/v1/pods", {"fieldSelector": ["spec.nodeName=n1"]})) == [
        "checkout-api-7d9f-a"
    ]
    assert names(("/api/v1/events", {})) == []  # no objects of a kind: an empty list
    code, dep = route(snap, "/apis/apps/v1/namespaces/shop/deployments/checkout-api", {})
    assert code == 200 and dep["spec"]["replicas"] == 2 and dep["apiVersion"] == "apps/v1"
    assert route(snap, "/api/v1/namespaces/shop/pods/missing", {})[0] == 404
    assert route(snap, "/api/v1/resourcequotas", {})[0] == 404


def test_server_is_local_and_read_only():
    server = FakeApiServer(Snapshot(OBJECTS)).start()
    try:
        assert server.url.startswith("http://127.0.0.1:")
        with urllib.request.urlopen(server.url + "/api/v1/pods") as r:
            assert len(json.load(r)["items"]) == 3
        req = urllib.request.Request(server.url + "/api/v1/namespaces/shop/pods", method="POST")
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req)
        assert e.value.code == 405
        config = json.loads(server.kubeconfig())
        assert config["clusters"][0]["cluster"]["server"] == server.url
        assert server.requests == ["/api/v1/pods"]  # the refused write is not a read
    finally:
        server.stop()


# ---------------------------------------------------------------- mapping


def _finding(kind, name, text, parent=""):
    return {"kind": kind, "name": name, "parentObject": parent, "error": [{"Text": text}]}


def test_diagnosis_ranks_topology_components_first_with_equal_confidence():
    results = [
        _finding("ConfigMap", "kube-system/extra", "ConfigMap extra is not used"),
        _finding(
            "Pod", "shop/checkout-api-7d9f-a", "Back-off restarting", "Deployment/checkout-api"
        ),
        _finding(
            "Pod", "shop/checkout-api-7d9f-b", "Back-off restarting", "Deployment/checkout-api"
        ),
        _finding("Service", "shop/payments", "Service has no endpoints"),
        {"kind": "Pod", "name": "shop/quiet", "error": []},  # no error text: not a cause
    ]
    cited = {
        "shop/checkout-api-7d9f-a": ["call-0003"],
        "Pod/shop/checkout-api-7d9f-b": ["call-0004"],
    }
    d = build_diagnosis(results, ["checkout-api", "payments"], cited)
    assert [c["component"] for c in d["root_causes"]] == ["checkout-api", "payments", "extra"]
    assert {c["confidence"] for c in d["root_causes"]} == {round(1 / 3, 4)}
    assert d["root_causes"][0]["failure_mode"] == "Back-off restarting"
    assert d["evidence"][0]["tool_call_ids"] == ["call-0003", "call-0004"]
    assert "checkout-api-7d9f-b" in d["evidence"][0]["claim"]
    assert d["evidence"][2]["tool_call_ids"] == []  # never fetched: uncited, not invented


def test_pod_names_map_to_their_component_and_no_findings_is_an_empty_answer():
    d = build_diagnosis(
        [_finding("Pod", "shop/payments-5d8f9c7b6d-x2k4q", "Pending")], ["payments"], {}
    )
    assert d["root_causes"][0]["component"] == "payments"
    empty = build_diagnosis([], ["payments"], {})
    assert empty["root_causes"] == [] and "no problems" in empty["summary"]


def test_config_is_key_free():
    assert K8sGptConfig.from_config({"k8sgpt": "/opt/k8sgpt"}).k8sgpt == "/opt/k8sgpt"
    for bad in ({"backend": "openai"}, {"explain": True}, {"timeout_seconds": 0}):
        with pytest.raises(ValueError):
            K8sGptConfig.from_config(bad)
    card = K8sGptAdapter().describe()
    assert card["explain"] is False and card["model"] is None and card["agent_version"] == "0.4.41"


def test_shipped_registry_lists_k8sgpt_for_kubernetes_packs_only():
    from replay_bench.registry import load_registry
    from replay_bench.runs import resolve_agent

    entry = load_registry().get("k8sgpt")
    assert entry.version == "0.4.41" and tuple(entry.pack_tags) == ("kubernetes",)
    assert entry.applies_to(["kubernetes"])[0] and not entry.applies_to(["synthetic"])[0]
    assert isinstance(resolve_agent("k8sgpt")({}), K8sGptAdapter)


# ---------------------------------------------------------------- a full run

# Stands in for `k8sgpt analyze`: checks its flags and environment, reads pods through the
# kubeconfig's server and reports every pod whose status has a reason.
FAKE_K8SGPT = """
import json, os, sys, urllib.request
args = sys.argv[1:]
assert args[:4] == ["analyze", "--output", "json", "--no-cache"], args
assert "--explain" not in args and "-e" not in args
kubeconfig = json.load(open(args[args.index("--kubeconfig") + 1]))
server = kubeconfig["clusters"][0]["cluster"]["server"]
version = json.load(urllib.request.urlopen(server + "/version"))
pods = json.load(urllib.request.urlopen(server + "/api/v1/pods"))["items"]
json.dump({"env": dict(os.environ), "server": server, "pods": [p["metadata"]["name"] for p in pods]},
          open(REPORT, "w"))
results = [
    {"kind": "Pod", "name": p["metadata"]["namespace"] + "/" + p["metadata"]["name"],
     "parentObject": "Deployment/checkout-api",
     "error": [{"Text": "the last termination reason is " + p["status"]["reason"]}]}
    for p in pods if p.get("status", {}).get("reason")
]
print(json.dumps({"provider": "", "errors": None, "status": "ProblemDetected" if results else "OK",
                  "problems": len(results), "results": results}))
"""


def _exe(tmp_path: Path, body: str) -> tuple[Path, Path]:
    report = tmp_path / "k8sgpt-report.json"
    python = tmp_path / "python"  # the shebang can't hold the spaces a venv path may have
    python.symlink_to(sys.executable)
    exe = tmp_path / "k8sgpt"
    exe.write_text(f"#!{python}\nREPORT = {str(report)!r}\n{body}")
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    return exe, report


def _pack(tmp_path: Path, pod_status: dict) -> Path:
    dst = tmp_path / EXAMPLE.name
    shutil.copytree(EXAMPLE, dst)
    early = "2025-07-14T10:00:00Z"
    lines = [
        {
            "observed_at": early,
            "kind": o["kind"],
            "api_version": o["apiVersion"],
            "namespace": o["metadata"].get("namespace"),
            "name": o["metadata"]["name"],
            "uid": o["metadata"]["uid"],
            "deleted": False,
            "object": o,
        }
        for o in OBJECTS[:4]
    ]
    late = json.loads(json.dumps(lines[2]))  # after t0: must stay hidden from the run
    late["observed_at"] = "2025-07-14T15:59:00Z"
    late["object"]["status"] = {"reason": "OOMKilled"}
    lines[2]["object"]["status"] = pod_status
    lines.append(late)
    lines.sort(key=lambda d: k8s.from_line(d).sort_key())
    path = dst / k8s.OBJECTS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(x) + "\n" for x in lines))
    return dst


def _run(pack: Path, exe: Path):
    from replay_bench.adapters import Limits, McpEndpoint, run_adapter
    from replay_bench.adapters.runner import make_task
    from replay_bench.agent_tools import IncidentWorld
    from replay_bench.latency import LatencyModel
    from replay_bench.mcp_server import build_server
    from replay_bench.pack import load_pack_for_agent
    from replay_bench.transcript import TranscriptRecorder

    async def go():
        with IncidentWorld.open(load_pack_for_agent(pack), latency=LatencyModel.off()) as w:
            rec = TranscriptRecorder().attach(w)
            task = make_task(w, "run-1", Limits(wall_seconds=60))
            endpoint = McpEndpoint(server=build_server(w))
            adapter = K8sGptAdapter(K8sGptConfig(k8sgpt=str(exe)))
            return await run_adapter(adapter, w, endpoint, task, rec, None), rec

    return asyncio.run(go())


def test_fake_k8sgpt_reads_the_snapshot_at_the_clock_and_submits(tmp_path, monkeypatch):
    pytest.importorskip("mcp")
    monkeypatch.setenv("IRB_TEST_SECRET", "do-not-leak")
    exe, report = _exe(tmp_path, FAKE_K8SGPT)
    out, rec = _run(_pack(tmp_path, {"reason": "CrashLoopBackOff"}), exe)
    seen = json.loads(report.read_text())
    assert seen["server"].startswith("http://127.0.0.1:")
    assert set(seen["env"]) <= {
        "HOME",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "PATH",
        "__CF_USER_TEXT_ENCODING",
        "LC_CTYPE",
    }
    assert "do-not-leak" not in json.dumps(seen)
    assert seen["env"]["HOME"] != os.environ["HOME"]
    tools = [e["tool"] for e in rec.entries if e.get("tool")]
    assert tools[:2] == ["get_topology", "get_k8s_state"] and tools[-1] == "submit_diagnosis"
    assert out.reason == "diagnosis_submitted" and out.adapter_error is None, out.detail
    d = [e for e in rec.entries if e.get("tool") == "submit_diagnosis"][-1]["arguments"]
    [cause] = d["root_causes"]
    assert cause["component"] == "checkout-api" and cause["confidence"] == 1.0
    assert "CrashLoopBackOff" in cause["failure_mode"]  # OOMKilled is after the clock
    pods_call = next(
        e["call_id"]
        for e in rec.entries
        if e.get("tool") == "get_k8s_state" and (e.get("arguments") or {}).get("kind") == "Pod"
    )
    assert d["evidence"][0]["tool_call_ids"] == [pods_call]
    assert out.cost_usd == 0.0


def test_a_failing_k8sgpt_is_an_agent_error(tmp_path):
    pytest.importorskip("mcp")
    exe, _ = _exe(tmp_path, "import sys\nsys.stderr.write('boom')\nsys.exit(3)\n")
    out, _ = _run(_pack(tmp_path, {}), exe)
    assert out.reason != "diagnosis_submitted" and "boom" in (out.adapter_error or out.detail)


@pytest.mark.skipif(not os.environ.get("IRB_K8SGPT"), reason="set IRB_K8SGPT to a k8sgpt binary")
def test_real_k8sgpt_accepts_the_fake_api(tmp_path):
    """Opt-in: the pinned k8sgpt binary (client-go discovery, typed lists) against the fake
    API. Not in CI: it needs the binary. Checked with v0.4.41 on 2026-12-11."""
    import subprocess

    objects = OBJECTS + [
        _o("Service", "payments", spec={"selector": {"app": "payments"}}),
        _o("Endpoints", "payments"),  # no subsets: nothing behind the service
    ]
    server = FakeApiServer(Snapshot(objects)).start()
    try:
        (tmp_path / "kubeconfig").write_text(server.kubeconfig())
        p = subprocess.run(
            [os.environ["IRB_K8SGPT"], "analyze", "--output", "json", "--no-cache"]
            + ["--kubeconfig", str(tmp_path / "kubeconfig"), "--config", str(tmp_path / "c.yaml")],
            check=False,
            env={"HOME": str(tmp_path), "PATH": os.defpath},
            capture_output=True,
            text=True,
            timeout=120,
        )
    finally:
        server.stop()
    assert p.returncode == 0, p.stderr
    report = json.loads(p.stdout)
    assert report["errors"] in (None, [])
    assert any(r["name"] == "shop/payments" for r in report["results"])  # no endpoints

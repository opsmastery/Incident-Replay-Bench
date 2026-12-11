"""IRB-310a: the optional k8s/ snapshot and the get_k8s_state tool."""

from __future__ import annotations

import asyncio
import json
import shutil
from datetime import timedelta
from pathlib import Path

import pytest

from replay_bench import k8s
from replay_bench.cli import main
from replay_bench.pack import load_pack, load_pack_for_agent, load_truth, validate_pack

ROOT = Path(__file__).parent.parent
EXAMPLE = ROOT / "packs" / "example-checkout-latency"
T0 = "2025-07-14T15:42:00Z"


def _obj(observed_at, kind, name, uid, namespace="shop", deleted=False, api="v1", **extra):
    meta = {"name": name, "uid": uid, "creationTimestamp": "2025-07-14T09:00:00Z"}
    if namespace:
        meta["namespace"] = namespace
    meta |= extra.pop("meta", {})
    return {
        "observed_at": observed_at,
        "kind": kind,
        "api_version": api,
        "namespace": namespace,
        "name": name,
        "uid": uid,
        "deleted": deleted,
        "object": {"apiVersion": api, "kind": kind, "metadata": meta, **extra},
    }


OBJECTS = [
    _obj("2025-07-14T10:00:00Z", "Namespace", "shop", "ns-1", namespace=None),
    _obj(
        "2025-07-14T10:00:00Z",
        "Deployment",
        "checkout-api",
        "dep-1",
        api="apps/v1",
        spec={"replicas": 3},
        status={"readyReplicas": 3},
    ),
    _obj(
        "2025-07-14T10:00:00Z", "Pod", "checkout-api-7d9f-a", "pod-a", status={"phase": "Running"}
    ),
    _obj(
        "2025-07-14T10:00:00Z", "Pod", "checkout-api-7d9f-b", "pod-b", status={"phase": "Running"}
    ),
    _obj(
        "2025-07-14T10:00:00Z",
        "ResourceQuota",
        "shop-quota",
        "rq-1",
        spec={"hard": {"pods": "10"}},
    ),
    # after t0: pod-a goes to CrashLoopBackOff, pod-b is deleted, a new pod appears
    _obj(
        "2025-07-14T15:50:00Z",
        "Pod",
        "checkout-api-7d9f-a",
        "pod-a",
        status={"phase": "Running", "reason": "CrashLoopBackOff"},
    ),
    _obj("2025-07-14T15:55:00Z", "Pod", "checkout-api-7d9f-b", "pod-b", deleted=True),
    _obj(
        "2025-07-14T15:56:00Z", "Pod", "checkout-api-7d9f-c", "pod-c", status={"phase": "Pending"}
    ),
]

OBJECTS.sort(key=lambda o: k8s.from_line(o).sort_key())  # the order the file must have


def _write(path: Path, lines: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")


@pytest.fixture
def pack(tmp_path: Path) -> Path:
    dst = tmp_path / EXAMPLE.name
    shutil.copytree(EXAMPLE, dst)
    _write(dst / k8s.OBJECTS_FILE, OBJECTS)
    return dst


# ---------------------------------------------------------------- validation


def test_example_packs_have_no_k8s_and_stay_valid():
    for p in sorted((ROOT / "packs").glob("example-*")):
        assert not (p / "k8s").exists(), p
        assert k8s.k8s_problems(p) == []


def test_a_pack_with_k8s_is_valid(pack):
    assert validate_pack(pack) == []
    assert validate_pack(pack, include_truth=False) == []


@pytest.mark.parametrize(
    "change,expected",
    [
        (lambda o: o.pop("uid"), "k8s/objects.jsonl:2: missing field 'uid'"),
        (
            lambda o: o.update(observed_at="2025-07-14T10:00:00"),
            "k8s/objects.jsonl:2: observed_at must be ISO 8601 with a timezone",
        ),
        (
            lambda o: o.update(observed_at="yesterday"),
            "k8s/objects.jsonl:2: observed_at must be ISO 8601 with a timezone",
        ),
        (lambda o: o.update(extra=1), "k8s/objects.jsonl:2: Additional properties"),
        (
            lambda o: o.update(observed_at="2025-07-14T18:00:00Z"),
            "k8s/objects.jsonl:2: observed_at falls after the telemetry window",
        ),
        (
            lambda o: o.update(observed_at="2025-07-14T08:00:00Z"),
            "k8s/objects.jsonl:2: metadata.creationTimestamp is after observed_at",
        ),
    ],
)
def test_bad_lines_give_located_problems(pack, change, expected):
    lines = [dict(o) for o in OBJECTS[:2]]
    change(lines[1])
    _write(pack / k8s.OBJECTS_FILE, lines)
    problems = validate_pack(pack)
    assert any(p.startswith(expected) for p in problems), problems


def test_not_json_unsorted_duplicate_and_secret_data(pack):
    path = pack / k8s.OBJECTS_FILE
    path.write_text("{not json\n", encoding="utf-8")
    assert validate_pack(pack) == [
        "k8s/objects.jsonl:1: not valid JSON (Expecting property name enclosed in double quotes)"
    ]
    _write(path, [OBJECTS[5], OBJECTS[0]])
    assert "must be sorted" in validate_pack(pack)[0]
    _write(path, [OBJECTS[2], OBJECTS[2]])
    assert "two versions of uid pod-a" in validate_pack(pack)[0]
    secret = _obj("2025-07-14T10:00:00Z", "Secret", "db", "s-1", data={"password": "aHVudGVy"})
    _write(path, [secret])
    assert "Secret data must never be in a pack" in validate_pack(pack)[0]


def test_blank_lines_are_ignored_and_problems_are_capped(pack):
    path = pack / k8s.OBJECTS_FILE
    path.write_text(json.dumps(OBJECTS[0]) + "\n\n", encoding="utf-8")
    assert validate_pack(pack) == []
    path.write_text("x\n" * 50, encoding="utf-8")
    problems = k8s.k8s_problems(pack)
    assert len(problems) == k8s.MAX_PROBLEMS + 1 and "stopped after" in problems[-1]


# ---------------------------------------------------------------- helpers


def test_sanitize_drops_secrets_and_strips_noise():
    assert k8s.sanitize({"kind": "Secret", "data": {"k": "v"}}) is None
    raw = {
        "kind": "Deployment",
        "metadata": {
            "name": "ad",
            "managedFields": [{"manager": "kubectl"}],
            "annotations": {k8s.LAST_APPLIED: "{...}"},
        },
        "spec": {"replicas": 1},
    }
    clean = k8s.sanitize(raw)
    assert clean == {"kind": "Deployment", "metadata": {"name": "ad"}, "spec": {"replicas": 1}}
    assert "managedFields" in raw["metadata"]  # the input is not changed


@pytest.mark.parametrize(
    "text,kind",
    [
        ("pods", "Pod"),
        ("Pod", "Pod"),
        ("po", "Pod"),
        ("DEPLOYMENTS", "Deployment"),
        ("resourcequotas", "ResourceQuota"),
        ("quota", "ResourceQuota"),
        ("networkpolicies", "NetworkPolicy"),
        ("ingresses", "Ingress"),
        ("nodes", None),
        ("", None),
    ],
)
def test_resolve_kind(text, kind):
    kinds = ["Pod", "Deployment", "ResourceQuota", "NetworkPolicy", "Ingress"]
    assert k8s.resolve_kind(text, kinds) == kind


def test_fault_objects():
    chaos = k8s.from_line(
        _obj(
            "2025-07-14T10:00:00Z",
            "PodChaos",
            "kill-ad",
            "c-1",
            namespace="otel-demo",
            api="chaos-mesh.org/v1alpha1",
        )
    )
    assert k8s.is_fault_object(chaos)
    names = k8s.fault_names([chaos])
    assert names == {"kill-ad"}
    marked = k8s.from_line(
        _obj(
            "2025-07-14T10:00:00Z",
            "Pod",
            "ad-1",
            "p-1",
            meta={"annotations": {"experiment": "kill-ad"}},
        )
    )
    assert not k8s.is_fault_object(marked) and k8s.is_fault_object(marked, names)
    plain = k8s.from_line(OBJECTS[2])
    assert not k8s.is_fault_object(plain, names)


def test_the_injectors_install_is_a_fault_object():
    crd = _obj(
        "2025-07-14T10:00:00Z",
        "CustomResourceDefinition",
        "podchaos.chaos-mesh.org",
        "crd-1",
        namespace=None,
        api="apiextensions.k8s.io/v1",
        spec={"group": "chaos-mesh.org"},
    )
    ns = _obj("2025-07-14T10:00:00Z", "Namespace", "chaos-mesh", "ns-2", namespace=None)
    role = _obj(
        "2025-07-14T10:00:00Z",
        "ClusterRole",
        "chaos-mesh-chaos-controller-manager-cluster-level",
        "cr-1",
        namespace=None,
        api="rbac.authorization.k8s.io/v1",
        meta={"labels": {"app.kubernetes.io/part-of": "chaos-mesh"}},
    )
    other_crd = _obj(
        "2025-07-14T10:00:00Z",
        "CustomResourceDefinition",
        "servicemonitors.monitoring.coreos.com",
        "crd-2",
        namespace=None,
        api="apiextensions.k8s.io/v1",
        spec={"group": "monitoring.coreos.com"},
    )
    for line in (crd, ns, role):
        assert k8s.is_fault_object(k8s.from_line(line)), line["name"]
    assert not k8s.is_fault_object(k8s.from_line(other_crd))
    assert not k8s.is_fault_object(k8s.from_line(OBJECTS[0]))  # Namespace "shop"


def test_scrub_fault_traces():
    node = {
        "kind": "Node",
        "status": {
            "images": [
                {"names": ["ghcr.io/chaos-mesh/chaos-daemon:v2.8.0"], "sizeBytes": 1},
                {"names": ["ghcr.io/open-telemetry/demo:2.0.2-ad"], "sizeBytes": 2},
            ]
        },
    }
    clean = k8s.scrub_fault_traces(node)
    assert clean["status"]["images"] == [node["status"]["images"][1]]
    assert len(node["status"]["images"]) == 2  # the input is not changed
    cm = {
        "kind": "ConfigMap",
        "data": {"config.yaml": "kinds:\n  - v1/Pod\n  - chaos-mesh.org/v1alpha1/PodChaos\n"},
    }
    assert k8s.scrub_fault_traces(cm)["data"] == {"config.yaml": "kinds:\n  - v1/Pod\n"}
    assert k8s.has_fault_traces(node) and k8s.has_fault_traces(cm)
    plain = OBJECTS[1]["object"]
    assert k8s.scrub_fault_traces(plain) is plain and not k8s.has_fault_traces(plain)


# ---------------------------------------------------------------- the state, gated by the clock


def test_state_at_a_time():
    state = k8s.K8sState([k8s.from_line(o) for o in OBJECTS])
    t0 = k8s.from_line({**OBJECTS[0], "observed_at": T0}).observed_at
    names = [o.name for o in state.at(t0) if o.kind == "Pod"]
    assert names == ["checkout-api-7d9f-a", "checkout-api-7d9f-b"]
    later = [o.name for o in state.at(t0 + timedelta(minutes=20)) if o.kind == "Pod"]
    assert later == ["checkout-api-7d9f-a", "checkout-api-7d9f-c"]
    before_anything = state.at(t0 - timedelta(hours=8))
    assert before_anything == []


def test_query_shapes():
    state = k8s.K8sState([k8s.from_line(o) for o in OBJECTS])
    now = k8s.from_line({**OBJECTS[0], "observed_at": T0}).observed_at
    summary = state.query(now)
    assert summary["total"] == 5
    assert {"kind": "Pod", "namespace": "shop", "count": 2} in summary["summary"]
    assert {"kind": "Namespace", "namespace": None, "count": 1} in summary["summary"]
    pods = state.query(now, kind="pods", limit=1)
    assert pods["count"] == 1 and pods["total"] == 2 and pods["truncated"] is True
    assert "narrow" in pods["hint"]
    one = state.query(now, name="shop-quota")
    assert [o["kind"] for o in one["objects"]] == ["ResourceQuota"]
    assert one["objects"][0]["observed_at"] == "2025-07-14T10:00:00Z"
    none = state.query(now, kind="nodes")
    assert none["count"] == 0 and "Pod" in none["kinds_present"]
    assert state.query(now, kind="pods", namespace="other")["count"] == 0
    with pytest.raises(ValueError, match="limit"):
        state.query(now, kind="pods", limit=0)
    empty = k8s.K8sState([]).query(now)
    assert empty["available"] is False and "no Kubernetes" in empty["message"]


def test_unknown_kind_lists_only_kinds_that_exist_by_now():
    late = _obj("2025-07-14T16:00:00Z", "PodChaos", "x", "c-9", api="chaos-mesh.org/v1alpha1")
    state = k8s.K8sState([k8s.from_line(o) for o in [*OBJECTS, late]])
    now = k8s.from_line({**OBJECTS[0], "observed_at": T0}).observed_at
    assert "PodChaos" not in state.query(now, kind="nodes")["kinds_present"]


def test_write_objects_sorts(tmp_path):
    shuffled = [k8s.from_line(o) for o in reversed(OBJECTS)]
    path = tmp_path / "k8s" / "objects.jsonl"
    assert k8s.write_objects(path, shuffled) == len(OBJECTS)
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    keys = [k8s.from_line(line).sort_key() for line in lines]
    assert keys == sorted(keys)


# ---------------------------------------------------------------- the agent tool


def _open(pack_dir: Path, latency=None):
    """An IncidentWorld over ``pack_dir`` (needs the telemetry extra)."""
    pytest.importorskip("duckdb")
    pytest.importorskip("pyarrow")
    from replay_bench.agent_tools import IncidentWorld
    from replay_bench.latency import LatencyModel

    load = load_pack_for_agent if pack_dir != EXAMPLE else load_pack
    return IncidentWorld.open(load(pack_dir), latency=latency or LatencyModel.off())


@pytest.fixture
def world(pack):
    with _open(pack) as w:
        yield w


def _pods(result: dict) -> dict[str, dict]:
    return {o["name"]: o["object"] for o in result["objects"]}


def test_tool_is_gated_by_the_clock(world):
    pods = _pods(world.get_k8s_state(kind="pods"))
    assert set(pods) == {"checkout-api-7d9f-a", "checkout-api-7d9f-b"}  # delete is later
    assert "reason" not in pods["checkout-api-7d9f-a"]["status"]
    world.clock.advance(20 * 60)
    result = world.get_k8s_state(kind="pods")
    pods = _pods(result)
    assert set(pods) == {"checkout-api-7d9f-a", "checkout-api-7d9f-c"}
    assert pods["checkout-api-7d9f-a"]["status"]["reason"] == "CrashLoopBackOff"
    assert all(o["observed_at"] <= result["as_of"] for o in result["objects"])


def test_tool_never_passes_the_window_end(pack):
    with _open(pack) as w:
        w.clock.advance(10 * 3600)  # far past t0 + duration_minutes
        assert w.store.upper_bound() < w.clock.now
        assert w.get_k8s_state()["total"] == 5


def test_tool_without_k8s_says_so():
    with _open(EXAMPLE) as w:
        result = w.get_k8s_state(kind="pods")
    assert result["available"] is False and result["objects"] == []


def test_tool_errors_and_latency(pack):
    from replay_bench.latency import LatencyModel

    calls = []
    with _open(pack, LatencyModel()) as w:
        w.listeners.append(calls.append)
        w.get_k8s_state()
        with pytest.raises(ValueError, match="limit"):  # a ToolError
            w.get_k8s_state(kind="pods", limit=-1)
    assert [c.tool for c in calls] == ["get_k8s_state", "get_k8s_state"]
    assert calls[0].latency_seconds == 1.0 and calls[1].error


def test_tool_never_reads_truth(world, monkeypatch):
    real_open, real_read = Path.open, Path.read_text

    def guard_open(self, *a, **k):
        assert self.name != "truth.yaml"
        return real_open(self, *a, **k)

    def guard_read(self, *a, **k):
        assert self.name != "truth.yaml"
        return real_read(self, *a, **k)

    monkeypatch.setattr(Path, "open", guard_open)
    monkeypatch.setattr(Path, "read_text", guard_read)
    world.get_k8s_state()
    world.get_k8s_state(kind="pods")


def test_world_opens_with_truth_absent(pack):
    (pack / "truth.yaml").unlink()
    with _open(pack) as w:
        assert w.get_k8s_state()["total"] == 5


def test_no_truth_text_in_results(world, pack):
    truth = load_truth(pack)
    secrets = [rc.failure_mode for rc in truth.root_causes]
    secrets += [rc.trigger for rc in truth.root_causes if rc.trigger]
    secrets += [p for rc in truth.root_causes for p in rc.accepted_phrasings]
    world.clock.advance(30 * 60)
    blob = json.dumps(
        [world.get_k8s_state(), world.get_k8s_state(kind="pods"), world.get_k8s_state(name="shop")]
    ).lower()
    for s in secrets:
        assert s.lower() not in blob


def test_identical_runs_have_identical_transcripts(pack):
    def run():
        from replay_bench.latency import LatencyModel
        from replay_bench.transcript import TranscriptRecorder, deterministic_view

        rec = TranscriptRecorder()
        with _open(pack, LatencyModel(jitter=0.2, seed=4)) as w:
            rec.attach(w)
            w.get_k8s_state()
            w.get_k8s_state(kind="deploy")
            w.get_k8s_state(kind="pods", namespace="shop", limit=1)
        return deterministic_view(rec.entries)

    assert run() == run()


def test_mcp_lists_and_calls_the_tool(pack):
    mcp = pytest.importorskip("mcp")
    from replay_bench.mcp_server import build_server

    async def main():
        with _open(pack) as w:
            async with mcp.Client(build_server(w)) as client:
                tools = await client.list_tools()
                result = await client.call_tool("get_k8s_state", {"kind": "deployments"})
                return tools, result

    tools, result = asyncio.run(main())
    tool = next(t for t in tools.tools if t.name == "get_k8s_state")
    assert set(tool.input_schema["properties"]) == {"kind", "namespace", "name", "limit"}
    data = result.structured_content
    assert data["call_id"] == "call-0001"
    assert [o["name"] for o in data["objects"]] == ["checkout-api"]


# ---------------------------------------------------------------- leak scanner, pack info


def test_scanner_flags_a_cause_planted_in_an_object(pack):
    from replay_bench.leaks import scan_pack

    assert not [w for w in scan_pack(pack).warnings if w.location.startswith("k8s/")]
    planted = _obj(
        "2025-07-14T10:00:00Z",
        "ConfigMap",
        "checkout-api-config",
        "cm-1",
        data={"note": "connection pool exhaustion expected after the change"},
    )
    lines = sorted([*OBJECTS, planted], key=lambda o: k8s.from_line(o).sort_key())
    _write(pack / k8s.OBJECTS_FILE, lines)
    found = [w for w in scan_pack(pack).warnings if w.location.startswith("k8s/")]
    assert [w.rule for w in found] == ["quotes-truth"]
    assert found[0].location == f"k8s/objects.jsonl:{lines.index(planted) + 1}"


def test_scanner_flags_fault_objects(pack):
    from replay_bench.leaks import scan_pack

    chaos = _obj(
        "2025-07-14T15:00:00Z",
        "PodChaos",
        "kill-checkout",
        "c-1",
        api="chaos-mesh.org/v1alpha1",
        spec={"action": "pod-kill"},
    )
    lines = sorted([*OBJECTS, chaos], key=lambda o: k8s.from_line(o).sort_key())
    _write(pack / k8s.OBJECTS_FILE, lines)
    rules = {w.rule for w in scan_pack(pack).warnings if w.location.startswith("k8s/")}
    assert rules == {"fault-object"}


def test_pack_info_shows_the_k8s_summary(pack, capsys):
    assert main(["pack", "info", str(pack)]) == 0
    out = capsys.readouterr().out
    assert "k8s:       6 objects, 8 versions (Deployment, Namespace, Pod, ResourceQuota)" in out
    assert main(["pack", "info", str(EXAMPLE)]) == 0
    assert "k8s:" not in capsys.readouterr().out


def test_write_objects_keeps_sub_millisecond_order(tmp_path):
    """IRB-518: ITBench watch times have microseconds. Rounding them to milliseconds when
    writing made two versions in the same millisecond come out of sort order."""
    later = _obj("2025-07-14T10:00:00.887900Z", "Deployment", "a", "u1", api="apps/v1")
    earlier = _obj("2025-07-14T10:00:00.887100Z", "StatefulSet", "b", "u2", api="apps/v1")
    path = tmp_path / k8s.OBJECTS_FILE
    k8s.write_objects(path, [k8s.from_line(later), k8s.from_line(earlier)])
    lines = [json.loads(x) for x in path.read_text().splitlines()]
    assert [x["observed_at"] for x in lines] == [
        "2025-07-14T10:00:00.887100Z",
        "2025-07-14T10:00:00.887900Z",
    ]
    assert k8s.k8s_problems(tmp_path) == []
    assert k8s.iso(k8s.from_line(later).observed_at.replace(microsecond=887000)).endswith(".887Z")

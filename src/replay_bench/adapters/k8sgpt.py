"""K8sGPT adapter (IRB-310b): ``k8sgpt analyze`` over the pack's Kubernetes snapshot.

K8sGPT (https://github.com/k8sgpt-ai/k8sgpt, Apache 2.0) scans a cluster with rule-based
analyzers (pods, deployments, services, ingresses, ...) and lists what looks broken. It
reads a live API server only, so for each run the adapter:

1. reads the cluster state through the run's own tools: ``get_topology`` once, then
   ``get_k8s_state`` for the summary and for each kind the fake API serves (per namespace
   when a kind is truncated). Every read is in the transcript, at the run's clock;
2. serves those objects on 127.0.0.1 with :class:`~.k8s_api.FakeApiServer` and runs
   ``k8sgpt analyze --output json --no-cache`` against a generated kubeconfig, with a
   scratch ``HOME`` and config file and nothing else in the environment;
3. turns the results into a diagnosis and submits it with ``submit_diagnosis``.

No model is called: ``--explain`` (which sends findings to an AI provider) is never
passed, so a run costs $0 and is deterministic. K8sGPT reads the whole snapshot at once,
so it sees the cluster as it was when the run started.

Mapping (decided for IRB-310b; docs/ADAPTERS.md):

- one root cause per workload, named by the finding's parent object (or the object
  itself), mapped to a topology component when one matches the name or is its prefix
  (``payment-5d8f`` -> ``payment``);
- K8sGPT doesn't rank findings or say how sure it is, so causes on topology components
  come first, then the rest, each group in K8sGPT's analyzer order and then by name, and
  every cause gets the same confidence, ``1 / number of causes``;
- evidence: one claim per cause, the finding's text, citing the ``get_k8s_state`` calls
  that returned the objects it is about.

Run config::

    agent:
      k8sgpt: /path/to/k8sgpt      # the executable; default "k8sgpt" on PATH
      timeout_seconds: 120
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .base import AgentAdapter, AgentResult, AgentTask, McpEndpoint, Usage
from .k8s_api import BY_KIND, FakeApiServer, Snapshot

K8SGPT_VERSION = "0.4.41"  # the release this adapter was written and checked against
MAX_LIMIT = 200  # get_k8s_state's largest page
# K8sGPT v0.4.41's default analyzers, in the order its output groups them.
ANALYZER_ORDER = (
    "Pod",
    "Deployment",
    "ReplicaSet",
    "PersistentVolumeClaim",
    "Service",
    "Ingress",
    "StatefulSet",
    "CronJob",
    "Job",
    "Node",
    "ValidatingWebhookConfiguration",
    "MutatingWebhookConfiguration",
    "ConfigMap",
)
MODEL = "k8sgpt-analyze"  # no model is called; the usage line only carries the $0 cost
_WORKLOAD_SUFFIX = re.compile(r"-[a-z0-9]{8,10}(-[a-z0-9]{5})?$|-[a-z0-9]{5}$|-\d+$")


@dataclass(frozen=True)
class K8sGptConfig:
    k8sgpt: str = "k8sgpt"
    timeout_seconds: float = 120.0
    version: str = K8SGPT_VERSION

    def __post_init__(self) -> None:
        if not isinstance(self.k8sgpt, str) or not self.k8sgpt:
            raise ValueError("k8sgpt must be the executable to run")
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be > 0")

    @classmethod
    def from_config(cls, config: dict[str, Any] | None) -> K8sGptConfig:
        config = dict(config or {})
        unknown = set(config) - {"k8sgpt", "timeout_seconds", "version"}
        if unknown:
            raise ValueError(
                f"unknown keys {sorted(unknown)} (K8sGPT runs key-free: no backend, no explain)"
            )
        return cls(**config)


def _payload(result: Any) -> dict[str, Any]:
    if getattr(result, "structured_content", None) is not None:
        return result.structured_content
    text = "".join(c.text for c in result.content if getattr(c, "text", None))
    return json.loads(text) if text else {}


def _component(name: str, components: list[str]) -> tuple[str, bool]:
    """The topology component a workload name belongs to, and whether one matched."""
    if name in components:
        return name, True
    for c in sorted(components, key=len, reverse=True):
        if name.startswith(c + "-"):
            return c, True
    trimmed = _WORKLOAD_SUFFIX.sub("", name)
    if trimmed in components:
        return trimmed, True
    return name, False


def _short(ref: str) -> str:
    """``Deployment/ns/name`` or ``ns/name`` -> ``name``."""
    return ref.rsplit("/", 1)[-1]


def build_diagnosis(
    results: list[dict[str, Any]],
    components: list[str],
    cited: dict[str, list[str]],
) -> dict[str, Any]:
    """The diagnosis for K8sGPT's ``results`` (see the module docstring for the rules).

    ``cited`` maps ``Kind/namespace/name`` and ``namespace/name`` to the call ids that
    returned that object."""
    order = {k: i for i, k in enumerate(ANALYZER_ORDER)}

    def key(r: dict[str, Any]) -> tuple:
        return (order.get(r.get("kind", ""), len(order)), r.get("kind", ""), r.get("name", ""))

    causes: dict[str, dict[str, Any]] = {}
    for r in sorted(results, key=key):
        texts = [e.get("Text", "") for e in r.get("error") or [] if e.get("Text")]
        if not texts:
            continue
        workload = _short(r.get("parentObject") or "") or _short(r.get("name", ""))
        component, known = _component(workload, components)
        ids = sorted(
            set(
                cited.get(f"{r.get('kind')}/{r.get('name')}", []) + cited.get(r.get("name", ""), [])
            )
        )
        c = causes.setdefault(
            component, {"component": component, "known": known, "texts": [], "ids": set()}
        )
        c["texts"] += [f"{r.get('kind')} {r.get('name')}: {t}" for t in texts]
        c["ids"].update(ids)
    ranked = [c for c in causes.values() if c["known"]] + [
        c for c in causes.values() if not c["known"]
    ]
    if not ranked:
        return {
            "summary": "K8sGPT analyze found no problems in the cluster.",
            "root_causes": [],
            "evidence": [],
        }
    confidence = round(1 / len(ranked), 4)
    return {
        "summary": (
            f"K8sGPT analyze reported problems on {len(ranked)} workload(s); "
            f"first: {ranked[0]['texts'][0]}"
        )[:2000],
        "root_causes": [
            {
                "component": c["component"],
                "failure_mode": c["texts"][0].split(": ", 1)[-1][:500],
                "confidence": confidence,
            }
            for c in ranked
        ],
        "evidence": [
            {
                "claim": ("K8sGPT: " + "; ".join(c["texts"]))[:2000],
                "tool_call_ids": sorted(c["ids"]),
            }
            for c in ranked
        ],
    }


class K8sGptAdapter(AgentAdapter):
    name = "k8sgpt"
    config_type = K8sGptConfig

    def __init__(self, config: K8sGptConfig | None = None) -> None:
        self.config = config or K8sGptConfig()
        self.version = self.config.version

    def describe(self) -> dict[str, Any]:
        return {
            **super().describe(),
            "agent": "k8sgpt",
            "agent_version": self.config.version,
            "model": None,
            "command": "k8sgpt analyze --output json --no-cache --kubeconfig <replay>",
            "explain": False,
            "mapping": "irb-310b-1",
        }

    async def _read_state(
        self, client: Any
    ) -> tuple[list[dict[str, Any]], dict[str, list[str]], dict[str, Any]]:
        """Objects for the fake API, the call ids that returned each one, and notes."""
        summary = _payload(await client.call_tool("get_k8s_state", {}))
        notes: dict[str, Any] = {"available": bool(summary.get("available"))}
        if not summary.get("available"):
            return [], {}, notes
        per_kind: dict[str, list[str]] = {}
        for row in summary.get("summary") or []:
            if row.get("kind") in BY_KIND:
                per_kind.setdefault(row["kind"], []).append(row.get("namespace"))
        objects: list[dict[str, Any]] = []
        cited: dict[str, list[str]] = {}
        truncated: list[str] = []

        def take(page: dict[str, Any]) -> None:
            for o in page.get("objects") or []:
                objects.append(o["object"])
                ref = f"{o['namespace']}/{o['name']}" if o.get("namespace") else o["name"]
                for k in (ref, f"{o['kind']}/{ref}"):
                    cited.setdefault(k, []).append(page["call_id"])

        for kind in sorted(per_kind):
            page = _payload(
                await client.call_tool("get_k8s_state", {"kind": kind, "limit": MAX_LIMIT})
            )
            if not page.get("truncated"):
                take(page)
                continue
            for ns in sorted({n for n in per_kind[kind] if n}):
                part = _payload(
                    await client.call_tool(
                        "get_k8s_state", {"kind": kind, "namespace": ns, "limit": MAX_LIMIT}
                    )
                )
                take(part)
                if part.get("truncated"):
                    truncated.append(f"{kind}/{ns}")
        notes["objects"] = len(objects)
        if truncated:
            notes["truncated"] = truncated
        return objects, cited, notes

    async def _analyze(self, objects: list[dict[str, Any]]) -> tuple[dict[str, Any], list[str]]:
        exe = shutil.which(self.config.k8sgpt) or self.config.k8sgpt
        server = FakeApiServer(Snapshot(objects)).start()
        try:
            with tempfile.TemporaryDirectory(prefix="irb-k8sgpt-") as home:
                kubeconfig = Path(home, "kubeconfig")
                kubeconfig.write_text(server.kubeconfig())
                cmd = [
                    exe,
                    "analyze",
                    "--output",
                    "json",
                    "--no-cache",
                    "--kubeconfig",
                    str(kubeconfig),
                    "--config",
                    str(Path(home, "k8sgpt.yaml")),
                ]
                env = {
                    "HOME": home,
                    "XDG_CONFIG_HOME": home,
                    "XDG_CACHE_HOME": home,
                    "PATH": os.defpath,
                }
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    env=env,
                    cwd=home,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                try:
                    out, err = await asyncio.wait_for(
                        proc.communicate(), timeout=self.config.timeout_seconds
                    )
                except asyncio.TimeoutError:
                    proc.kill()
                    await proc.wait()
                    raise RuntimeError(
                        f"k8sgpt did not finish in {self.config.timeout_seconds:g} s"
                    ) from None
        finally:
            server.stop()
        if proc.returncode != 0:
            raise RuntimeError(
                f"k8sgpt exited with {proc.returncode}: {err.decode(errors='replace')[-500:]}"
            )
        try:
            report = json.loads(out)
        except json.JSONDecodeError:
            raise RuntimeError("k8sgpt printed no JSON report") from None
        return report, list(server.requests)

    async def investigate(self, task: AgentTask, endpoint: McpEndpoint) -> AgentResult:
        async with endpoint.client() as client:
            topology = _payload(await client.call_tool("get_topology", {}))
            components = sorted(s["name"] for s in topology.get("services") or [])
            objects, cited, notes = await self._read_state(client)
            if not notes["available"]:
                diagnosis = {
                    "summary": "No Kubernetes cluster state is available, so K8sGPT has "
                    "nothing to analyze.",
                    "root_causes": [],
                    "evidence": [],
                }
                await client.call_tool("submit_diagnosis", diagnosis)
                return AgentResult(
                    status="gave_up", final_text=diagnosis["summary"], usage=_free(), meta=notes
                )
            try:
                report, requests = await self._analyze(objects)
            except (OSError, RuntimeError) as e:
                return AgentResult(status="error", error=str(e), usage=_free(), meta=notes)
            results = report.get("results") or []
            diagnosis = build_diagnosis(results, components, cited)
            await client.call_tool("submit_diagnosis", diagnosis)
        meta = {
            **notes,
            "k8sgpt_status": report.get("status"),
            "k8sgpt_problems": report.get("problems"),
            "k8sgpt_errors": report.get("errors"),
            "api_requests": len(requests),
        }
        return AgentResult(
            status="finished", final_text=diagnosis["summary"], usage=_free(), meta=meta
        )


def _free() -> list[Usage]:
    return [Usage(model=MODEL, cost_usd=0.0)]

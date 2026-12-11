"""``bench run``: replay one pack against one agent, k times (IRB-305).

Each run gets a fresh world: a new simulated clock at the pack's start, a new latency model
seeded with the run's seed, a new MCP server and a new transcript. Nothing carries over
between runs, so run *i* with seed *s* behaves the same however many runs come before it
(invariant 4). Run *i* (1-based) uses seed ``seed + i - 1``.

Output, one folder per batch::

    <out>/<batch-id>/
      run-01/
        harness-card.yaml  the conditions of the run: versions, pack, agent, tools, limits (IRB-306)
        transcript.jsonl   every tool call, usage, how the run ended (IRB-204)
        diagnosis.json     the accepted submit_diagnosis arguments, if any
        outcome.json       RunOutcome: reason, budgets, usage, cost
      run-02/ ...

The batch id is ``<pack>__<agent>__<UTC wall time>``; wall time only names the folder.

This module is harness-side: it never reads ``truth.yaml`` (it loads packs with
:func:`~replay_bench.pack.load_pack_for_agent`), and scoring runs separately.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import re
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import __version__
from .adapters.base import AgentAdapter, Limits, McpEndpoint, Prices
from .adapters.runner import RunOutcome, make_task, run_adapter
from .agent_tools import IncidentWorld, jsonable
from .approvals import ApprovalScript
from .latency import LatencyModel
from .pack import Pack, load_pack_for_agent
from .registry import Registry
from .transcript import TranscriptRecorder

RUN_CONFIG_SECTIONS = frozenset({"latency", "approvals", "limits", "pricing", "agent", "seed"})
BUILTIN_AGENTS = {
    "claude": "replay_bench.adapters.claude:ClaudeAdapter",
    "mcp-command": "replay_bench.adapters.command:CommandAdapter",
    "holmesgpt": "replay_bench.adapters.holmes:HolmesAdapter",
    "aurora": "replay_bench.adapters.aurora:AuroraAdapter",
    "opensre": "replay_bench.adapters.opensre:OpenSreAdapter",
    "claude-code": "replay_bench.adapters.claude_code:ClaudeCodeAdapter",
    "openhands": "replay_bench.adapters.openhands:OpenHandsAdapter",
    "k8sgpt": "replay_bench.adapters.k8sgpt:K8sGptAdapter",
}


class NotApplicable(Exception):
    """The registry says this agent does not apply to this pack (IRB-312): skip, don't fail."""


class RunError(ValueError):
    """A run could not be set up (bad config, unknown agent)."""


@dataclass(frozen=True)
class RunSettings:
    """Everything a batch needs besides the pack and the agent, from the run config."""

    latency: dict[str, Any] = field(default_factory=dict)
    no_latency: bool = False
    approvals: ApprovalScript = field(default_factory=ApprovalScript)
    limits: Limits = field(default_factory=Limits)
    prices: Prices = field(default_factory=Prices)
    agent: dict[str, Any] = field(default_factory=dict)
    seed: int = 0
    start_offset_minutes: float | None = None

    @classmethod
    def from_config(
        cls,
        config: dict[str, Any] | None,
        no_latency: bool = False,
        start_offset_minutes: float | None = None,
        seed: int | None = None,
    ) -> RunSettings:
        config = dict(config or {})
        unknown = set(config) - RUN_CONFIG_SECTIONS
        if unknown:
            raise RunError(f"unknown run config sections {sorted(unknown)}")
        raw_seed = config.get("seed", 0) if seed is None else seed
        if isinstance(raw_seed, bool) or not isinstance(raw_seed, int):
            raise RunError("seed must be an integer")
        agent = config.get("agent") or {}
        if not isinstance(agent, dict):
            raise RunError("agent must be a mapping of adapter settings")
        latency = config.get("latency") or {}
        if "seed" in latency:
            raise RunError("set the top-level seed, not latency.seed; each run derives its own")
        try:
            LatencyModel.from_config(latency)  # validate now, build per run
            return cls(
                latency=dict(latency),
                no_latency=no_latency,
                approvals=ApprovalScript.from_config(config.get("approvals")),
                limits=Limits.from_config(config.get("limits")),
                prices=Prices.from_config(config.get("pricing")),
                agent=dict(agent),
                seed=raw_seed,
                start_offset_minutes=start_offset_minutes,
            )
        except (TypeError, ValueError) as e:
            if isinstance(e, RunError):
                raise
            raise RunError(str(e)) from None

    def latency_for(self, seed: int) -> LatencyModel:
        if self.no_latency:
            return LatencyModel.off()
        return LatencyModel.from_config({**self.latency, "seed": seed})


AdapterFactory = Callable[[dict[str, Any]], AgentAdapter]


def resolve_agent(name: str) -> AdapterFactory:
    """An adapter factory for ``name``: a built-in agent (``claude``) or ``module:Class``.

    The factory takes the run config's ``agent`` section. A class with ``from_config`` on
    its config type (as the Claude adapter has) gets that; otherwise it is called with the
    settings as keyword arguments.
    """
    target = BUILTIN_AGENTS.get(name, name)
    if ":" not in target:
        known = ", ".join(sorted(BUILTIN_AGENTS))
        raise RunError(f"unknown agent {name!r}: use one of {known} or 'package.module:Class'")
    module_name, _, attr = target.partition(":")
    try:
        cls = getattr(importlib.import_module(module_name), attr)
    except ImportError as e:
        raise RunError(f"agent {name!r} needs a missing package ({e.name})") from None
    except AttributeError:
        raise RunError(f"agent {name!r}: {module_name} has no {attr}") from None
    if not (isinstance(cls, type) and issubclass(cls, AgentAdapter)):
        raise RunError(f"agent {name!r}: {target} is not an AgentAdapter")

    def factory(settings: dict[str, Any]) -> AgentAdapter:
        config_type = getattr(cls, "config_type", None)
        try:
            if config_type is not None:
                return cls(config_type.from_config(settings))
            return cls(**settings)
        except (TypeError, ValueError) as e:
            raise RunError(f"agent {name!r}: bad settings ({e})") from None

    return factory


@dataclass
class RunRecord:
    run: int
    seed: int
    folder: Path
    outcome: RunOutcome


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", text).strip("-") or "agent"


def batch_folder(out: Path, pack: Pack, agent: str, now: datetime | None = None) -> Path:
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    base = out / f"{_slug(pack.id)}__{_slug(agent)}__{stamp}"
    folder, n = base, 1
    while folder.exists():
        n += 1
        folder = base.with_name(f"{base.name}-{n}")
    return folder


def _write_json(path: Path, data: Any) -> None:
    text = json.dumps(jsonable(data), indent=2, sort_keys=True, allow_nan=False)
    path.write_text(text + "\n", encoding="utf-8")


def _latency_dict(model: LatencyModel) -> dict[str, Any]:
    return {
        "scale": model.scale,
        "jitter": model.jitter,
        "seed": model.seed,
        "tools": {name: vars(t) for name, t in sorted(model.tools.items())},
        "default": vars(model.default),
    }


async def run_once(
    pack: Pack,
    adapter: AgentAdapter,
    settings: RunSettings,
    folder: Path,
    run_id: str,
    seed: int,
    run: int = 1,
    registry_entry: dict[str, Any] | None = None,
) -> RunOutcome:
    """One run in a fresh world; writes the harness card, transcript, diagnosis and
    outcome into ``folder``. The card is written first, so it exists even if the run
    crashes."""
    from .harness_card import build_card, list_offered_tools, write_card
    from .mcp_server import INSTRUCTIONS, build_server

    folder.mkdir(parents=True, exist_ok=False)
    latency = settings.latency_for(seed)
    world = IncidentWorld.open(
        pack,
        start_offset_minutes=settings.start_offset_minutes,
        latency=latency,
        approvals=settings.approvals,
    )
    try:
        endpoint = McpEndpoint(server=build_server(world))
        tools = await list_offered_tools(endpoint)
        card = build_card(
            pack, adapter.describe(), tools, settings, run, seed, _latency_dict(latency)
        )
        card["registry"] = registry_entry  # None: the agent ran unregistered
        write_card(folder, card)
        with TranscriptRecorder(folder / "transcript.jsonl") as recorder:
            recorder.attach(world, __version__)
            task = make_task(world, run_id, settings.limits, seed=seed, instructions=INSTRUCTIONS)
            outcome = await run_adapter(adapter, world, endpoint, task, recorder, settings.prices)
        if world.diagnosis is not None:
            _write_json(folder / "diagnosis.json", asdict(world.diagnosis))
        _write_json(folder / "outcome.json", {"run_id": run_id, "seed": seed, **asdict(outcome)})
        return outcome
    finally:
        world.close()


def run_batch(
    pack_path: str | Path,
    agent: str,
    runs: int,
    settings: RunSettings,
    out: str | Path = "runs",
    factory: AdapterFactory | None = None,
    on_run: Callable[[RunRecord], None] | None = None,
    registry: Registry | None = None,
) -> tuple[Path, list[RunRecord]]:
    """Run ``agent`` on the pack ``runs`` times; returns the batch folder and the records.

    A new adapter is built for every run, so no agent state carries over. With a
    ``registry`` that lists ``agent``, its adapter is used and its entry goes into every
    harness card; a pack outside the agent's ``pack_tags`` raises :class:`NotApplicable`
    before anything is written.
    """
    if runs < 1:
        raise RunError("runs must be >= 1")
    pack = load_pack_for_agent(pack_path)
    entry = registry.get(agent) if registry is not None else None
    if entry is not None:
        ok, why = entry.applies_to(pack.manifest.get("tags"))
        if not ok:
            raise NotApplicable(f"{pack.id}: not applicable ({why})")
    factory = factory or resolve_agent(entry.adapter if entry is not None else agent)
    registry_entry = entry.card() if entry is not None else None
    folder = batch_folder(Path(out), pack, agent)
    records = []
    for i in range(1, runs + 1):
        seed = settings.seed + i - 1
        run_folder = folder / f"run-{i:02d}"
        adapter = factory(settings.agent)
        outcome = asyncio.run(
            run_once(
                pack,
                adapter,
                settings,
                run_folder,
                f"{folder.name}/run-{i:02d}",
                seed,
                i,
                registry_entry,
            )
        )
        record = RunRecord(i, seed, run_folder, outcome)
        records.append(record)
        if on_run is not None:
            on_run(record)
    return folder, records

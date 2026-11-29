"""Run one adapter against one incident world (IRB-301).

``bench run`` (IRB-305) builds a fresh world, server and recorder per run and calls
:func:`run_adapter`. The runner owns everything the adapter shouldn't decide:

- the wall-clock timeout (a safety net, not part of the score);
- the deterministic budgets: tool calls and simulated minutes. When one runs out the
  world refuses further investigation but still accepts ``submit_diagnosis``; an agent
  that keeps calling other tools after that is stopped;
- recording usage and cost in the transcript, and how the run ended.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

from ..agent_tools import IncidentWorld, ToolCall, ToolError, iso
from ..pack import agent_visible_manifest, parse_ts
from ..transcript import TranscriptRecorder
from .base import AgentAdapter, AgentResult, AgentTask, Limits, McpEndpoint, Prices, Usage

REFUSED_AFTER_BUDGET = 3  # calls refused after a budget ran out before the agent is stopped


@dataclass
class RunOutcome:
    reason: str  # a transcript end reason: diagnosis_submitted, timeout, budget_exhausted, ...
    detail: str | None
    diagnosis_source: str | None  # "tool", "adapter" or None
    tool_calls: int
    sim_seconds: float
    usage: Usage  # totals
    cost_usd: float | None  # None when any turn's cost is unknown
    wall_seconds: float  # informational only (invariant 4)
    final_text: str | None = None
    adapter_error: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)


def make_task(
    world: IncidentWorld, run_id: str, limits: Limits, seed: int = 0, instructions: str = ""
) -> AgentTask:
    """The agent's starting point: agent-visible manifest fields and the alert, if it has
    fired by the start of the run. Never reads truth."""
    alert = world.pack.alert
    fired = alert if parse_ts(alert["timestamp"]) <= world.clock.now else None
    return AgentTask(
        run_id=run_id,
        incident=agent_visible_manifest(world.pack.manifest),
        alert=dict(fired) if fired else None,
        started_at=iso(world.clock.now),
        limits=limits,
        seed=seed,
        instructions=instructions,
    )


class _Budget:
    def __init__(self, world: IncidentWorld, limits: Limits) -> None:
        self.world, self.limits = world, limits
        self.start = world.clock.now
        self.calls = 0  # every tool call, refused ones included
        self.counted = 0  # calls before a budget ran out
        self.refused_after = 0
        self.exhausted: str | None = None
        self.task: asyncio.Task | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.stopped = False

    def __call__(self, call: ToolCall) -> None:
        self.calls += 1
        if self.exhausted is not None:
            if call.error and call.tool != "submit_diagnosis":
                self.refused_after += 1
                if self.refused_after >= REFUSED_AFTER_BUDGET:
                    self._stop()
            return
        self.counted += 1
        lim = self.limits
        sim_minutes = (self.world.clock.now - self.start).total_seconds() / 60
        if lim.max_tool_calls is not None and self.counted >= lim.max_tool_calls:
            self.exhausted = f"tool call budget ({lim.max_tool_calls}) used up"
        elif lim.max_sim_minutes is not None and sim_minutes >= lim.max_sim_minutes:
            self.exhausted = f"time budget ({lim.max_sim_minutes:g} simulated minutes) used up"
        if self.exhausted:
            self.world.end_investigation(self.exhausted, allow_diagnosis=True)

    def _stop(self) -> None:
        if self.task is not None and self.loop is not None and not self.stopped:
            self.stopped = True
            self.loop.call_soon_threadsafe(self.task.cancel)


def _submit_for_agent(world: IncidentWorld, diagnosis: dict[str, Any]) -> str | None:
    """Record a diagnosis the adapter returned (for agents that can't call the tool) through
    the same tool, so the transcript looks the same. Returns an error, if any."""
    try:
        world.submit_diagnosis(
            root_causes=diagnosis.get("root_causes"),
            summary=diagnosis.get("summary"),
            evidence=diagnosis.get("evidence"),
            proposed_actions=diagnosis.get("proposed_actions"),
        )
    except (ToolError, TypeError, AttributeError) as e:
        return str(e)
    return None


async def run_adapter(
    adapter: AgentAdapter,
    world: IncidentWorld,
    endpoint: McpEndpoint,
    task: AgentTask,
    recorder: TranscriptRecorder | None = None,
    prices: Prices | None = None,
) -> RunOutcome:
    """Run ``adapter`` on ``world`` until it stops, times out or runs out of budget, then
    end the transcript (if a recorder is attached) with the reason."""
    prices = prices or Prices()
    budget = _Budget(world, task.limits)
    world.listeners.append(budget)
    wall_start = time.perf_counter()
    result: AgentResult | None = None
    reason, detail, adapter_error = "stopped", None, None
    try:
        try:
            await asyncio.wait_for(adapter.start(), timeout=task.limits.wall_seconds)
            budget.loop = asyncio.get_running_loop()
            budget.task = asyncio.ensure_future(adapter.investigate(task, endpoint))
            remaining = task.limits.wall_seconds - (time.perf_counter() - wall_start)
            result = await asyncio.wait_for(budget.task, timeout=max(remaining, 0.001))
        except (TimeoutError, asyncio.TimeoutError):  # distinct types on 3.10
            reason, detail = "timeout", f"no answer within {task.limits.wall_seconds:g}s"
        except asyncio.CancelledError:
            if not budget.stopped:
                raise
            reason = "budget_exhausted"
            detail = f"{budget.exhausted}; the agent kept calling tools"
        except Exception as e:  # noqa: BLE001 - any adapter failure ends the run, recorded
            reason, adapter_error = "agent_error", f"{type(e).__name__}: {e}"[:500]
            detail = adapter_error
    finally:
        try:
            await asyncio.wait_for(adapter.stop(), timeout=30)
        except Exception as e:  # noqa: BLE001 - a failing stop must not hide the outcome
            note = f"adapter stop failed: {type(e).__name__}: {e}"[:500]
            if recorder is not None and not recorder.ended:
                recorder.note(note)
        world.listeners.remove(budget)

    source = "tool" if world.diagnosis is not None else None
    if result is not None:
        if result.status == "error":
            reason, adapter_error = "agent_error", result.error or "adapter reported an error"
            detail = adapter_error
        if source is None and result.diagnosis is not None:
            error = _submit_for_agent(world, result.diagnosis)
            if error is None:
                source = "adapter"
                if recorder is not None:
                    recorder.note("diagnosis returned by the adapter; submitted on its behalf")
            else:
                detail = f"adapter diagnosis rejected: {error}"
    if world.diagnosis is not None:
        reason = "diagnosis_submitted"
    elif result is not None and reason == "stopped":
        if budget.exhausted:
            reason, detail = "budget_exhausted", budget.exhausted
        else:
            detail = detail or f"agent {result.status} without a diagnosis"

    if result is not None:
        turns = result.usage
    else:  # cut off: count what the agent spent before the timeout, budget or crash
        try:
            turns = list(adapter.usage_so_far())
        except Exception as e:  # noqa: BLE001 - a failing report must not hide the outcome
            turns = []
            if recorder is not None and not recorder.ended:
                recorder.note(f"adapter usage_so_far failed: {type(e).__name__}: {e}"[:500])
        if turns and recorder is not None and not recorder.ended:
            recorder.note(f"usage up to the cut-off ({len(turns)} turns), reported by the adapter")
    total = Usage(model=_one_model(turns))
    costs = []
    for u in turns:
        total.input_tokens += u.input_tokens
        total.output_tokens += u.output_tokens
        total.cache_read_tokens += u.cache_read_tokens
        total.cache_write_tokens += u.cache_write_tokens
        cost = prices.cost(u)
        costs.append(cost)
        if recorder is not None and not recorder.ended:
            recorder.record_usage(
                model=u.model,
                input_tokens=u.input_tokens,
                output_tokens=u.output_tokens,
                cache_read_tokens=u.cache_read_tokens,
                cost_usd=None if cost is None else round(cost, 9),  # display precision
                turn=u.turn,
            )
    cost_usd = round(sum(costs), 6) if costs and None not in costs else None
    total.cost_usd = cost_usd
    if recorder is not None and not recorder.ended:
        recorder.end(reason, detail)
    return RunOutcome(
        reason=reason,
        detail=detail,
        diagnosis_source=source,
        tool_calls=budget.calls,
        sim_seconds=(world.clock.now - budget.start).total_seconds(),
        usage=total,
        cost_usd=cost_usd,
        wall_seconds=round(time.perf_counter() - wall_start, 3),
        final_text=result.final_text if result else None,
        adapter_error=adapter_error,
        meta=result.meta if result else {},
    )


def _one_model(turns: list[Usage]) -> str | None:
    models = sorted({u.model for u in turns if u.model})
    return models[0] if len(models) == 1 else (", ".join(models) or None)

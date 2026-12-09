"""Simulated tool latency (IRB-107).

Real investigations cost time: every query an on-call engineer runs takes seconds, and wide
log searches take longer. Each agent tool call therefore advances the simulated clock by

    scale * (base_seconds + per_1k_rows_seconds * rows / 1000 + per_hour_seconds * hours)

capped at ``max_seconds``, where ``rows`` is the size of the result and ``hours`` the width
of the time range queried. Optional jitter multiplies the cost by a factor in
``[1 - jitter, 1 + jitter]`` drawn from a ``random.Random(seed)``, so the same seed and the
same sequence of calls give the same clock (invariant 4). Costs are rounded to the
millisecond.

Order of operations for a tool call: the query runs at the current ``clock.now``, then the
clock advances by the cost. The agent sees data as of the moment it asked; the next call
happens later. Alerts and new telemetry can arrive in between.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any

from .clock import SimulatedClock


@dataclass(frozen=True)
class ToolLatency:
    base_seconds: float
    per_1k_rows_seconds: float = 0.0
    per_hour_seconds: float = 0.0
    max_seconds: float | None = None

    def __post_init__(self) -> None:
        for name in ("base_seconds", "per_1k_rows_seconds", "per_hour_seconds"):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} must not be negative")
        if self.max_seconds is not None and self.max_seconds < self.base_seconds:
            raise ValueError("max_seconds must be at least base_seconds")


# Defaults roughly match a responsive observability stack used by a person at a keyboard.
DEFAULT_TOOLS: dict[str, ToolLatency] = {
    "query_metrics": ToolLatency(
        2.0, per_1k_rows_seconds=0.5, per_hour_seconds=0.5, max_seconds=30
    ),
    "search_logs": ToolLatency(3.0, per_1k_rows_seconds=1.0, per_hour_seconds=1.0, max_seconds=60),
    "get_traces": ToolLatency(2.0, per_1k_rows_seconds=0.5, per_hour_seconds=0.5, max_seconds=30),
    "list_changes": ToolLatency(1.0),
    "get_topology": ToolLatency(1.0),
    "search_runbooks": ToolLatency(1.5),
    "search_past_incidents": ToolLatency(1.5),
    "get_k8s_state": ToolLatency(1.0),
    "get_current_alerts": ToolLatency(0.5),
    "request_approval": ToolLatency(0.5),  # the scripted reply's own delay is set by the script
    "submit_diagnosis": ToolLatency(0.0),
}
DEFAULT_UNKNOWN = ToolLatency(1.0)

_TOOL_KEYS = {"base_seconds", "per_1k_rows_seconds", "per_hour_seconds", "max_seconds"}
_MODEL_KEYS = {"scale", "jitter", "seed", "tools", "default"}


@dataclass
class LatencyModel:
    tools: dict[str, ToolLatency] = field(default_factory=lambda: dict(DEFAULT_TOOLS))
    default: ToolLatency = DEFAULT_UNKNOWN
    scale: float = 1.0
    jitter: float = 0.0
    seed: int = 0
    _rng: random.Random = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self.scale < 0:
            raise ValueError("scale must not be negative")
        if not 0 <= self.jitter < 1:
            raise ValueError("jitter must be in [0, 1)")
        self._rng = random.Random(self.seed)

    @classmethod
    def off(cls) -> LatencyModel:
        """No latency: the clock moves only when the harness moves it."""
        return cls(scale=0.0)

    @classmethod
    def from_config(cls, config: dict[str, Any] | None) -> LatencyModel:
        """Build from a run config's ``latency:`` section; unknown keys are errors.

        Example::

            latency:
              scale: 1.0
              jitter: 0.2
              seed: 7
              tools:
                search_logs: {base_seconds: 5, per_hour_seconds: 2}
        """
        config = dict(config or {})
        unknown = set(config) - _MODEL_KEYS
        if unknown:
            raise ValueError(f"unknown latency settings {sorted(unknown)}")
        tools = dict(DEFAULT_TOOLS)
        for name, override in sorted((config.get("tools") or {}).items()):
            tools[name] = _merge(tools.get(name, DEFAULT_UNKNOWN), override, f"tools.{name}")
        default = _merge(DEFAULT_UNKNOWN, config.get("default") or {}, "default")
        return cls(
            tools=tools,
            default=default,
            scale=float(config.get("scale", 1.0)),
            jitter=float(config.get("jitter", 0.0)),
            seed=int(config.get("seed", 0)),
        )

    def cost(self, tool: str, rows: int = 0, span: timedelta | None = None) -> float:
        """Seconds a call costs, before jitter."""
        if rows < 0:
            raise ValueError("rows must not be negative")
        t = self.tools.get(tool, self.default)
        hours = max(span.total_seconds(), 0) / 3600 if span is not None else 0.0
        seconds = t.base_seconds + t.per_1k_rows_seconds * rows / 1000 + t.per_hour_seconds * hours
        if t.max_seconds is not None:
            seconds = min(seconds, t.max_seconds)
        return seconds * self.scale

    def charge(
        self, clock: SimulatedClock, tool: str, rows: int = 0, span: timedelta | None = None
    ) -> float:
        """Advance ``clock`` by the cost of one call and return the seconds charged."""
        seconds = self.cost(tool, rows, span)
        if self.jitter:
            seconds *= self._rng.uniform(1 - self.jitter, 1 + self.jitter)
        seconds = round(seconds, 3)
        clock.advance(seconds)
        return seconds


def _merge(base: ToolLatency, override: dict[str, Any], where: str) -> ToolLatency:
    if not isinstance(override, dict):
        raise ValueError(f"latency {where} must be a mapping")  # noqa: TRY004 (one error type for bad config)
    unknown = set(override) - _TOOL_KEYS
    if unknown:
        raise ValueError(f"unknown latency settings in {where}: {sorted(unknown)}")
    values = {k: (None if v is None else float(v)) for k, v in override.items()}
    return replace(base, **values)

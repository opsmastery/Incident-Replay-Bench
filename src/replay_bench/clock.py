"""Simulated incident clock.

The run starts at the pack's t0 (optionally offset, to model starting an
investigation hours after onset). Data stamped after ``now`` is invisible to the agent.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from .pack import parse_ts


@dataclass
class SimulatedClock:
    t0: datetime
    elapsed: timedelta = timedelta(0)

    @classmethod
    def starting_at(cls, t0: str | datetime, offset_minutes: float = 0) -> SimulatedClock:
        return cls(t0=parse_ts(t0), elapsed=timedelta(minutes=offset_minutes))

    @property
    def now(self) -> datetime:
        return self.t0 + self.elapsed

    def advance(self, seconds: float) -> datetime:
        """Move time forward, e.g. by the simulated latency of a tool call."""
        if seconds < 0:
            raise ValueError("the clock only moves forward")
        self.elapsed += timedelta(seconds=seconds)
        return self.now

    def is_visible(self, timestamp: str | datetime) -> bool:
        return parse_ts(timestamp) <= self.now

    def visible(self, records: list[dict], key: str = "timestamp") -> list[dict]:
        """Filter records to those the agent is allowed to see right now."""
        return [r for r in records if self.is_visible(r[key])]

    @property
    def minutes_since_t0(self) -> float:
        return self.elapsed.total_seconds() / 60

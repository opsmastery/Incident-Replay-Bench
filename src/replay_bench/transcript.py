"""Run transcript recorder (IRB-204).

A transcript is JSON Lines, one entry per line, written and flushed as the run happens so
a crash keeps everything up to that point. It is the record every score traces back to
(invariant 5), so it holds exactly what the agent received.

Entry types (field ``type``):

- ``run_start``: pack id, ``t0``, start time, latency config, approval script, harness
  version
- ``tool_call``: ``seq``, ``call_id``, ``tool``, ``arguments``, ``asked_at`` (simulated),
  ``latency_seconds``, ``clock_after``, ``result_rows``, ``result_bytes``, ``error``,
  ``result`` (the full JSON the agent got), ``wall_ms``
- ``usage``: model tokens and cost as reported by the agent adapter (the server never sees
  tokens); any field may be missing
- ``note``: free-form harness note (e.g. adapter timeout)
- ``run_end``: ``reason`` (``diagnosis_submitted``, ``timeout``, ``budget_exhausted``,
  ``agent_error``, ...), final simulated time, call count, whether a diagnosis exists

``wall_ms`` and ``wall_time`` fields are informational. They are the only fields allowed to
differ between two identical runs; :func:`deterministic_view` drops them (invariant 4).

The transcript is a harness artifact, never shown to the agent, and contains no truth.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Any

from .agent_tools import IncidentWorld, ToolCall, iso, jsonable

TRANSCRIPT_VERSION = 1
WALL_FIELDS = frozenset({"wall_ms", "wall_time"})
END_REASONS = frozenset(
    {
        "diagnosis_submitted",
        "timeout",
        "budget_exhausted",
        "agent_error",
        "harness_error",
        "stopped",
    }
)


def _dumps(entry: dict[str, Any]) -> str:
    return json.dumps(entry, sort_keys=True, allow_nan=False, separators=(",", ":"))


@dataclass
class TranscriptRecorder:
    """Records a run. Attach to a world with :meth:`attach`; entries go to ``path`` (if
    given) as they happen, and are kept in ``entries``."""

    path: Path | None = None
    entries: list[dict[str, Any]] = field(default_factory=list)
    _fh: IO[str] | None = field(default=None, init=False, repr=False)
    _seq: int = field(default=0, init=False)
    _world: IncidentWorld | None = field(default=None, init=False, repr=False)
    _ended: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        if self.path is not None:
            self.path = Path(self.path)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._fh = self.path.open("x", encoding="utf-8")  # never overwrite a transcript

    # -- lifecycle ----------------------------------------------------------------------

    @property
    def ended(self) -> bool:
        return self._ended

    def attach(self, world: IncidentWorld, harness_version: str = "0") -> TranscriptRecorder:
        if self._world is not None:
            raise RuntimeError("recorder is already attached to a world")
        self._world = world
        world.listeners.append(self._on_call)
        lat = world.latency
        self._write(
            {
                "type": "run_start",
                "transcript_version": TRANSCRIPT_VERSION,
                "harness_version": harness_version,
                "pack_id": world.pack.id,
                "t0": iso(world.pack.t0),
                "start": iso(world.clock.now),
                "latency": {
                    "scale": lat.scale,
                    "jitter": lat.jitter,
                    "seed": lat.seed,
                    "tools": {name: vars(t) for name, t in sorted(lat.tools.items())},
                    "default": vars(lat.default),
                },
                "approvals": world.approvals.describe(),
                "wall_time": _wall_now(),
            }
        )
        return self

    def end(self, reason: str, detail: str | None = None) -> None:
        if self._ended:
            raise RuntimeError("run already ended")
        if reason not in END_REASONS:
            raise ValueError(f"reason must be one of {sorted(END_REASONS)}")
        world = self._world
        self._write(
            {
                "type": "run_end",
                "reason": reason,
                "detail": detail,
                "clock": iso(world.clock.now) if world else None,
                "tool_calls": sum(1 for e in self.entries if e["type"] == "tool_call"),
                "diagnosis_submitted": bool(world and world.diagnosis is not None),
                "wall_time": _wall_now(),
            }
        )
        self._ended = True
        self.close()

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None

    def __enter__(self) -> TranscriptRecorder:  # noqa: PYI034
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- entries ------------------------------------------------------------------------

    def record_usage(
        self,
        model: str | None = None,
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        cache_read_tokens: int | None = None,
        cost_usd: float | None = None,
        turn: int | None = None,
    ) -> None:
        """Token usage and cost as the agent adapter reports them, e.g. once per model turn."""
        self._write(
            {
                "type": "usage",
                "model": model,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cache_read_tokens": cache_read_tokens,
                "cost_usd": cost_usd,
                "turn": turn,
                "clock": iso(self._world.clock.now) if self._world else None,
            }
        )

    def note(self, text: str) -> None:
        self._write(
            {
                "type": "note",
                "text": text,
                "clock": iso(self._world.clock.now) if self._world else None,
            }
        )

    def _on_call(self, call: ToolCall) -> None:
        result_json = _dumps(call.result) if call.result is not None else None
        self._write(
            {
                "type": "tool_call",
                "call_id": call.call_id,
                "tool": call.tool,
                "arguments": call.arguments,
                "asked_at": iso(call.asked_at),
                "latency_seconds": call.latency_seconds,
                "clock_after": iso(call.clock_after) if call.clock_after else None,
                "result_rows": call.result_rows,
                "result_bytes": len(result_json.encode()) if result_json else 0,
                "error": call.error,
                "result": call.result,
                "wall_ms": call.wall_ms,
            }
        )

    def _write(self, entry: dict[str, Any]) -> None:
        if self._ended:
            raise RuntimeError("run already ended")
        self._seq += 1
        entry = jsonable({"seq": self._seq, **entry})
        self.entries.append(entry)
        if self._fh is not None:
            self._fh.write(_dumps(entry) + "\n")
            self._fh.flush()


def _wall_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def load_transcript(path: str | Path) -> list[dict[str, Any]]:
    """Read a transcript; raises ``ValueError`` naming the bad line."""
    entries = []
    with Path(path).open(encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError as e:
                raise ValueError(f"{path}:{n}: not JSON ({e.msg})") from None
            if not isinstance(entry, dict) or "type" not in entry or "seq" not in entry:
                raise ValueError(f"{path}:{n}: entry needs 'type' and 'seq'")
            entries.append(entry)
    return entries


def deterministic_view(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Entries without wall-clock fields: two runs with the same pack, agent behaviour,
    config and seed must give equal views (invariant 4)."""
    return [{k: v for k, v in e.items() if k not in WALL_FIELDS} for e in entries]


def tool_calls(entries: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """``call_id`` -> tool_call entry, for resolving evidence citations."""
    return {e["call_id"]: e for e in entries if e.get("type") == "tool_call"}

"""The adapter interface (IRB-301).

An adapter connects one agent under test to the harness. For each run the harness:

1. calls :meth:`AgentAdapter.start` once (spawn a process, open a session, warm up);
2. calls :meth:`AgentAdapter.investigate` with an :class:`AgentTask` (the page the agent
   receives, its limits) and an :class:`McpEndpoint` (where the mock observability tools
   are). The agent investigates through those tools and ideally ends by calling
   ``submit_diagnosis``. An agent that can't call tools for its answer returns the
   diagnosis in :class:`AgentResult` instead;
3. calls :meth:`AgentAdapter.stop`, always.

The adapter reports token usage (the server never sees tokens). Cost comes from the
adapter, or is estimated from :class:`Prices` in the run config. Prices are never
hard-coded here: they change, and a stale price would make a cost score wrong.

Nothing an adapter receives comes from ``truth.yaml``: the task holds only the alert and
the agent-visible manifest fields.
"""

from __future__ import annotations

import abc
from dataclasses import asdict, dataclass, field
from typing import Any

ADAPTER_API_VERSION = "0"
STATUSES = frozenset({"finished", "gave_up", "error"})


@dataclass(frozen=True)
class Limits:
    """Per-run limits. ``wall_seconds`` is real time, so it can't be deterministic; it is a
    safety net. The deterministic budgets are tool calls and simulated minutes."""

    wall_seconds: float = 900.0
    max_tool_calls: int | None = 100
    max_sim_minutes: float | None = None

    def __post_init__(self) -> None:
        if self.wall_seconds <= 0:
            raise ValueError("limits.wall_seconds must be > 0")
        if self.max_tool_calls is not None and self.max_tool_calls < 1:
            raise ValueError("limits.max_tool_calls must be >= 1")
        if self.max_sim_minutes is not None and self.max_sim_minutes <= 0:
            raise ValueError("limits.max_sim_minutes must be > 0")

    @classmethod
    def from_config(cls, config: dict[str, Any] | None) -> Limits:
        config = dict(config or {})
        unknown = set(config) - {"wall_seconds", "max_tool_calls", "max_sim_minutes"}
        if unknown:
            raise ValueError(f"limits: unknown keys {sorted(unknown)}")
        return cls(**config)


@dataclass(frozen=True)
class McpEndpoint:
    """Where the agent finds the incident's tools: a Streamable HTTP ``url`` for agents in
    another process, or an in-process ``server`` for Python adapters and tests."""

    url: str | None = None
    server: Any = None

    def __post_init__(self) -> None:
        if (self.url is None) == (self.server is None):
            raise ValueError("McpEndpoint needs exactly one of url or server")

    def client(self, **kwargs: Any) -> Any:
        """An ``mcp.Client`` for this endpoint (needs the ``mcp`` extra)."""
        import mcp

        return mcp.Client(self.server if self.server is not None else self.url, **kwargs)


@dataclass(frozen=True)
class AgentTask:
    run_id: str
    incident: dict[str, Any]  # agent-visible manifest fields only (id, title, severity, t0)
    alert: dict[str, Any] | None  # the page, if it has fired by the start of the run
    started_at: str  # simulated time the run starts, ISO 8601
    limits: Limits = field(default_factory=Limits)
    seed: int = 0
    instructions: str = ""  # the server's instructions, for adapters that want a prompt

    def message(self) -> str:
        return alert_message(self)


def alert_message(task: AgentTask) -> str:
    """The default first message an agent gets: the page, as an on-call engineer sees it."""
    title = task.incident.get("title", "Incident")
    severity = task.incident.get("severity", "")
    lines = [f"You are on call. Incident: {title} (severity {severity})."]
    a = task.alert
    if a:
        lines.append(
            f"Alert {a.get('name')} fired at {a.get('timestamp')} on {a.get('service', '?')}: "
            f"{a.get('summary', '')}"
        )
    else:
        lines.append("No alert has fired yet; check the current alerts.")
    lines.append(
        f"It is now {task.started_at}. Investigate with the observability tools, then call "
        "submit_diagnosis with the root cause, your evidence (cite call_id values) and any "
        "actions you would propose."
    )
    return "\n".join(lines)


@dataclass
class Usage:
    """Token usage for one model turn (or a total). ``cost_usd`` when the agent reports it."""

    model: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float | None = None
    turn: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ModelPrice:
    input_per_mtok: float
    output_per_mtok: float
    cache_read_per_mtok: float = 0.0
    cache_write_per_mtok: float = 0.0


@dataclass(frozen=True)
class Prices:
    """USD per million tokens by model, from the run config's ``pricing`` section:

    ``{"models": {"<model id>": {"input_per_mtok": 3, "output_per_mtok": 15}}}``
    """

    models: dict[str, ModelPrice] = field(default_factory=dict)

    @classmethod
    def from_config(cls, config: dict[str, Any] | None) -> Prices:
        config = config or {}
        unknown = set(config) - {"models"}
        if unknown:
            raise ValueError(f"pricing: unknown keys {sorted(unknown)}")
        models = {}
        for name, spec in (config.get("models") or {}).items():
            try:
                models[name] = ModelPrice(**spec)
            except TypeError as e:
                raise ValueError(f"pricing.models.{name}: {e}") from None
            if any(v < 0 for v in vars(models[name]).values()):
                raise ValueError(f"pricing.models.{name}: prices must be >= 0")
        return cls(models)

    def cost(self, usage: Usage) -> float | None:
        """The reported cost if there is one, else an estimate, else None (unknown model)."""
        if usage.cost_usd is not None:
            return usage.cost_usd
        p = self.models.get(usage.model or "")
        if p is None:
            return None
        # Unrounded: callers sum turns first and round once, so many cheap turns add up.
        return (
            usage.input_tokens * p.input_per_mtok
            + usage.output_tokens * p.output_per_mtok
            + usage.cache_read_tokens * p.cache_read_per_mtok
            + usage.cache_write_tokens * p.cache_write_per_mtok
        ) / 1_000_000


@dataclass
class AgentResult:
    """What an adapter returns when the agent stops on its own.

    status: ``finished`` (the agent says it is done), ``gave_up`` (it stopped without an
    answer) or ``error`` (the agent failed). Timeouts and budgets are set by the runner.
    """

    status: str = "finished"
    final_text: str | None = None
    diagnosis: dict[str, Any] | None = None  # only for agents that can't call the tool
    usage: list[Usage] = field(default_factory=list)
    error: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.status not in STATUSES:
            raise ValueError(f"status must be one of {sorted(STATUSES)}")


class AgentAdapter(abc.ABC):
    """Subclass this to plug an agent into the harness."""

    name: str = "adapter"
    version: str = "0"
    # Optional: a type with ``from_config(dict)``. ``bench run`` then builds the adapter as
    # ``cls(config_type.from_config(agent_settings))``; without it, ``cls(**agent_settings)``.
    config_type: Any = None

    def describe(self) -> dict[str, Any]:
        """Facts for the harness card (IRB-306): model, prompt hash, temperature, tool
        set, limits. Override and extend; never include secrets."""
        return {"name": self.name, "version": self.version, "api": ADAPTER_API_VERSION}

    async def start(self) -> None:
        """Called once before the run."""

    @abc.abstractmethod
    async def investigate(self, task: AgentTask, endpoint: McpEndpoint) -> AgentResult:
        """Run the agent on one incident until it stops. May be cancelled on timeout or
        when a budget runs out; clean up in :meth:`stop`."""

    def usage_so_far(self) -> list[Usage]:
        """Usage of the current run up to now. The runner calls it only when
        :meth:`investigate` returned no result (timeout, budget, exception), so the tokens
        spent before the cut-off still count. Override in adapters that pay per turn."""
        return []

    async def stop(self) -> None:
        """Called once after the run, also after errors and timeouts."""

"""Agent adapters (S3): how the harness drives an agent under test.

:mod:`.base` defines the interface every adapter implements; :mod:`.runner` runs one
adapter against one incident world with a timeout and budgets. Never imported by
``bench serve``.
"""

from .base import (
    ADAPTER_API_VERSION,
    AgentAdapter,
    AgentResult,
    AgentTask,
    Limits,
    McpEndpoint,
    Prices,
    Usage,
    alert_message,
)
from .runner import RunOutcome, run_adapter

__all__ = [
    "ADAPTER_API_VERSION",
    "AgentAdapter",
    "AgentResult",
    "AgentTask",
    "Limits",
    "McpEndpoint",
    "Prices",
    "RunOutcome",
    "Usage",
    "alert_message",
    "run_adapter",
]

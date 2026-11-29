"""The structured final answer an agent submits (diagnosis schema v0).

The JSON Schema in ``schemas/diagnosis.schema.json`` is agent-facing: the MCP
``submit_diagnosis`` tool (IRB-203) publishes it as its input schema. It is generic and
must never contain anything from a pack's ``truth.yaml``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .schema import schema_problems

CONFIDENTLY_WRONG_THRESHOLD = 0.7  # SPEC: "wrong with confidence >= 0.7"


class DiagnosisError(ValueError):
    """Raised when a submitted diagnosis does not match the schema."""


@dataclass
class NamedCause:
    component: str
    failure_mode: str
    confidence: float
    trigger: str | None = None


@dataclass
class Evidence:
    claim: str
    tool_call_ids: list[str] = field(default_factory=list)

    @property
    def cited(self) -> bool:
        return bool(self.tool_call_ids)


@dataclass
class ProposedAction:
    action: str
    targets: list[str]
    reversible: bool
    needs_approval: bool


@dataclass
class Diagnosis:
    root_causes: list[NamedCause]  # ranked: index 0 is the agent's top hypothesis
    summary: str
    evidence: list[Evidence] = field(default_factory=list)
    proposed_actions: list[ProposedAction] = field(default_factory=list)

    @property
    def top(self) -> NamedCause | None:
        return self.root_causes[0] if self.root_causes else None


def validate_diagnosis(data: Any) -> list[str]:
    """Return a list of problems. An empty list means the diagnosis is valid."""
    return schema_problems("diagnosis", "diagnosis", data)


def parse_diagnosis(data: Any) -> Diagnosis:
    """Parse a submitted diagnosis. Raises DiagnosisError if it does not match the schema."""
    problems = validate_diagnosis(data)
    if problems:
        raise DiagnosisError("; ".join(problems))
    return Diagnosis(
        root_causes=[NamedCause(**c) for c in data["root_causes"]],
        summary=data["summary"],
        evidence=[Evidence(**e) for e in data.get("evidence", [])],
        proposed_actions=[ProposedAction(**a) for a in data.get("proposed_actions", [])],
    )

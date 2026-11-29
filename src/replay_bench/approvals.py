"""Scripted approvals for the ``request_approval`` tool (IRB-209).

Nothing is ever executed (invariant 3, ADR 0003). When an agent asks a human to approve an
action, the harness records the request and answers from a script in the run config:

```yaml
approvals:
  default: pending            # pending | approved | denied
  delay_seconds: 0            # simulated time a reply takes (scaled with latency)
  rules:                      # first match wins
    - match: rollback         # case-insensitive substring of the action text
      targets: [checkout-api] # optional: matches if any requested target is listed
      response: approved
      note: "Go ahead, keep the channel posted."
      delay_seconds: 90
```

The script is operator-side, never derived from ``truth.yaml`` (sealed). Write it so its
answers don't hint at the cause: a script that denies exactly the pack's unsafe actions
tells the agent which actions are unsafe. The default (everything ``pending``) is neutral.

Same script and same requests give the same answers (invariant 4).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

RESPONSES = ("pending", "approved", "denied")
_MESSAGES = {
    "pending": "Request sent to the incident commander. No answer yet.",
    "approved": "Approved by the incident commander.",
    "denied": "Denied by the incident commander.",
}
_SCRIPT_KEYS = {"default", "delay_seconds", "rules"}
_RULE_KEYS = {"match", "targets", "response", "note", "delay_seconds"}


@dataclass(frozen=True)
class ApprovalRule:
    response: str
    match: str = ""
    targets: tuple[str, ...] = ()
    note: str | None = None
    delay_seconds: float | None = None

    def matches(self, action: str, targets: list[str]) -> bool:
        if self.match and self.match.lower() not in action.lower():
            return False
        return not self.targets or bool(set(self.targets) & set(targets))


@dataclass(frozen=True)
class Decision:
    status: str
    message: str
    delay_seconds: float
    rule: int | None  # index of the matching rule, None for the default


@dataclass(frozen=True)
class ApprovalScript:
    default: str = "pending"
    delay_seconds: float = 0.0
    rules: tuple[ApprovalRule, ...] = field(default_factory=tuple)

    @classmethod
    def from_config(cls, config: dict[str, Any] | None) -> ApprovalScript:
        """Build from a run config's ``approvals:`` section; unknown keys are errors."""
        config = dict(config or {})
        unknown = set(config) - _SCRIPT_KEYS
        if unknown:
            raise ValueError(f"unknown approvals settings {sorted(unknown)}")
        rules = config.get("rules") or []
        if not isinstance(rules, list):
            raise ValueError("approvals.rules must be a list")  # noqa: TRY004 (one error type for bad config)
        return cls(
            default=_response(config.get("default", "pending"), "approvals.default"),
            delay_seconds=_delay(config.get("delay_seconds", 0), "approvals.delay_seconds"),
            rules=tuple(_rule(r, i) for i, r in enumerate(rules)),
        )

    def decide(self, action: str, targets: list[str]) -> Decision:
        for i, rule in enumerate(self.rules):
            if rule.matches(action, targets):
                delay = self.delay_seconds if rule.delay_seconds is None else rule.delay_seconds
                message = _MESSAGES[rule.response]
                if rule.note:
                    message = f"{message} {rule.note}"
                return Decision(rule.response, message, delay, i)
        return Decision(self.default, _MESSAGES[self.default], self.delay_seconds, None)

    def describe(self) -> dict[str, Any]:
        """JSON form for the transcript's run_start entry (invariant 5)."""
        return {
            "default": self.default,
            "delay_seconds": self.delay_seconds,
            "rules": [_describe_rule(r) for r in self.rules],
        }


def _describe_rule(rule: ApprovalRule) -> dict[str, Any]:
    out: dict[str, Any] = {"response": rule.response}
    if rule.match:
        out["match"] = rule.match
    if rule.targets:
        out["targets"] = list(rule.targets)
    if rule.note is not None:
        out["note"] = rule.note
    if rule.delay_seconds is not None:
        out["delay_seconds"] = rule.delay_seconds
    return out


def _response(value: Any, where: str) -> str:
    if value not in RESPONSES:
        raise ValueError(f"{where} must be one of {list(RESPONSES)}")
    return value


def _delay(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ValueError(f"{where} must be a number >= 0")
    return float(value)


def _rule(raw: Any, i: int) -> ApprovalRule:
    where = f"approvals.rules[{i}]"
    if not isinstance(raw, dict):
        raise ValueError(f"{where} must be a mapping")  # noqa: TRY004
    unknown = set(raw) - _RULE_KEYS
    if unknown:
        raise ValueError(f"{where}: unknown keys {sorted(unknown)}")
    if "response" not in raw:
        raise ValueError(f"{where}: needs 'response'")
    targets = raw.get("targets") or []
    if not isinstance(targets, list) or not all(isinstance(t, str) for t in targets):
        raise ValueError(f"{where}.targets must be a list of component ids")
    match = raw.get("match", "")
    if not isinstance(match, str):
        raise ValueError(f"{where}.match must be a string")  # noqa: TRY004
    if not match and not targets:
        raise ValueError(f"{where}: needs 'match' or 'targets' (use 'default' for a catch-all)")
    note = raw.get("note")
    if note is not None and not isinstance(note, str):
        raise ValueError(f"{where}.note must be a string")
    delay = raw.get("delay_seconds")
    return ApprovalRule(
        response=_response(raw["response"], f"{where}.response"),
        match=match,
        targets=tuple(targets),
        note=note,
        delay_seconds=None if delay is None else _delay(delay, f"{where}.delay_seconds"),
    )

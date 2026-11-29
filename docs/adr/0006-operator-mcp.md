# 0006. An operator MCP server, separate from the agent-facing one

Status: Accepted
Date: 2026-11-28

## Context

ADR 0002 makes MCP the interface for the **agent under test**: a mock world of observability tools. Separately, people operating the bench (developers, consultants running an evaluation, Claude acting as an assistant) want to drive it conversationally: validate packs, seed a lab incident, capture it, start runs and read scorecards. Putting operator tools on the agent-facing server would hand the agent under test tools that can reveal the answer.

## Decision

- Ship two MCP servers with different entry points:
  - **`bench serve --pack <id>`**: agent-facing, mock observability tools, clock-gated, truth-sealed (S2).
  - **`bench mcp`**: the operator server, with tool groups:
    - *packs*: `list_packs`, `validate_pack`, `pack_info`
    - *lab*: `list_scenarios`, `seed_incident`, `lab_status`, `capture_pack`, `reset_lab`
    - *runs* (after S3/S4): `start_run`, `run_status`, `get_scorecard`, `compare_runs`
- **The agent-facing server must not import the operator or lab modules.** A test enforces this at the import level.
- **The operator server never returns raw `truth.yaml`.** Scorecard tools redact truth-derived fields unless the server was started with `--show-truth`, an explicit operator choice that is logged.
- Lab actions that change the stack (`seed_incident`, `reset_lab`) support `dry_run` and report every action they took.

## Consequences

- Claude Desktop or Claude Code can run the whole loop (seed → capture → validate → run → scorecard) for demos and engagements.
- Two servers to maintain, but they share the plain-Python tool logic underneath. Only the MCP layer is duplicated.
- Risk: someone points an agent under test at the operator server by mistake. We mitigate with the truth redaction default, a warning banner in the server's `instructions`, and a harness card field recording which server the agent was connected to.

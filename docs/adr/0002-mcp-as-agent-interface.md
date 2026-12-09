# 0002. MCP is the agent interface

Status: Accepted
Date: 2026-11-28

## Context

Goal 1 in the spec: any agent must run against a pack **with no code changes on the vendor's side**. Commercial AI SRE agents differ in how they're built, but most can now be pointed at tools over the Model Context Protocol. A custom API would require each vendor to write an integration, and most wouldn't.

## Decision

- The harness exposes the incident world as an **MCP server** (Python SDK, `mcp` extra), over stdio and streamable HTTP (`bench serve`).
- Tools: `query_metrics`, `search_logs`, `get_traces`, `list_changes`, `get_topology`, `get_k8s_state`, `search_runbooks`, `search_past_incidents`, `get_current_alerts`, `request_approval` and `submit_diagnosis`. Their names and arguments look like ordinary observability tools, not benchmark tools.
- Agents that can't use MCP get a thin adapter (IRB-301 interface). The baseline Claude agent and HolmesGPT use adapters. The generic MCP-client adapter covers the rest.
- The final answer arrives through `submit_diagnosis`, using the diagnosis schema (`docs/DIAGNOSIS-SPEC.md`).

## Consequences

- To the agent, the harness looks like any other set of observability tools, which keeps the evaluation realistic.
- Every tool is an agent-facing surface. Each one needs a test that it is clock-gated (invariant 2) and leaks no truth (invariant 1).
- We depend on the MCP spec and the Python SDK changing over time. Pin the version, and keep the tools' logic in plain Python so the transport layer stays thin.
- Agents that only work against their vendor's own data platform can't be run without the vendor's cooperation. That's a business problem, not a technical one.

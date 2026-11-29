# Architecture decision records

Short records of decisions that are hard to reverse. Add one with the next number, using the template below. Never rewrite an accepted ADR: supersede it with a new one and update the old one's status line.

| ADR | Title | Status |
| --- | --- | --- |
| [0001](0001-python-and-duckdb.md) | Python for the harness, Parquet + DuckDB for pack telemetry | Accepted |
| [0002](0002-mcp-as-agent-interface.md) | MCP is the agent interface | Accepted |
| [0003](0003-replay-only-core.md) | The core is replay-only | Accepted |
| [0004](0004-public-pack-telemetry-provenance.md) | Public packs use reconstructed telemetry, labeled with its provenance | Proposed |
| [0005](0005-incident-lab.md) | An incident lab seeds real faults to create captured packs | Accepted |
| [0006](0006-operator-mcp.md) | An operator MCP server, separate from the agent-facing one | Accepted |

## Template

```markdown
# NNNN. Title

Status: Proposed | Accepted | Superseded by NNNN
Date: YYYY-MM-DD

## Context
What forces the decision.

## Decision
What we will do.

## Consequences
What gets easier, what gets harder, what we must watch.
```

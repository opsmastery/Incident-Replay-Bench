# Command reference

The command is `bench`. One page per command. `bench <command> --help` prints the same flags.

| Command | Does | Page |
|---|---|---|
| `bench pack` | Validate, inspect, build and vary incident packs | [pack.md](pack.md) |
| `bench run` | Replay a pack against an agent, k times | [run.md](run.md) |
| `bench score` | Run the deterministic checks on a batch | [score.md](score.md) |
| `bench bundle` | Pack a scored batch so others can re-grade it | [bundle.md](bundle.md) |
| `bench compare` | Line up scored batches, with an HTML report | [compare.md](compare.md) |
| `bench serve` | Serve one pack to an agent over MCP | [serve.md](serve.md) |
| `bench lab` | Seed incidents on a demo app or your stack | [lab.md](lab.md) |
| `bench mcp` | Operator MCP server, never for agents under test | [mcp.md](mcp.md) |
| `bench agents` | List the registered agents | [agents.md](agents.md) |

Setup is in [INSTALL.md](../INSTALL.md), a first run in [QUICKSTART.md](../QUICKSTART.md), and settings in the [reference](../reference.md). Known gaps are in [limitations](../limitations.md).

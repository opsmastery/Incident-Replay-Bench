# bench serve

Serves one incident pack to an agent over MCP. One server is one run. The simulated clock starts at t0 (plus any offset) and advances with each tool call. It never shows truth.

```bash
bench serve --pack example-checkout-latency                       # stdio, for an MCP client
bench serve --pack example-checkout-latency --transport http --port 8765
```

| Flag | Default | Meaning |
|---|---|---|
| `--pack` | required | Pack directory or id |
| `--transport` | `stdio` | `stdio` or `http` |
| `--host`, `--port` | loopback | HTTP bind. A non-loopback host prints a warning. |
| `--start-offset` | pack's | Minutes after t0 to start the clock |
| `--config` | none | Run config YAML (latency, approvals). See [RUN-CONFIG.md](../RUN-CONFIG.md). |
| `--no-latency` | off | Tool calls do not advance the clock |
| `--transcript FILE` | none | Write the transcript (JSONL) to this new file |

The tools an agent sees are listed in [AGENT-TOOLS.md](../AGENT-TOOLS.md). Status goes to standard error so standard output stays protocol-clean. Use `bench run` for scored batches. Use `bench serve` to try a pack by hand, for example from Claude Desktop.

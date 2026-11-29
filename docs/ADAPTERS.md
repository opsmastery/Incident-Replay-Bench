# Agent adapters

An **adapter** connects one agent under test to the harness. The interface lives in `src/replay_bench/adapters/` (API version `0`). `bench run` (IRB-305) builds a fresh incident world, MCP server and transcript per run and drives the adapter through `run_adapter()`. Concrete adapters arrive with IRB-302 (baseline Claude agent), IRB-303 (HolmesGPT) and IRB-304 (generic MCP client).

## The interface

```python
from replay_bench.adapters import AgentAdapter, AgentResult, Usage


class MyAgent(AgentAdapter):
    name, version = "my-agent", "1.2.0"

    def describe(self):  # facts for the harness card; never secrets
        return {**super().describe(), "model": "...", "temperature": 0}

    async def start(self): ...  # optional: spawn a process, open a session

    async def investigate(self, task, endpoint):
        async with endpoint.client() as tools:  # an mcp.Client
            ...  # task.message() is the page
            await tools.call_tool("submit_diagnosis", {...})
        return AgentResult(
            final_text="...", usage=[Usage(model="...", input_tokens=..., output_tokens=...)]
        )

    async def stop(self): ...  # optional: always called, also after timeouts and errors
```

| Type | Fields |
|---|---|
| `AgentTask` | `run_id`, `incident` (agent-visible manifest fields only: id, title, severity, t0), `alert` (the page if it has fired by the start, else `None`), `started_at` (simulated, ISO 8601), `limits`, `seed`, `instructions`; `message()` renders the default first message |
| `McpEndpoint` | exactly one of `url` (Streamable HTTP, for agents in another process) or `server` (in process); `client()` returns an `mcp.Client` |
| `AgentResult` | `status` (`finished`, `gave_up`, `error`), `final_text`, `diagnosis` (only for agents that can't call `submit_diagnosis`), `usage` (one `Usage` per model turn), `error`, `meta` |
| `Usage` | `model`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens`, `cost_usd` (if the agent reports it), `turn` |

Nothing in the task comes from `truth.yaml`.

## Limits and budgets

| Limit | Default | Kind |
|---|---|---|
| `wall_seconds` | 900 | real time; a safety net, not part of any score |
| `max_tool_calls` | 100 | deterministic |
| `max_sim_minutes` | none | deterministic: simulated time since the run started |

When a deterministic budget runs out, the world refuses every tool except `submit_diagnosis`, so the agent can still answer. An agent that makes 3 more refused calls is stopped. A timeout cancels `investigate`; `stop` still runs.

## How a run ends

`run_adapter()` returns a `RunOutcome` and ends the transcript with one of these reasons:

| Reason | When |
|---|---|
| `diagnosis_submitted` | the agent called `submit_diagnosis`, or returned a valid `diagnosis` that the runner submitted on its behalf (a transcript note says so; `diagnosis_source` is `adapter`) |
| `timeout` | `wall_seconds` passed |
| `budget_exhausted` | a budget ran out and no diagnosis followed |
| `agent_error` | the adapter raised, or returned `status: error` |
| `stopped` | the agent finished or gave up without a diagnosis |

## Usage and cost

Adapters report usage; the server never sees tokens. Each turn becomes a `usage` transcript entry. Cost is the adapter's `cost_usd` if given, else an estimate from the run config's prices (USD per million tokens):

```yaml
pricing:
  models:
    claude-opus-5-5: {input_per_mtok: 0, output_per_mtok: 0, cache_read_per_mtok: 0}  # fill in current prices
```

Prices are never hard-coded: a stale price would make the cost score wrong. A turn with an unknown model makes the run's cost `null` rather than a guess. `bench run` reads `limits:` and `pricing:` from the run config (IRB-305).

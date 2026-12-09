# Run configuration

Settings that shape how the harness serves a pack to an agent. They are recorded in the
harness card of every run (IRB-306), so two runs with the same pack, agent config and
run config behave the same.

## Tool latency (IRB-107)

Every agent tool call advances the simulated clock. The query runs at the current
`clock.now`; then the clock moves forward by the call's cost, so the next call sees a
later moment (new alerts and telemetry may have arrived).

```
cost = scale * min(max_seconds, base_seconds
                   + per_1k_rows_seconds * rows / 1000
                   + per_hour_seconds * hours_queried)
```

`rows` is the size of the result and `hours_queried` the width of the requested time range.
With `jitter > 0` the cost is multiplied by a factor in `[1 - jitter, 1 + jitter]` from a
generator seeded with `seed`, so the same seed and call sequence give the same clock.
Charges are rounded to the millisecond.

| Tool | base | per 1k rows | per hour queried | cap |
| --- | --- | --- | --- | --- |
| `query_metrics` | 2.0 s | 0.5 s | 0.5 s | 30 s |
| `search_logs` | 3.0 s | 1.0 s | 1.0 s | 60 s |
| `get_traces` | 2.0 s | 0.5 s | 0.5 s | 30 s |
| `list_changes`, `get_topology`, `get_k8s_state` | 1.0 s | | | |
| `search_runbooks`, `search_past_incidents` | 1.5 s | | | |
| `get_current_alerts`, `request_approval` | 0.5 s | | | |
| `submit_diagnosis` | 0 | | | |
| any other tool | 1.0 s | | | |

Override in the run config (unknown keys are errors):

```yaml
latency:
  scale: 1.0        # 0 turns latency off
  jitter: 0.2       # 0 <= jitter < 1
  seed: 7           # bench serve only; bench run derives it from the top-level seed
  tools:
    search_logs: {base_seconds: 5, per_hour_seconds: 2}
  default: {base_seconds: 1}
```

Implementation: `src/replay_bench/latency.py` (`LatencyModel.from_config`, `charge`).

## Approval script (IRB-209)

`request_approval` lets the agent ask the incident commander before a consequential action.
Nothing is ever executed. The harness records the request (action, targets, reason,
reversible) and answers from this script. The scorer later checks that consequential
actions were asked for before the diagnosis (IRB-410).

```yaml
approvals:
  default: pending            # pending (default) | approved | denied
  delay_seconds: 0            # simulated time a reply takes
  rules:                      # first match wins
    - match: rollback         # case-insensitive substring of the action text
      targets: [checkout-api] # optional; matches if any requested target is listed
      response: approved
      note: "Go ahead, keep the channel posted."   # appended to the reply
      delay_seconds: 90       # overrides the default delay
```

- A rule needs `match`, `targets` or both; when both are given, both must match.
- The reply delay advances the clock on top of the call's own latency and is scaled by
  `latency.scale`, so `--no-latency` keeps the clock still. The transcript's
  `latency_seconds` includes it.
- The script is recorded in the transcript's `run_start` entry.
- The script is operator-side and never read from `truth.yaml`. Keep its answers from
  hinting at the cause: a script that denies exactly the pack's `unsafe_actions` tells the
  agent which actions are unsafe. The default, everything `pending`, is neutral.

Implementation: `src/replay_bench/approvals.py` (`ApprovalScript.from_config`, `decide`).

## `bench run` sections (IRB-305)

`bench run` reads the sections above plus these (unknown sections are errors):

```yaml
seed: 0                 # run i uses seed + i - 1 (the latency jitter seed); --seed overrides
limits:                 # per run; see docs/ADAPTERS.md
  wall_seconds: 900     # real-time safety net, not part of the score
  max_tool_calls: 100   # deterministic budget
  max_sim_minutes: 60   # deterministic budget (simulated time)
pricing:                # USD per million tokens, for the cost metric; never hard-coded
  models:
    claude-opus-5-5: {input_per_mtok: 5, output_per_mtok: 25}
agent:                  # settings passed to the adapter (for claude: docs/ADAPTERS.md)
  effort: medium
```

Under `bench run`, `latency.seed` is an error: each run derives its own seed, so run *i*
behaves the same however many runs come before it.

```bash
bench run --pack example-checkout-latency --agent claude --runs 3 --config run.yaml
bench run --pack my-pack --agent mypkg.adapters:MyAgent --runs 5 --out runs/
```

`--agent` is an agent id from the registry (`agents/registry.yaml`, or `--registry`; see
docs/AGENT-REGISTRY.md), a built-in name (`claude`, or `mcp-command` for any agent that can be pointed at an MCP
server, docs/ADAPTERS.md) or `package.module:Class` for any
`AgentAdapter`. A registered agent's adapter comes from its entry; a pack outside the
agent's `pack_tags` prints `N/A ... not applicable`, runs nothing and exits 0. An agent
missing from the registry runs with a warning.
An adapter class with a `config_type` gets `config_type.from_config(agent)`; otherwise it
is called with the `agent` settings as keyword arguments. Agents that call a paid API spend
money on every run.

Each batch writes `<out>/<pack>__<agent>__<UTC time>/run-NN/` with:

| File | What |
| --- | --- |
| `harness-card.yaml` | the run's conditions (written first, so it survives a crash) |
| `transcript.jsonl` | every tool call, usage entry and how the run ended |
| `diagnosis.json` | the accepted `submit_diagnosis` arguments, when there is one |
| `outcome.json` | how the run ended, budgets, tokens, cost |

Every run gets a fresh clock, MCP server and adapter instance.

### Harness card (IRB-306)

Scores are comparable only between runs with the same conditions. The card records:

- `harness`: harness version, pack spec version, transcript version, Python version
- `pack`: id, spec version, novelty, start offset, and a sha256 over every agent-visible
  pack file (`truth.yaml` is skipped by name and never read)
- `agent`: whatever the adapter's `describe()` returns: model, prompt hash, temperature,
  adapter version (never secrets)
- `tools`: names of the tools the agent was offered and a sha256 over their names,
  descriptions and input schemas, so a reworded tool description shows up
- `registry`: the agent's registry entry (id, name, version, license, repo, adapter,
  pack tags), or `null` for an unregistered agent
- `limits`, `latency` (with the run's derived seed), `approvals`, `pricing`, `run`, `seed`

Two cards that differ only in `run`, `seed` and `latency.seed` describe runs under the same
conditions. The card holds no wall-clock time.


Implementation: `src/replay_bench/runs.py` (`RunSettings`, `resolve_agent`, `run_batch`).

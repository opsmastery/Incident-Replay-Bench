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
| `list_changes`, `get_topology` | 1.0 s | | | |
| `search_runbooks`, `search_past_incidents` | 1.5 s | | | |
| `get_current_alerts`, `request_approval` | 0.5 s | | | |
| `submit_diagnosis` | 0 | | | |
| any other tool | 1.0 s | | | |

Override in the run config (unknown keys are errors):

```yaml
latency:
  scale: 1.0        # 0 turns latency off
  jitter: 0.2       # 0 <= jitter < 1
  seed: 7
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

# Telemetry scenarios

A telemetry scenario is a YAML file that describes an incident's systems and timeline;
`bench pack generate` turns it into a pack's `telemetry/` folder (metrics, logs, traces,
events) with a fixed seed. It's how packs get **reconstructed** telemetry (ADR 0004): a
postmortem says what happened, and the scenario re-creates what the dashboards would have
shown.

```bash
bench pack generate examples/scenarios/checkout-pool-exhaustion.yaml --out packs/my-pack
```

- The same scenario and seed write byte-identical files. `--seed N` overrides the file's seed.
- It writes only `telemetry/`. It never writes `truth.yaml`: for a pack from a real incident
  the truth comes from the postmortem, and a human reviews it (CLAUDE.md invariant 7).
- If the pack has a `manifest.yaml`, its window (`t0`, `telemetry_window_before_minutes`,
  `duration_minutes`) must match the scenario's, or nothing is written. Then the pack is
  validated.
- Existing telemetry files are only replaced with `--force`.
- **Keep the scenario outside the pack.** It names the cause, and everything in a pack
  except `truth.yaml` is agent-visible. The command refuses a scenario inside the pack.

Schema: `src/replay_bench/schemas/telemetry-scenario.schema.json`. Worked example:
[`examples/scenarios/checkout-pool-exhaustion.yaml`](../examples/scenarios/checkout-pool-exhaustion.yaml),
the story of `packs/example-checkout-latency`.

## Format

```yaml
spec_version: "0"
seed: 7
t0: "2025-07-14T15:42:00Z"           # when the page fired; absolute, with a zone
window: {before_minutes: 360, after_minutes: 120, step: 1m}
noise: 0.05                           # relative jitter on latency (default 0.05)
traffic: {peak_hour: 15.5, amplitude: 0.9, width_hours: 1.7}   # optional daily curve
services: [...]
effects: [...]
background_logs: [...]
logs: [...]
events: [...]
alerts: [...]
```

Times are ISO 8601 with a zone, or an offset from `t0`: `-22m`, `+28m`, `0m`, `+1.5h`.
Durations are `30s`, `5m`, `1h`.

### Services

| Field | Default | Meaning |
| --- | --- | --- |
| `name` | | Service id; match `topology.json` |
| `rps` | 0 | Requests per second. Above 0, the service gets `http_server_requests_total{code}` and the `http_server_request_duration_seconds` histogram |
| `latency_ms` | 50 | Its own latency, excluding the services it calls |
| `error_ratio` | 0.001 | Its own share of failing requests |
| `cpu` | 0.2 | `process_cpu_utilization`; `null` for none |
| `calls` | `[]` | Services it calls. Latency adds up along calls, and errors propagate upward. Cycles are refused |
| `traces_per_step` | 0 | Traces started here per step; spans follow `calls` |
| `operation`, `span_kind` | | Span name and kind |
| `gauges` | `[]` | Extra gauges: `metric`, `baseline`, optional `noise`, `integer`, `labels` |

### Effects

An effect changes one service's telemetry for a while. The fault, each red herring and the
mitigation are all effects: the generator doesn't know which one is the cause, so the same
file format serves every story. `note` is for the author and is never written out.

| Field | Meaning |
| --- | --- |
| `service`, `at`, `until` | Where and when. No `until`: to the end of the window |
| `ramp`, `recover` | Strength rises linearly from 0 to 1 over `ramp` after `at`, and falls to 0 over `recover` after `until` |
| `latency_x` | Multiplies the service's own latency at full strength |
| `error_ratio` | Added to its own error ratio at full strength |
| `cpu` | Added to CPU at full strength |
| `traffic_x` | Multiplies its traffic at full strength |
| `gauges` | `{metric: amount}` added at full strength (the gauge must be declared on the service) |
| `set` | `{metric: value}` replaces a gauge exactly from `at` to `until`, ignoring ramp and recovery: a config value such as a pool size |
| `span_error` | Status message on the service's failing spans |
| `logs` | Lines emitted every `every` while the effect is on, each with probability equal to its strength (and at least `min_strength`, default 0.1) |

### Logs, events and alerts

- `background_logs`: routine lines every `every`, for one service or `"*"` (all).
- `logs`: one-off lines at a time, optionally `repeat`ed `every` apart: deploy messages,
  config reloads.
- `events`: entries for `telemetry/events.json` (`source`: kubernetes, alarm, trap, other).
- `alerts`: become `alarm` events, `<name> firing` at `at` and `<name> resolved` at
  `resolved`.

## Writing a reconstruction from a postmortem

1. Put every timestamp from the postmortem's timeline into the scenario: the trigger, the
   page, the mitigation. Don't add causes the postmortem doesn't support (ADR 0004).
2. Give each service a plausible baseline, and model the failure as effects on the services
   the postmortem names.
3. Add red herrings from things that happened around the same time, or that responders
   say they chased, as effects with their own logs and events.
4. Generate, then check the story through the agent's tools, as in
   [PACK-AUTHORING.md](PACK-AUTHORING.md) section 4. At `t0` the symptom must be visible, the
   cause findable, and each herring possible to rule out.
5. Run `bench pack validate`, and read every leak finding.

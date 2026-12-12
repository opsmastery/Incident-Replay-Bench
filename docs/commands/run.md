# bench run

Replays one pack against one agent, k times. Every run gets a fresh clock, server and transcript. Run `i` uses seed `seed + i - 1`. Results go to `<out>/<batch>/run-NN/`.

```bash
bench run --pack example-checkout-latency --agent mcp-command --config examples/scripted-run.yaml --runs 3
```

| Flag | Default | Meaning |
|---|---|---|
| `--pack` | required | Pack directory, or an id under `packs/` |
| `--agent` | required | An agent id from the registry, `claude`, or `package.module:AdapterClass` |
| `--registry` | `agents/registry.yaml` | Agent registry YAML |
| `--runs` | 3 | Number of runs |
| `--seed` | config, or 0 | Seed of run 1 |
| `--config` | none | Run config YAML: latency, approvals, limits, pricing, agent. See [RUN-CONFIG.md](../RUN-CONFIG.md). |
| `--out` | `runs/` | Folder for results |
| `--no-latency` | off | Tool calls do not advance the clock |
| `--start-offset` | pack's | Minutes after t0 to start |

Agents that call a paid API (`claude`, `claude-code`, `openhands`) spend money on every run. Set `limits:` in the run config to cap tool calls, simulated minutes and spend. The free scripted agent, K8sGPT and the open-source SRE agents with a local model cost nothing in API fees. Each run folder holds `harness-card.yaml`, `transcript.jsonl`, `diagnosis.json` and `outcome.json`. Adapters are in [ADAPTERS.md](../ADAPTERS.md). Exit code 1 when a run fails to start.

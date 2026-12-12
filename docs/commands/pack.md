# bench pack

Work with incident packs. A pack freezes one incident: telemetry, topology, changes, the alert, runbooks, past incidents, and a sealed `truth.yaml`. The format is in [PACK-SPEC.md](../PACK-SPEC.md) and the how-to in [PACK-AUTHORING.md](../PACK-AUTHORING.md).

| Subcommand | Does |
|---|---|
| `validate PATH` | Check a pack against the spec, with a leak scan of agent-visible text |
| `info PATH` | Print what an agent may learn about a pack. Never shows truth. |
| `novelty PATH...` | Suggest `seen-before`, `variant` or `novel` from the pack's `incident_history/`. Reads truth: never run it where an agent under test can see the output. `--json` for JSON. |
| `generate SCENARIO --out DIR` | Write telemetry from a seeded telemetry scenario YAML. Same scenario and seed give identical files. `--seed`, `--force`. See [TELEMETRY-SCENARIOS.md](../TELEMETRY-SCENARIOS.md). |
| `capture PATH --config FILE` | Export telemetry, changes and topology from a live Prometheus, Loki, Tempo and Grafana into a pack. Credentials from the environment only. Never overwrites files. See [CAPTURE.md](../CAPTURE.md). |
| `import itbench SCENARIO --out DIR` | Convert one ITBench-Lite scenario into a pack. `--hide-fault-objects` hides the fault injector. See [ITBENCH-IMPORTER-GUIDE.md](../ITBENCH-IMPORTER-GUIDE.md). |
| `gap PATH --out DIR --drop SIGNAL[:SERVICE]` | Copy a pack with a signal taken away (`metrics`, `logs`, `traces`, `events`, or one service's rows). Repeatable. |
| `stale-runbook PATH --out DIR --runbook FILE --herring TEXT` | Copy a pack with a runbook that contradicts the telemetry, and record what it points at as a red herring |
| `scrub PATH --out DIR` | Copy a pack with hosts, IPs, emails and tokens replaced by stable pseudonyms. `--domain`, `--replace`, `--salt-env` (default `IRB_SCRUB_SALT`). See [SCRUB.md](../SCRUB.md). |
| `canary PATH` | Add a training-data canary (a sentence plus a GUID) to `manifest.yaml` and `truth.yaml`. `--guid`. |

Variant, scrub and canary commands write to a new folder and never modify the source. Exit code 1 on any error, including a pack that fails validation.

```bash
bench pack validate packs/example-checkout-latency
bench pack gap packs/example-checkout-latency --out packs.local/checkout-no-traces --drop traces
```

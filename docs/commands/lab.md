# bench lab

The incident lab seeds real faults on the OpenTelemetry Demo or on your own stack, then captures them as packs. It acts on infrastructure, so every subcommand plans by default and only acts with `--execute`. Design and safety boundaries are in [ADR 0005](../adr/0005-incident-lab.md), setup in [LAB-GUIDE.md](../LAB-GUIDE.md), scenarios in [LAB-SCENARIOS.md](../LAB-SCENARIOS.md).

| Subcommand | Does |
|---|---|
| `scenario validate` / `scenario render` | Check scenario files, or write the manifest, alert, changes and truth for one seeding |
| `up --config FILE` | Start the OpenTelemetry Demo and its Grafana stack (the config's `stack:` section) |
| `down --config FILE` | Stop the demo and its bundled stack. `--volumes` also deletes the bundled stack's data. |
| `inject SCENARIO --config FILE` | Inject a scenario's fault, or one decoy with `--decoy N`. Changes are written as Grafana annotations. |
| `seed SCENARIO` | Check the symptom is absent, wait the baseline, inject, poll until the symptom holds, capture, validate, then undo everything. `--keep` leaves the fault in. |
| `undo --config FILE --from-record FILE` | Undo the completed actions in a run record |

Flags that matter: `--execute` (act instead of plan), `--record FILE` (append every action to a JSONL run record), `--capture-config`, `--out`, `--poll-seconds`. Only containers in the configured Compose project are touched. Never point the lab at a system you do not own.

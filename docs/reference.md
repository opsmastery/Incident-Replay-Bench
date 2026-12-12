# Configuration reference

## Run config

One YAML file, passed with `--config`, shapes how a pack is served and what is recorded: latency, approvals, limits, pricing, agent settings and seed. Every field is in [RUN-CONFIG.md](RUN-CONFIG.md). The run's settings are written into each run's harness card.

## Environment variables

| Variable | Used by | Meaning |
|---|---|---|
| `PROMETHEUS_TOKEN`, `LOKI_TOKEN`, `TEMPO_TOKEN`, `GRAFANA_TOKEN` | `bench pack capture`, `bench lab seed` | Bearer tokens for the stack you capture from |
| `LOKI_ORG_ID`, `TEMPO_ORG_ID` | same | Tenant ids |
| `IRB_SCRUB_SALT` (or the name in `--salt-env`) | `bench pack scrub` | Secret salt for pseudonyms. Keep it private: with it, pseudonyms can be reversed by guessing. |
| An API key named in the run config (`api_key_env`, `token_env`) | `claude`, `claude-code`, `openhands`, `--judge live` | Credentials for the paid model API |

Credentials come from the environment only, never from flags or files in a pack. Capture config can add non-secret headers but rejects credential headers.

## Files

| File | What |
|---|---|
| `manifest.yaml`, `truth.yaml` and the `telemetry/`, `events`, `topology`, `changes`, `runbooks`, `incident_history` folders | A pack ([PACK-SPEC.md](PACK-SPEC.md)). `truth.yaml` is sealed: only the scorer opens it. |
| `agents/registry.yaml` | Registered agents and the pack tags they support |
| `runs/<batch>/run-NN/` | `harness-card.yaml`, `transcript.jsonl`, `diagnosis.json`, `outcome.json` |
| `runs/<batch>/checks.json` | What `bench score` measured ([CHECKS.md](CHECKS.md)) |
| `<batch>.bundle.tar.gz` | What `bench bundle` writes |
| `packs.local/` | Your private packs. Not part of the repo. |

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success |
| 1 | An error: invalid pack, a run that failed to start, a failed check or a bad flag. The message goes to standard error. |

## Defaults worth knowing

3 runs per batch. Seed 0. Tool calls advance the simulated clock by a per-tool cost ([RUN-CONFIG.md](RUN-CONFIG.md)). The LLM judge is off. Lab commands plan unless `--execute` is set.

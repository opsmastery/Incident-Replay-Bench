# Operator MCP server (`bench mcp`)

`bench mcp` is the **operator** server (ADR 0006). People running the bench use it to drive packs and the incident lab from Claude Desktop, Claude Code or any other MCP client. It is a separate process from `bench serve`, the agent-facing server.

> **Never connect an agent under test to `bench mcp`.** It can seed incidents and see harness-only metadata. The server says so in its `instructions`.

## Start it

```bash
uv pip install -e ".[mcp,telemetry]"
bench mcp                                   # packs/ and lab/scenarios/, pack tools only
bench mcp --lab-config lab.yaml --capture-config capture.yaml   # plus lab tools
```

| Flag | Default | Meaning |
|---|---|---|
| `--packs-dir` | `packs` | where packs live; pack ids resolve only inside it |
| `--scenarios-dir` | `lab/scenarios` | seed scenarios (docs/LAB-SCENARIOS.md) |
| `--runs-dir` | `runs/lab` | run records written by `seed_incident` |
| `--lab-config` | none | lab config (docs/LAB-SCENARIOS.md); enables `seed_incident`, `lab_status`, `reset_lab` |
| `--capture-config` | none | capture config (docs/CAPTURE.md); enables `capture_pack` |
| `--show-truth` | off | return truth-derived details (see below); a warning is printed |
| `--bench-runs-dir` | `runs` | where `start_run` writes batches and `get_scorecard` reads them |
| `--run-config` | none | run config for `start_run` (docs/RUN-CONFIG.md): limits, latency, prices, agent settings |
| `--registry` | `agents/registry.yaml` if present | agent registry (docs/AGENT-REGISTRY.md) |

Claude Desktop config entry:

```json
{"mcpServers": {"irb-operator": {"command": "/path/to/.venv/bin/bench",
  "args": ["mcp", "--lab-config", "/path/to/lab.yaml"],
  "cwd": "/path/to/incident-replay-bench"}}}
```

Credentials (`GRAFANA_TOKEN`, `PROMETHEUS_TOKEN`, ...) come from the environment only.

## Tools

| Tool | Changes the stack? | Returns |
|---|---|---|
| `list_packs` | no | id, title, severity, difficulty, novelty, source, provenance, review |
| `validate_pack(pack_id)` | no | problems and leak-scanner findings (location, rule, agent-visible text) |
| `pack_info(pack_id)` | no | manifest (no canary or allowlist), services, telemetry files, runbooks, past-incident count |
| `list_scenarios` | no | id, severity, symptom, decoy count; the fault is hidden |
| `seed_incident(scenario_id, dry_run=true, include_decoys=true)` | **yes** unless `dry_run` | every action, the fault time and the run record name |
| `lab_status` | no | containers of the configured Compose project, flag defaults, run records |
| `capture_pack(scenario_id, fault_at, alert_at, pack_id)` | no (writes a new pack folder) | counts, files written, validation result |
| `reset_lab(record, dry_run=true)` | **yes** unless `dry_run` | the undo actions, newest first |
| `start_run(pack_id, agent, runs=1, seed=null, dry_run=true)` | no, but **spends money** with a paid agent unless `dry_run` | the plan (seeds, registered?), or a job id; `not_applicable` when the registry says the agent doesn't cover the pack |
| `run_status(job_id=null)` | no | one job or all: state (`running`, `done`, `failed`), runs done, runs with a diagnosis, batch folder, error |
| `get_scorecard(batch)` | no (writes `checks.json`) | `bench score` for the batch: every deterministic check, per run and summarised |
| `compare_runs(batches)` | no (writes `checks.json`) | one row per batch: reliability, pass^k, minutes to hypothesis, confidently-wrong rate, first before the humans, cost per correct, unsafe proposals, herring chasing, answers before evidence; correct rates per agent and pack novelty (`by_novelty`); `same_pack` |

`seed_incident` v0 applies the scenario's earlier decoys, the fault, then the later decoys back to back. The baseline wait, decoy timing and manifestation check arrive with IRB-605. A typical loop:

1. `seed_incident(id)` to see the plan, then `seed_incident(id, dry_run=false)`.
2. Wait for the alert; note its time.
3. `capture_pack(id, fault_at, alert_at, "lab-<id>-1")`.
4. `reset_lab(record, dry_run=false)`.

`start_run` runs the batch in a background thread of the server, exactly as `bench run`
would (same layout under `--bench-runs-dir`); jobs are listed by `run_status` until the
server stops. A typical loop: `start_run(pack, agent)` to check the plan,
`start_run(..., dry_run=false)`, `run_status(job)` until `done`, then `get_scorecard(batch)`
or `compare_runs([...])` across agents on the same pack.

## What stays hidden

The server never returns raw `truth.yaml`. Without `--show-truth` it also hides:

- truth validation messages (the location is kept, the message replaced);
- the leak scanner's `detail` (which truth phrase matched);
- scenario faults and descriptions in `list_scenarios`;
- the `truth_summary` (root-cause components and failure modes, unsafe actions) in `pack_info`;
- score fields that quote truth text in `get_scorecard`: an unsafe action as truth phrases
  it, a red herring's identifiers, the humans' timestamp. Verdicts (correct, which
  `root_causes[i]` matched, counts, minutes) stay: they are the score.

Pack and record names must be plain kebab-case ids or file names; paths are refused.

`tests/test_separation.py` enforces the split: the agent-facing server's import graph and the live `bench serve` process contain no operator, lab, scenario, leak-scanner or scoring module, and every operator tool's output is checked for raw `truth.yaml` (both modes) and truth-only text (default mode).

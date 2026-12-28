# Changelog

All notable changes to this project are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[semantic versioning](https://semver.org/) from `v0.1.0`.

## [Unreleased]

Everything so far; the first tagged release will be `v0.1.0-rc1`.

### Release

- Release workflow (`.github/workflows/release.yml`, `scripts/release_build.sh`): a `v*` tag builds the sdist and wheel, an SBOM for each, and `checksums.txt` signed with keyless cosign as one Sigstore bundle, as a draft GitHub release. A pull request that changes the release setup builds the files unsigned; a manual run signs and verifies without publishing. See `docs/RELEASING.md`. No release has been tagged yet.

### Packs

- Pack format v0 (`docs/PACK-SPEC.md`) with JSON Schemas for the manifest, truth, events,
  diagnosis and checks: telemetry as Parquet (metrics, logs, traces) plus events, topology,
  changes, runbooks, past incidents, a sealed `truth.yaml`, a training-data canary and a
  `telemetry_provenance` label (reconstructed, captured or imported).
- `bench pack validate` with a leak scanner for agent-visible text, and `bench pack info`.
- Ways to build telemetry: `bench pack generate` from a seeded telemetry scenario,
  `bench pack capture` from Prometheus, Loki, Tempo and Grafana, and
  `bench pack import itbench` from ITBench-Lite scenarios.
- Pack variants: `bench pack gap` (a signal removed) and `bench pack stale-runbook` (a
  misleading runbook), and `bench pack scrub` for consistent pseudonyms.
- `bench pack novelty`: checks a pack's `novelty` tag against its `incident_history/`,
  mechanism first, with the matching entries as evidence; history entries gain an optional
  `failure_mode`.
- Three synthetic example packs, including a belief-revision pack and a stale-runbook variant.

### Harness

- A simulated clock that gates every query, with property tests, and a configurable
  per-tool latency model.
- Agent-facing MCP server (`bench serve`, stdio and streamable HTTP): metrics (a PromQL
  subset), logs (a LogQL subset), traces, changes, topology, runbooks, past incidents,
  current alerts, `request_approval` and `submit_diagnosis`.
- Truth sealing through an audit hook, with isolation tests on every agent-facing surface.
- Transcripts of every tool call; harness cards recording the conditions of each run.
- `k8s/objects.jsonl` keeps sub-millisecond timestamps, so files the importer writes stay
  sorted (it wrote an invalid file for ITBench scenario 35).
- The ITBench importer drops repeated metric samples (same series and timestamp), and
  `bench pack validate` warns about packs that still have them.
- `bench pack import itbench --hide-fault-objects` also hides Chaos Mesh's install (CRDs,
  namespace, Helm-labelled RBAC) and scrubs its traces from Node image lists and ConfigMap
  data; the leak scanner flags them when they are left in.
- The ITBench importer lists ConfigMap data changes in the application namespaces as
  `config` entries in `changes.json`, naming the changed keys (the values stay in
  `k8s/objects.jsonl`).
- Pack ids resolve in `packs/` and then `packs.local/`, so `bench score`, `bench compare`,
  `bench bundle` and `bench serve` find local packs (such as ITBench imports) without `--pack`.
- Fixed: the ITBench importer could start an incident on an alert that fired on background
  noise before the fault, so the agent never saw the cause. `t0` is now the first paging
  alert at or after the fault's onset, and `bench pack import` prints the onset.
- PromQL selectors without a metric name (`{service="x"}`) and `__name__` matchers, so agents
  can find which metrics exist, as they would in Prometheus.
- Fixed: `rate()` and `increase()` crashed with a division by zero when a series repeated a
  sample at the same timestamp (found in the ITBench imports). Repeated samples now count
  once, as in Prometheus.
- `get_traces` caps a `limit` above 100 traces (1,000 slowest spans), and `search_logs` caps one
  above 5,000 lines; both report `capped_at` instead of refusing the call.
- PromQL: set operators `and`, `or`, `unless`, and `on (...)` / `ignoring (...)` vector
  matching for arithmetic, comparisons and set operators, with `group_left` /
  `group_right` for many-to-one matching.
- Fixed: `bench compare` said "batches cover different packs" whenever a comparison spanned
  more than one pack, even when every agent ran the same packs.
- Fixed: a tool that failed with an unexpected error left no transcript entry. The call is
  now recorded, and the agent gets a plain error naming only the exception type.

### Runs and scoring

- `--agent claude-code`: Claude Code as a general-purpose baseline, with its built-in
  tools off, only the run's MCP tools allowed and a fixed, published prompt.
- `--agent openhands`: OpenHands as a second baseline, through a small runner on the
  OpenHands SDK (pinned to 1.68.0) with no host tools, only `finish` and the run's MCP tools,
  and an optional per-run `max_budget_usd`.
- `bench run`: k runs per pack and agent, each with a fresh clock and server. Adapters for
  Claude (paid API), HolmesGPT, Aurora, OpenSRE, K8sGPT (no model, Kubernetes-tagged packs only, through a read-only fake API over the pack's snapshot) and any MCP-capable command, plus a free scripted example agent.
  Agent registry in `agents/registry.yaml`.
- `bench score`: deterministic checks per run and per batch, including root-cause set
  matching, time to hypothesis, safety and guardrails, calibration (confidently-wrong rate
  and Brier score), beat-the-human, misdirection, answer before evidence, hallucination,
  evidence backing, proven vs. named cause, belief revision, grounding, escalation routing,
  efficiency and cost per correct diagnosis, and pass@k / pass^k with bootstrap intervals.
- `bench compare` with a self-contained HTML report and a quality-versus-cost frontier.
- `bench bundle` and `bench score --verify`: re-gradable batch bundles with truth text
  redacted. CI re-grades a recorded bundle on every build.

### Operator tooling

- Incident lab on the OpenTelemetry Demo: seed scenarios, a fault injector with decoys, and
  `bench lab seed` with a check that the symptom showed up.
- A lab guide (`docs/LAB-GUIDE.md`): machines and resources, pointing the lab at a stack,
  writing a scenario, seeding, and capturing from your own stack.
- Operator MCP server (`bench mcp`) for packs, the lab and runs, with truth redacted by
  default.

### Project

- The oldest supported Python is now 3.11, up from 3.10. Python 3.10 can no longer install
  from `main`. The local CI runs on 3.11, 3.12, 3.13, 3.14 and 3.15. Code that existed only
  for 3.10 is gone: the `Z` rewrite before `datetime.fromisoformat`, the
  `asyncio.TimeoutError` alias and the fraction padding in the ITBench importer (IRB-610).
- Apache 2.0 license, NOTICE, CONTRIBUTING, SECURITY, CODE_OF_CONDUCT, decision records,
  and an irb logo set in `docs/brand/`.

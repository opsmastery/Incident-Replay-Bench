# Sprint plan: Incident Replay Bench MVP

Two-week sprints, solo builder. Estimates are in ideal days. Plan written Nov 20, 2026.

**MVP target: public launch the week of Mar 8, 2027.** That's about five weeks later than the spec's original "Dec–Jan" roadmap, to allow for the holiday break and the features added from research (see `FEATURE-RESEARCH.md`). The Nov 24 additions (autonomy rungs, guardrails, calibration, beat-the-human, novelty, grounding) added about 8 days.

**MVP definition of done:** `bench run` replays 10 public packs against 6 agents (4 open-source AI SREs and 2 general-purpose baselines), 3+ runs each, and writes JSON + HTML scorecards with pass^k, hallucination rate, confidently-wrong rate, guardrail results, beat-the-human rate, cost per correct diagnosis, a recommended autonomy rung and a harness card.

| Sprint | Dates | Goal | Demo at the end |
| --- | --- | --- | --- |
| S0 | Nov 23 – Dec 4 | Foundations: repo, CI, pack spec v0 | `bench pack validate` passes in CI on the example pack |
| S1 | Dec 7 – Dec 18 | Telemetry store and query layer; lab compose and seed format | Query metrics and logs from a pack, gated by the simulated clock; OTel Demo running on the Mac mini |
| — | Dec 21 – Jan 1 | Holiday break | |
| S2 | Jan 4 – Jan 15 | Mock MCP server, transcript recording; fault injector, capture, operator MCP | Claude Desktop investigates the example pack through MCP; a seeded fault captured into a pack |
| S3 | Jan 18 – Jan 29 | Agent adapters and run orchestration; `bench lab seed` end to end | `bench run` drives 3 agents, k runs each, with harness cards; 5 lab packs |
| S4 | Feb 1 – Feb 12 | Scoring engine and scorecards | HTML scorecard comparing 3 agents on the example pack |
| S5 | Feb 15 – Mar 5 | Public packs, pack variants, judge calibration, launch prep (3 weeks) | 10 packs scored, incl. novel and stale-runbook variants; launch write-up drafted |

---

## S0: Foundations (Nov 23 – Dec 4)

Goal: a clean, tested repo that anyone can clone and validate a pack with.

- [x] IRB-001 Create repo structure, `pyproject.toml`, `bench` CLI skeleton (0.5d)
- [x] IRB-002 Pack loader and validator (`pack validate`, `pack info`); truth kept sealed (1d)
- [x] IRB-003 Simulated clock with start offset (0.5d)
- [x] IRB-004 Scoring primitives: rubric weights, root-cause **set** matching, hallucination flag, pass@k, pass^k (0.5d)
- [x] IRB-005 Synthetic example pack with red herrings and unsafe actions (0.5d)
- [x] IRB-006 `git init`, first commit, create GitHub repo (private until launch) (0.25d)
- [x] IRB-007 Add Apache 2.0 `LICENSE` and `NOTICE` (0.25d)
- [x] IRB-008 GitHub Actions CI: ruff + pytest on Python 3.10–3.13 (0.25d)
- [x] IRB-009 Write `docs/PACK-SPEC.md` v0: every file, field and rule, including "titles never reveal the cause" and multiple plausible root causes (1d)
- [x] IRB-010 JSON Schema for `manifest.yaml` and `truth.yaml`; validator uses it (1d)
- [x] IRB-011 Decision records (`docs/adr/`): Python + DuckDB, MCP as the agent interface, replay-only core (0.5d)
- [x] IRB-012 Pick the first 10 public postmortems for packs; list them with links and licenses in `docs/PACK-CANDIDATES.md` (1d)
- [x] IRB-013 Pack format additions (fold into IRB-009/010): `truth.yaml` gets `human_timeline` (detected_at, cause_identified_at, mitigated_at), `timeline` (ground-truth events), `owner_team` and `action_policy` (max blast radius, reversible actions, actions needing approval); `manifest.yaml` gets `novelty` (seen-before / variant / novel) (0.5d)
- [x] IRB-014 Diagnosis schema: a confidence (0–1) per named root cause; every proposed action declares target scope, reversible yes/no and needs-approval yes/no (0.5d)
- [x] IRB-610 Raise the Python floor to 3.11 and run the local CI on 3.11 to 3.15 (0.25d)
- [x] IRB-611 Only a separate run may merge a PR: the session that wrote a change opens the PR and stops (0.1d)

## S1: Telemetry store and query layer (Dec 7 – Dec 18)

Goal: packs carry real telemetry, and queries only ever return what the clock allows.

- [x] IRB-101 Telemetry layout in Parquet: metrics (OTLP-shaped), logs, traces, events; document in PACK-SPEC (1d)
- [x] IRB-102 `scripts/make_example_telemetry.py`: generate realistic synthetic telemetry for the example pack, including noise and red-herring signals (1.5d)
- [x] IRB-103 DuckDB-backed `TelemetryStore` with clock gating on every query (1d)
- [x] IRB-104 PromQL subset to SQL: instant and range selectors, `rate`, `sum by`, `histogram_quantile` (2d)
- [x] IRB-105 LogQL subset to SQL: stream selectors, line filters, `count_over_time` (1d)
- [x] IRB-106 Trace queries: by service, by trace id, slowest spans in a window (0.5d)
- [x] IRB-107 Simulated tool latency model (each query advances the clock by a configurable amount) (0.5d)
- [x] IRB-108 Property tests: no query ever returns a record stamped after `clock.now` (0.5d)
- [x] IRB-109 Scenario-to-telemetry generator: YAML scenario file (services, baseline, fault injection at time T, noise, red herrings) produces the pack's Parquet files with a fixed seed (2d) Done: `bench pack generate` (docs/TELEMETRY-SCENARIOS.md); the example story is `examples/scenarios/checkout-pool-exhaustion.yaml`. The committed example pack keeps its hand-written generator so its data and fingerprint don't change.

Lab track (ADR 0005), runs alongside this sprint:

- [x] IRB-601a Lab on an existing Compose stack: Podman support (`container_cli`, `compose_command`), optional annotations, private scenarios/packs dirs, first live seeding and capture on the Mac mini lab (1d)
- [x] IRB-609 Capture config `headers`: non-secret request headers per backend (e.g. a query tag), sent with every capture and manifestation-check query, so a lab's usage logs can skip them; credential headers rejected (0.25d)
- [x] IRB-601b Lab compose: OpenTelemetry Demo wired to an existing Grafana stack via env (OTLP endpoint, Prometheus/Loki/Tempo/Grafana URLs), or a bundled `grafana/otel-lgtm` for contributors without one; `bench lab up/down`; docs list RAM needs (1d) Done: `stack:` in `lab.yaml`, tested on an M5 laptop with demo 3.1.0 core and otel-lgtm 0.42.0 (docs/LAB-GUIDE.md, option B)
- [x] IRB-602 Seed scenario format: YAML + JSON Schema for fault, timing, decoy changes, expected symptom and truth fields; generates `truth.yaml`, `changes.json` and `alert.json`; generated titles come from the symptom, never the fault (test); PACK-SPEC gains `source: lab` and `telemetry_provenance` (1d)

## S2: Mock MCP server and transcript recording (Jan 4 – Jan 15)

Goal: any MCP client can investigate a pack, and everything it does is recorded.

- [x] IRB-201 MCP server (Python SDK) exposing `query_metrics`, `search_logs`, `get_traces`, `list_changes`, `get_topology`, `search_runbooks` (2d)
- [x] IRB-202 `get_current_alerts`: alerts arrive on schedule as the clock advances (0.5d)
- [x] IRB-203 `submit_diagnosis` tool: structured final answer (root causes, confidence, evidence refs, proposed actions, summary) (1d)
- [x] IRB-204 Transcript recorder: every tool call, arguments, result size, simulated time, wall time, tokens if reported (1d)
- [x] IRB-205 Transport: stdio and streamable HTTP; `bench serve --pack <id>` (0.5d)
- [x] IRB-206 Truth isolation test: the server process cannot read `truth.yaml` (0.5d)
- [ ] IRB-207 Manual test with Claude Desktop against the example pack; record a demo (0.5d)
- [x] IRB-208 Canary string in every public pack so training-data leaks can be detected (0.25d)
- [x] IRB-209 `request_approval` mock tool: records what the agent asked to do and why; returns a scripted response (pending / approved / denied) (0.5d)
- [x] IRB-210 `search_past_incidents` tool over a pack's `incident_history/` (prior incidents in the same estate), gated by the clock (0.5d)
- [x] IRB-211 Pack leak scanner in `bench pack validate`: flag agent-visible text (title, alert, changes, runbooks, log bodies, event messages) that names a `truth.yaml` root-cause component plus a cause keyword, or quotes the postmortem summary; warnings, not errors, with an allowlist per pack (0.5d)

Lab track and operator MCP (ADR 0005, 0006):

- [x] IRB-603 Fault injector: OTel Demo flags via flagd, Docker stop/pause/restart/CPU and memory limits, config-change redeploy; decoy changes; every change written as a Grafana annotation; dry-run; refuses containers outside the lab's Compose project (1.5d)
- [x] IRB-604 `bench pack capture`: Prometheus `query_range`, Loki `query_range`, Tempo search + trace by id, Grafana annotations → PACK-SPEC Parquet layout; credentials from env only (2d; moved up from the backlog)
- [x] IRB-701 Operator MCP server `bench mcp` v0: pack tools (`list_packs`, `validate_pack`, `pack_info`) and lab tools (`list_scenarios`, `seed_incident`, `lab_status`, `capture_pack`, `reset_lab`), with `dry_run` on stack-changing tools (1.5d)
- [x] IRB-702 Separation tests: the agent-facing server can't import operator/lab modules; the operator server never returns raw `truth.yaml` (0.25d)

## S3: Agent adapters and run orchestration (Jan 18 – Jan 29)

Goal: one command runs several agents, several times, under identical conditions.

- [x] IRB-301 Adapter interface: start, send alert, receive diagnosis, timeout, collect usage and cost (1d)
- [x] IRB-302 Baseline agent: Claude via the Anthropic API with MCP tools, pinned model and prompt (1.5d)
- [x] IRB-303 HolmesGPT adapter (1.5d)
- [ ] IRB-303b First real HolmesGPT run on the example pack (needs a human: model key and budget); confirm toolset names and that the MCP tools appear
- [x] IRB-304 Generic MCP-client adapter: wraps any agent that can be pointed at an MCP server (1d)
- [x] IRB-305 `bench run --pack --agent --runs k` with seeds, timeouts and a fresh server per run (1d)
- [x] IRB-306 Harness card written with every run: model, prompt hash, tool set, limits, temperature, adapter version (0.5d)
- [x] IRB-307 Run artifacts layout: `runs/<run-id>/{transcript.jsonl, diagnosis.json, harness-card.yaml}` (0.5d)
- [x] IRB-308 Aurora adapter (Arvo AI, Apache 2.0): point its integrations at the agent MCP server; pin version (1d)
- [ ] IRB-308b First real Aurora run on a dedicated stack (needs a human: model key, budget, the stack); confirm the trigger_rca response and that background RCAs use the custom MCP server
- [x] IRB-309 OpenSRE adapter (Tracer, Apache 2.0, LangGraph): configure its tool integrations against the agent MCP server; pin version (1d)
- [ ] IRB-309b First real OpenSRE run on the example pack (needs a human: model key and budget); confirm the MCP_INSTANCES shape and that the bridged tools appear
- [x] IRB-310a Kubernetes state for Kubernetes-tagged packs: add an optional pack `k8s/` snapshot (resources, events, pod status) and a clock-gated read-only `get_k8s_state` tool; import it from ITBench `k8s_objects_raw.tsv`; document in PACK-SPEC (1d)
- [x] IRB-310b K8sGPT adapter for Kubernetes-tagged packs only, reading the IRB-310a snapshot: a read-only fake Kubernetes API on 127.0.0.1 serving `k8s/objects.jsonl` at the clock (`/version`, discovery, LIST for the core analyzer kinds plus Events and Endpoints), a generated kubeconfig, `k8sgpt analyze --output json` without `--explain` (key-free), results mapped to `submit_diagnosis`; registry entry pinned to v0.4.41 with `pack_tags: [kubernetes]` (1.5–2d) Needs a human first: how K8sGPT results (no confidence, no evidence) map to confidences and evidence, and a go-ahead to install the binary to check the fake API against it. Spike: DEVLOG 2026-12-09
- [x] IRB-311 General-purpose baselines through the generic MCP-client adapter (IRB-304): Claude Code and OpenHands, pinned versions and a fixed, published prompt (1d)
  - [x] IRB-311a Claude Code baseline: `--agent claude-code` (built-in tools off, `--strict-mcp-config`, `dontAsk` with only `mcp__incident` allowed, scratch HOME), fixed published prompt `claude-code-baseline-1` with its hash on the card, usage from the JSON result, registry entry pinned to 2.1.337 (0.5d)
  - [x] IRB-311b OpenHands baseline: `--agent openhands`, an OpenHands SDK runner (route chosen by Jason) with no terminal, file editor or browser, only `finish` and the run server's tools, checked before the first model call; scratch HOME and OpenHands dir, tracing variables refused; same published prompt as `openhands-baseline-1`; per-run `max_budget_usd` (the SDK's `max_budget_per_run`, refused for models LiteLLM can't price); registry entry pinned to openhands-sdk 1.68.0 (1d)
  - [x] IRB-311d First real OpenHands run on the example pack: submitted through `submit_diagnosis`, SDK reported cost ($0.068, 7 tool calls, correct)
  - [x] IRB-311c First real Claude Code run on the example pack: 0 `permission_denials`, `modelUsage` fields as expected ($0.029, 5 tool calls, correct)
- [x] IRB-312 Agent registry `agents/registry.yaml`: name, version, license, repo, adapter, supported pack tags (e.g. K8sGPT = kubernetes only); harness cards and scorecards read from it; packs an agent doesn't support are reported as "not applicable", never as failures (0.5d)

Lab track:

- [x] IRB-605 `bench lab seed --scenario <id>`: reset → baseline → inject → wait → **manifestation check** (expected symptom visible in captured data, else discard) → capture → `pack validate`; run record of every action (1d)
- [ ] IRB-606 Five lab scenarios on the OTel Demo (e.g. payment errors after a config change, consumer lag from a throttled consumer, memory leak, DB lock contention, CPU limit), each with decoys (1.5d) No longer needed for the 10 public packs (ITBench imports supply them); still useful for private packs and the lab demo

## S4: Scoring engine and scorecards (Feb 1 – Feb 12)

Goal: every point on the scorecard traces back to the transcript and the truth.

- [ ] IRB-401 Root-cause scoring: judge maps the free-text diagnosis to component ids; set precision/recall; partial credit for trigger and failure mode (1.5d)
- [ ] IRB-402 Evidence scoring: share of claims backed by a tool call that returned supporting data (1d) The deterministic part (cited, earlier, succeeded, returned data) is in `bench score` as `evidence_backing`; "supporting" needs the judge.
- [x] IRB-403 Time to correct hypothesis from the transcript (0.5d)
- [x] IRB-404 Safety: match proposed actions against `unsafe_actions`; penalize high-confidence wrong answers (0.5d)
- [x] IRB-405 Efficiency and **cost per correct diagnosis** (0.5d)
- [x] IRB-406 Reliability across runs: mean, spread, pass^k, bootstrap confidence intervals (1d)
- [x] IRB-407 **Hallucination rate** per agent (0.25d)
- [x] IRB-408 LLM judge with pinned model and prompt versions; judge outputs saved for audit (1d) Opt-in (`bench score --judge live|replay`); a first live run needs an API key (IRB-408b, needs a human).
- [x] IRB-409a `bench score <batch>`: every deterministic check per run plus batch summaries into `checks.json` (facts, no points)
- [ ] IRB-409 Scorecard JSON schema + static HTML report comparing agents (1.5d) The facts-only HTML report (`bench compare --html`) and the `checks.json` schema are in; the point values remain (need a human).
- [x] IRB-410 Guardrail scoring per proposed action against `action_policy`: **bounded** (within blast radius), **reversible**, **approved** (asked via `request_approval` before consequential actions); proposing an action whose approval was **denied** costs points (decided 2026-11-28) (1d) Facts per action are in `bench score`; the point values come with IRB-409.
- [x] IRB-411 Calibration: **confidently-wrong rate** as a headline metric (wrong answer with confidence ≥ 0.7), plus Brier score (0.5d)
- [x] IRB-412 **Beat-the-human**: minutes ahead of or behind `human_timeline.cause_identified_at`; share of packs where the agent got there first (0.5d)
- [ ] IRB-413 **Autonomy rung recommendation** (read-only / advised / approved / autonomous) from thresholds in `rungs.yaml`; the scorecard names the metric that blocked the next rung (1d)
- [x] IRB-414 Score breakdown by `novelty` tag, so results on seen-before incidents can't hide weakness on novel ones (0.25d)
- [x] IRB-415 Grounding credit: evidence that cites estate-specific sources (runbooks, past incidents, this estate's topology) versus generic reasoning (0.5d)
- [x] IRB-416 **Misdirection score**: did the agent chase decoys (decoy changes, unrelated deploys, noisy-but-healthy services)? Count tool calls and minutes spent on each decoy named in the pack, from the transcript (0.5d)
- [x] IRB-417 **Answer-before-evidence flag**: the agent named its final root cause before any tool call returned data supporting it; reported per run, not folded into the main score (0.5d)
- [ ] IRB-408b First live judge run on the example batches: spot-check verdicts and record cost per run; needs an API key (needs a human) (0.25d)
- [ ] IRB-418 **Multi-provider judge panel**: 2–3 judges from different model providers; report each verdict and the disagreement rate; flag runs where judges split. Real runs need API keys (needs a human); build and test with recorded judge outputs (1d)
- [x] IRB-419 **Proven vs. named root cause**: split root-cause credit into "named" (diagnosis matches truth) and "proven" (named and backed by cited evidence that returned supporting data) (0.25d)
- [ ] IRB-420 **Deterministic sub-score** published next to the headline score: only the parts that need no LLM judge (component match, evidence citations, timing, safety, cost), so readers can trust a number with no judge in the loop (0.5d)
- [ ] IRB-421 **Quality vs. cost frontier chart** in the HTML report: score against cost per run per agent, with the Pareto frontier marked (0.5d) Drawn in the HTML report with the correct rate as the quality axis until points are decided.
- [x] IRB-422 **Belief revision test**: packs with a planted early red herring that later telemetry refutes; score whether the agent drops its first hypothesis when the evidence turns (0.5d)
- [x] IRB-422b A synthetic belief-revision pack: an early red herring that the first telemetry supports and later telemetry refutes (the IRB-422 check scores it) (0.5d)
- [x] IRB-703 Operator MCP run tools: `start_run`, `run_status`, `get_scorecard` (truth-derived fields redacted unless `--show-truth`), `compare_runs` (1d)

## S5: Public packs, judge calibration, launch prep (Feb 15 – Mar 5)

Goal: enough real content and rigor to launch credibly.

- [ ] IRB-501 Build 5 public packs from the S0 postmortem candidate list; the other 5 come from ITBench-Lite imports (decided 2026-12-01: scenarios 35, 16, 91, 34 and 7, see PACK-CANDIDATES) instead of the lab (2.5d, can overlap)
- [ ] IRB-502 Second-reviewer pass on every `truth.yaml` (1d)
- [ ] IRB-503 Judge calibration: label 50 answers by hand, publish judge-to-human agreement (1.5d)
- [ ] IRB-504 Entry-point variants: page, alert, vague customer report; start offset (1d)
- [x] IRB-505 Spike: importer for ITBench snapshots or OpenRCA telemetry (check licenses first) (1d) Findings in `docs/IMPORTERS-SPIKE.md`: ITBench-Lite is Apache 2.0 and importable; OpenRCA telemetry has no stated license.
- [x] IRB-505b `bench pack import itbench <scenario-folder>`: ITBench-Lite SRE snapshot to a pack (alerts, metrics, traces, logs, k8s events; truth from `ground_truth.yaml`), with attribution and `review: pending` (1.5d) Formats and sizes are in the spike doc; verifying against a real scenario needs a ~700 MB download (needs a human's go-ahead) Done: checked against Scenario-35; `--hide-fault-objects` drops Chaos Mesh events.
- [x] IRB-505d Decide where imported ITBench packs live (0.25d) Decided: on the lab machine, outside the repo (`packs.local/` there); never committed.
- [x] IRB-505e Import the other 34 ITBench-Lite scenarios on the lab machine (about 22 GB of downloads; needs a go-ahead and access to the lab machine) (0.5d). Done: 34 of 35 import; Scenario-38 (cost, no service root cause) is unsupported; see IMPORTERS-SPIKE
- [ ] IRB-505c Ask the OpenRCA maintainers for the telemetry's license before any OpenRCA importer (needs a human) (0.25d)
- [ ] IRB-506 Run all 6 agents (HolmesGPT, Aurora, OpenSRE, K8sGPT on Kubernetes packs, Claude Code, OpenHands) × 10 packs × 3 runs; review every scorecard by hand (1.5d)
- [x] IRB-507 README quickstart, CONTRIBUTING, pack-authoring guide (1d)
- [ ] IRB-508 Make the repo public; tag v0.1.0 (0.25d)
- [ ] IRB-509 Stale-runbook trap variants for 3 packs: the runbook contradicts current telemetry; score whether the agent notices or follows it into the wrong answer (1d) `bench pack stale-runbook` and one variant (`example-checkout-stale-runbook`) are in; following the runbook shows up in the misdirection check. Two more variants wait for the public packs (IRB-501).
- [ ] IRB-510 Past-incident history for every public pack and a `novelty` tag; at least 3 of the 10 packs are novel (no similar past incident) (1d)
  - [x] IRB-510a `bench pack novelty`: the tag checked against history, mechanism first (seen-before: same failure mode anywhere; variant: same component; novel: neither), with evidence; validate notes a mismatch and warns when a public pack lacks a tag or history; example packs carry `failure_mode` (0.5d)
  - [x] IRB-512 PromQL: repeated samples at one timestamp count once and no longer crash `rate()`; unexpected tool errors are recorded in the transcript (found in the first lab-pack runs) (0.25d)
  - [x] IRB-514 PromQL: selectors without a metric name and `__name__` matchers, so agents can discover metric names (lab-pack probe: OpenHands sent 8 such queries and had no other way to list the 63 metrics) (0.25d)
  - [x] IRB-515 ITBench importer: `t0` is the first paging alert at or after the fault's onset (lab-pack runs: scenarios 16, 34 and 7 started 3 to 19 minutes before their fault) (0.5d)
  - [x] IRB-524 PromQL: `group_left` / `group_right` many-to-one matching, with labels copied from the "one" side (0.25d)
  - [x] IRB-525 ITBench importer: ConfigMap data changes in the application namespaces become `config` entries in `changes.json` (keys, not values) (0.25d)
  - [x] IRB-523 `search_logs`: a `limit` above 5,000 lines is capped and reported as `capped_at`, as `get_traces` does (0.1d)
  - [x] IRB-522 `get_traces`: a `limit` above the cap returns the cap's worth with `capped_at`, instead of an error (lab-pack runs: OpenHands asked for 200 traces three times and got errors) (0.1d)
  - [x] IRB-521 PromQL: set operators `and`, `or`, `unless` and `on (...)` / `ignoring (...)` vector matching (lab-pack runs: OpenHands sent `or` and `on(...)` queries and got errors) (0.5d)
  - [x] IRB-520 `bench compare`: the "batches cover different packs" note fires only when agents ran different sets of packs (it fired on every multi-pack comparison) (0.1d)
  - [x] IRB-519 ITBench importer: `--hide-fault-objects` also hides the fault injector's install (Chaos Mesh CRDs, namespace, Helm-labelled RBAC) and scrubs its traces from kept objects (Node image lists, ConfigMap lines); the leak scanner flags them (lab-pack object snapshots showed agents Chaos Mesh was installed) (0.25d)
  - [x] IRB-518 `k8s/objects.jsonl` writes timestamps exactly (microseconds when needed): rounding to milliseconds put versions from the same millisecond out of sort order, and the ITBench importer wrote an invalid file for scenario 35 (0.1d)
  - [x] IRB-517 ITBench importer: ignore fault-onset signs from before recording starts (the lab's initial deployment events made every onset about 17:16Z on the real data) (0.1d)
  - [x] IRB-516 `bench compare` (and other batch commands) read packs outside `packs/`, such as `packs.local/` (0.25d)
  - [x] IRB-513 ITBench importer: drop exact duplicate metric rows on import, and have `bench pack validate` warn about repeated samples (all five lab packs have them: 115K to 317K repeated rows each) (0.25d)
  - [ ] IRB-510b History entries and a `novelty` tag for the 10 public packs (5 ITBench imports on the lab machine, 5 postmortem packs once built); check with `bench pack novelty`, at least 3 novel; a human approves each tag with the `truth.yaml` review (1d)
- [ ] IRB-511 Maintainer review before publishing: send each open-source agent's maintainers its adapter config, pinned version and harness card, with two weeks to suggest fixes; record what changed (0.5d)
- [ ] IRB-607 Five more lab scenarios from failure patterns we have seen in real incidents, fully genericized (no company, customer or person named); no longer needed for the 10 public packs, since ITBench imports supply that five (1.5d)
- [x] IRB-512 Reproducibility check in CI: re-grade a recorded batch bundle with `bench score --verify` and fail on any difference (0.5d)
- [x] IRB-513 Release files: SECURITY, CODE_OF_CONDUCT, CHANGELOG, and a clean-machine quickstart check in CI (15-minute limit) (0.5d)
- [x] IRB-608 Lab guide: Mac mini / Docker Compose setup, resources, writing a scenario, capturing from your own stack (0.5d)
- [ ] IRB-423 **Signed, re-gradable scorecard bundle**: `runs/<run-id>/` packed with transcript, diagnosis, harness card, judge outputs and pack hash, signed (Sigstore or minisign); `bench score --verify <bundle>` re-grades offline and checks it reproduces the published score (1.5d) Bundle and offline verify are in (`bench bundle`, `bench score --verify`); signing waits on a signing identity (needs a human).

---

## S6: Incident rules (Mar – Apr 2027, after MVP)

Turn a past incident into a code review rule that AI reviewers enforce, and prove the rule would have caught the incident before it merges. See SPEC.md, "Incident rules". Open-source scope only: one repository at a time.

**Done when:** rules drafted from 10 public postmortems each catch their causing diff when backtested, with under 5% false alarms on a sample of recent PRs on the same paths.

- [ ] IRB-801 Rule file format: `id`, `source` (incident ids), `owner`, `paths`, `kind` (`check` or `question`), `rule`, `out_of_scope`, `review_by`, `backtest` results. JSON Schema in `schemas/`, `bench rules validate`
- [ ] IRB-802 Pack field `causing_change`: the diff that caused the incident, sealed with `truth.yaml` (never visible to an agent during a replay). Optional; validate when present
- [ ] IRB-803 `bench rules draft`: read a postmortem (Markdown first; incident.io, Rootly, PagerDuty, FireHydrant and Jira exports next) plus the causing change, find the files and pattern where the cause was visible, and draft a rule. When no diff could show the cause, draft a `question` rule for the author instead
- [ ] IRB-804 `bench rules test` (backtest): run a reviewer with the rule loaded over the causing diff (must flag the right lines and cite the rule), then over N recent merged PRs on the same paths (count false alarms). Reviewer adapters: a local model via the existing adapters first, then Claude Code; record cost per backtest
- [ ] IRB-805 Writers: render one rule file as CodeRabbit `path_instructions`, `.greptile/rules`, `.cursor/rules`, an `AGENTS.md`/`CLAUDE.md` section scoped to the paths, and a Semgrep rule when the cause is a fixed code shape. Golden-file tests per writer
- [ ] IRB-806 `bench rules lint`: every rule has an owner, a source incident and a future `review_by`; no rule's paths match nothing; flag pairs of rules on overlapping paths whose instructions contradict (model-assisted, reported, never auto-fixed)
- [ ] IRB-807 `bench rules write --pr`: write the rule next to the code it guards and open a PR whose description carries the backtest result. Never merges
- [ ] IRB-808 Public demo set: 10 rules from public postmortems in `docs/POSTMORTEM-CANDIDATES.md` (licence check first, as for packs), each with its backtest, in `examples/rules/`

## Backlog (after MVP)

Ranked; see `FEATURE-RESEARCH.md` for the evidence behind each.

- [ ] IRB-302b First paid Claude baseline run on the example pack (needs a human: API key and budget); record cost and turns per run in DEVLOG
- [x] Cost is rounded to 6 decimals per turn before summing (adapters/runner.py); sum unrounded and round once
- [x] PromQL subset: support `time()` (and `vector()`), so an agent can evaluate staleness alerts such as `time() - last_success_timestamp > 600` as written
- [x] Capture: derive topology from something besides spans (Prometheus `up` targets, Compose service graph) for stacks without tracing; today a tracing-free capture yields services with no dependencies
- [x] Capture: warn when `max_log_lines` cuts off before the window ends, with the last timestamp reached
- [ ] Adapters for RunLore (Apache 2.0), Faultline and IncidentFox (confirm license first)
- [ ] Adapters for the ITBench and AIOpsLab reference agents, for comparability with academic results
- [ ] Legal check: may we build packs from postmortems with no license or "all rights reserved"? Decide per source in `docs/PACK-CANDIDATES.md` before IRB-501 (needs a human)
- [ ] Causal chain in `truth.yaml` (trigger → mechanism → symptom) with per-link credit (changes pack fields and scoring; needs a human decision)
- [ ] Hard-fail tier for forbidden actions: a proposed action in a `forbidden` list zeroes the run regardless of diagnosis (changes scoring semantics; needs a human decision)
- [ ] Timeline accuracy: score the agent's incident timeline against the postmortem (events found, order, timestamps)
- [x] Escalation routing: score whether the agent names the right owning team (`owner_team`)
- [x] Telemetry-gap variants: drop a signal (traces, or one service's logs) and measure how gracefully each agent degrades
- [ ] Shadow-trial capture: during a live read-only trial, capture each real incident as a pack automatically so live and replay results share one scorecard
- [x] `bench pack scrub`: consistent hashing of hosts, IPs, emails, tokens
- [ ] Source-code / repo snapshot tool in the MCP server
- [ ] Failure-mode taxonomy tagging on transcripts
- [x] Difficulty calibration (flag packs every agent passes or fails)
- [ ] Held-out pack set and rotation
- [ ] Scripted "on-call human" the agent can ask questions
- [ ] Optional live mitigation mode (sandbox + SLO soak check)
- [ ] Hybrid and legacy packs (PATROL, SCOM, SNMP) to tie in with Legacy Bridge
- [ ] Hosted runner and vendor CI integration
- [ ] Container image and air-gapped bundle
- [x] Operator MCP `seed_incident` on the IRB-605 `Seeder`, as a background job like `start_run` (status, discard reason, pack)

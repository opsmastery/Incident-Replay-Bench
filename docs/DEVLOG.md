# Dev log

One entry per task or session, newest first. Autonomous sessions read the last 3 entries for context.

Template:

```
## YYYY-MM-DD · IRB-XXX · <task title>
Plan: goal, files, tests, acceptance check
Result: what changed
Left / follow-ups: ...
PR: <link>
```

## 2026-12-28 · IRB-611 · Only a separate run may merge a PR
Plan: `CLAUDE.md` let the session that wrote a PR merge it after a self-review. Change "How to work a task" so the writing session stops after opening the PR (step 7) and only a separate verifying run merges (step 8); add self-merge to "Out of scope for autonomous sessions". Files: `CLAUDE.md`, `docs/SPRINTS.md`, this log. No code or tests change. Acceptance: no wording in the repo lets a session merge its own PR, and `scripts/ci.sh` passes.
Result: as planned. The verifying run is a new session or agent given only the PR number. It checks out the PR head merged with current `main`, runs `scripts/ci.sh` itself, reads the whole diff, posts the real output and its findings as a PR comment, and merges only on exit 0 with no correctness, security or data-leak problem. A verifier that pushes a fix has become a writer and cannot merge that PR. Reason: a second reader catches what the writer misses.
Left / follow-ups: none.
PR: see the IRB-611 PR

## 2026-12-28 · IRB-610 · Python floor 3.11, CI on 3.14 and 3.15
Plan: `requires-python >=3.11`; `scripts/ci.sh` loops 3.11 to 3.15; `ruff check . --fix` for the rules the new floor turns on; remove 3.10-only code; update `tests/test_ci.py` and the docs. Acceptance: `scripts/ci.sh` passes on all five versions with no skipped version and no new `noqa`.
Result: 56 `timezone.utc` uses became `datetime.UTC`. `except TimeoutError` replaces the `asyncio.TimeoutError` pairs in `adapters/runner.py`, `command.py` and `k8sgpt.py`. `fromisoformat` reads `Z` itself in `history.py`, `k8s.py`, `pack.py`, `scenario.py` and `tests/test_store.py`. `mcp_server.py` takes `NotRequired` from `typing`; only `TypedDict` still comes from `typing_extensions` (pydantic needs it below 3.12). `itbench.parse_ts` drops its fraction padding: old and new agree on 200,000 random timestamps with no zone or a `Z`; a timestamp with both a fraction and an offset used to fail or lose the offset and is now read correctly. `_naive_utc` in `store.py` stays: the comment blamed Python 3.10, but the cause is older DuckDB (1.1.3 needs pytz to return tz-aware values on 3.11 too, 2.0.1 does not; checked on both). The two naive `datetime(...)` comparisons in `tests/test_example_telemetry.py` are UTC-aware on both sides (ruff DTZ001). The unused `UTC` constant in `tests/test_store.py` is gone.
Left / follow-ups: the docs still say CI runs on Linux; it runs locally (`scripts/ci.sh`). The `duckdb>=1.1` floor in the `telemetry` extra is why `_naive_utc` has to stay.
PR: see the IRB-610 PR

## 2026-12-12 · IRB-525 · ConfigMap data changes in changes.json
Plan: pack 7 (ITBench scenario 7) separated no agent: the fault is a flagd ConfigMap edit, visible only in `k8s/objects.jsonl`, and no agent looked there. A real change feed lists config edits, so the importer should too. List ConfigMaps in the application namespaces whose `data` or `binaryData` changed inside the window as `config` changes, naming the changed keys but not the values. Created (by `creationTimestamp` in the window) and deleted ConfigMaps count; label and annotation edits do not. Files: `itbench.py`, `test_itbench.py`, PACK-SPEC, ITBENCH-IMPORTER-GUIDE.
Result: as planned. Jason chose this over leaving the change in the object snapshot only, knowing it makes pack 7 easier.
Left / follow-ups: re-import the five lab packs and rerun the agents (paid; Jason runs them).
PR: see IRB-525 PR

## 2026-12-11 · IRB-524 · PromQL group_left and group_right
Plan: finish vector matching after IRB-521. `group_left` / `group_right` (with an optional label list) after `on` or `ignoring`; Prometheus result labels (the many side's, name dropped for arithmetic and `bool`, listed labels copied from the one side or removed when it lacks them); errors for a non-unique one side, colliding results, grouping on set operators, and a label in both `on` and `group_*`. Files: `promql.py`, `test_promql.py`, QUERY-LANGUAGES.md.
Result: as planned. Arithmetic and comparisons share one matcher (`_matched`), so grouping works for both. 4 new tests, parser error cases updated.
Left / follow-ups: none.
PR: see IRB-524 PR

## 2026-12-11 · IRB-523 · Cap log limits instead of refusing them
Plan: same as IRB-522 for `search_logs`: cap a `limit` above 5,000 lines and say `capped_at`. Files: `logql.py`, `test_logql.py`, AGENT-TOOLS.md.
Result: as planned. A limit below 1 or not an integer still errors. The tool description ("limit up to 5000") is still true and unchanged, so the tool hash is stable. 1 new test.
Left / follow-ups: none.
PR: see IRB-523 PR

## 2026-12-11 · IRB-522 · Cap trace limits instead of refusing them
Plan: three `get_traces` calls with `limit: 200` failed in the lab-pack runs. Cap the limit at 100 traces (1,000 slowest spans) and say `capped_at`, as `get_k8s_state` caps at 200. Files: `traces.py`, `test_traces.py`, AGENT-TOOLS.md.
Result: as planned. A limit below 1 or not an integer still errors. 1 new test.
Left / follow-ups: `search_logs` still refuses a limit above 5,000; no agent has hit it (done in IRB-523).
PR: see IRB-522 PR

## 2026-12-11 · IRB-521 · PromQL set operators and on/ignoring
Plan: agents in the lab-pack runs sent `or` and `on(...)` and got "not supported". Add `and`, `or`, `unless` (Prometheus precedence: `or` lowest, then `and`/`unless`, then comparisons) and `on (...)` / `ignoring (...)` for arithmetic, comparisons and set operators, with Prometheus result labels. `group_left` / `group_right` stay unsupported with a hint. Files: `promql.py`, `test_promql.py`, QUERY-LANGUAGES.md.
Result: as planned. One-to-one matching is shared by arithmetic and comparisons; a duplicate on the left now only errors when it matches, as in Prometheus. Set operators need vectors on both sides; `on`/`ignoring` with a scalar is an error. 5 new tests, error cases updated.
Left / follow-ups: `group_left` / `group_right` if transcripts ask for them.
PR: see IRB-521 PR

## 2026-12-11 · IRB-520 · `bench compare` same-pack note
Plan: `same_pack` was true only when every batch used one pack, so the three-agent lab comparison (same five packs for each agent) printed "batches cover different packs". Make it compare each agent's set of packs. Files: `scorecard.py`, a test in `test_scorecard.py`, CHECKS.md.
Result: `same_pack` is true when every agent ran the same set of packs. The lab-pack comparison no longer prints the note.
Left / follow-ups: none.
PR: see IRB-520 PR

## 2026-12-11 · IRB-519 · Hide Chaos Mesh traces in object snapshots
Plan: Jason chose to hide what the lab-pack snapshots still showed of Chaos Mesh. Files: `k8s.py` (install objects, label needle, a scrub for kept objects), `itbench.py` (scrub after the fault filter), `leaks.py` (flag leftover traces). Tests for each case in `test_k8s.py` and an importer test. Acceptance: re-imported lab packs carry no `chaos` text in `k8s/objects.jsonl`, and validate has no `fault-object` warnings.
Result: `is_fault_object` also matches Chaos Mesh CRDs, the `chaos-mesh` namespace and anything labelled `chaos-mesh` (its Helm RBAC objects). `scrub_fault_traces` drops Chaos Mesh images from Node image lists and `chaos-mesh.org` lines from ConfigMap data; the importer applies it under `--hide-fault-objects` and drops versions it makes identical. The leak scanner's `fault-object` rule flags objects that still carry such traces. 3 new tests.
Left / follow-ups: the paid baselines from 2026-12-11 ran on packs that still showed Chaos Mesh; rerunning them on the re-imported packs needs Jason.
PR: see IRB-519 PR

## 2026-12-11 · IRB-310b · K8sGPT adapter
Plan: Jason gave the go-ahead to install K8sGPT v0.4.41 and build the adapter from the 2026-12-09 spike, leaving the findings-to-diagnosis mapping to me. Read-only fake API on 127.0.0.1; adapter that reads the snapshot through `get_k8s_state` (so every read is in the transcript) and serves it to `k8sgpt analyze`; mapping; registry entry; tests with a stand-in binary plus an opt-in test against the real one; run it on the five lab packs.
Result:
- `adapters/k8s_api.py`: `/version`, `/api`, `/apis` and group-version discovery, LIST (cluster-wide and per namespace, label and field selectors), GET by name, 405 on writes. Plain JSON: client-go falls back from aggregated discovery and protobuf on its own. The real v0.4.41 binary ran against it with no errors (82 requests on scenario 7).
- `adapters/k8sgpt.py`: `get_topology`, `get_k8s_state` summary, then one `get_k8s_state` per kind the fake API serves (per namespace when truncated); `k8sgpt analyze --output json --no-cache` with a scratch `HOME`, `XDG_*` and config file and only `PATH`; `--explain` never passed and backend settings refused, so it costs $0 and needs no key. Mapping `irb-310b-1`: one cause per workload (parent object, mapped to a topology component by name or `<component>-` prefix), topology components first, then K8sGPT's analyzer order and name, equal confidence `1/n`, one evidence claim per cause citing the `get_k8s_state` calls that returned its objects.
- Registry entry pinned to 0.4.41, `pack_tags: [kubernetes]`; `examples/k8sgpt-run.yaml`. 10 tests (one opt-in with `IRB_K8SGPT`).
- On the five lab packs, re-imported with `k8s/objects.jsonl`: 0/15. At t0 K8sGPT finds nothing in `otel-demo`; its 18 to 20 findings are the same on every pack: ingresses whose class isn't in the snapshot, two kube-prometheus Services with no endpoints, unused ConfigMaps, two StatefulSets with no service name. Runs are byte-identical across seeds.
Left / follow-ups: the ITBench snapshots lack IngressClasses, Events and Secrets, which makes some findings artifacts (documented in ADAPTERS). K8sGPT sees one snapshot taken at the start; a later fault in object state is missed.
PR: (this PR)

## 2026-12-11 · IRB-518 · Exact timestamps in k8s/objects.jsonl
Plan: re-importing scenario 35 with its Kubernetes objects wrote a file that fails validation ("lines must be sorted"). Find why, fix, test.
Result: `k8s.iso()` rounded to milliseconds on write, but `write_objects` sorts on the full time. Two ITBench versions 0.8 ms apart (17:33:25.887100 and .887900) were written with the same text in the order of the hidden microseconds, which reads back unsorted. `iso()` now writes microseconds when the time has them, so it never rounds. 1 test.
Left / follow-ups: none.
PR: (this PR)

## 2026-12-11 · IRB-513, IRB-311 · Repeated metric samples on import
Plan: the five lab packs repeat 115K to 317K metric rows each (IRB-512 made queries cope). Drop repeats in the importer, keeping the first per series and timestamp; warn in `bench pack validate`; tests. Also tick IRB-311, whose four sub-tasks are done.
Result: `drop_repeated_samples()` in the importer (key: metric, service, labels, timestamp), counted in `ImportReport.repeated_samples` and printed by `bench pack import`; `repeated_metric_samples()` (DuckDB) behind a WARN in `bench pack validate`. The existing lab packs are left as they are: scoring checks the pack fingerprint, so rewriting them would orphan their runs; they get the warning until they are next re-imported. 3 tests.
Left / follow-ups: none.
PR: (this PR)

## 2026-12-10 · IRB-517 · Onset ignores the lab's setup events
Plan: re-importing scenarios 16, 34 and 7 with IRB-515 gave onsets of 17:15 to 17:17Z, before any telemetry: the lab deploys every workload (shipping, payment, valkey-cart) before recording starts, and those creation events matched the fault's objects. The IRB-515 check had used the packs' events, which are windowed to the telemetry, so it missed this. Ignore signs before the first telemetry row; test; re-import.
Result: `fault_onset(..., since=)`; the importer passes the earliest metric, log or span time. Re-imported: 16 t0 17:53:43Z (onset 17:52:47Z), 34 t0 17:52:32Z (onset 17:48:37Z), 7 t0 17:50:01Z (onset 17:48:27Z), the same as the IRB-515 check. Truth and telemetry rows are identical to the old packs; only `t0`, the alert and the window split changed. Imported without `k8s_objects_raw.tsv` so the five lab packs stay alike (35 and 91 predate object import). 1 test.
Left / follow-ups: rerun the three packs. Adding Kubernetes object state to all five lab packs is a separate decision.
PR: (this PR)

## 2026-12-10 · IRB-516 · Local packs by id
Plan: `bench compare` failed on lab batches because it looks pack ids up only in `packs/`, and it has no `--pack` option. Make `resolve_pack` search `packs/` then `packs.local/`, for every command; tests.
Result: `resolve_pack` takes a tuple of folders, `PACK_DIRS = (packs, packs.local)`, first match wins (shipped packs shadow local ones). An empty id no longer resolves to the folder itself. `bench compare` now reads the lab batches without changes. Help text and AGENT-TOOLS updated. 1 new test.
Left / follow-ups: none.
PR: (this PR)

## 2026-12-10 · IRB-515 · ITBench incidents start after the fault
Plan: in the 30-run lab set, packs 16, 34 and 7 had `t0` on a frontend-proxy RequestErrorRate that flaps on background noise, 3 to 19 minutes before the fault took effect; runs last under a simulated minute, so the cause was never visible. Estimate the fault's onset from the ground truth plus events and spans, and pick the paging alert only among alerts at or after it. Tests; check against the real scenarios.
Result: `fault_onset()` takes the earliest of: a Kubernetes event on the fault's own groups; a rollout of a workload one propagation hop away or named as a fault entity; an error span from a service in or one hop from the fault's groups. `entry_alert(..., onset)` keeps the old precedence among alerts at or after the onset, and falls back to the old choice when none fire after it. Against the real ITBench data: 16 moves to 17:53:43Z (PendingPodsDetected, 1 min after the shipping rollout), 34 to 17:52:32Z (4 min after the first cart errors), 7 to 17:50:01Z (1.5 min after the payment rollout); 35 and 91 are unchanged. 5 tests.
Left / follow-ups: re-import packs 16, 34 and 7 (needs the raw scenario folders) and rerun them. IRB-516 (`bench compare` for packs outside `packs/`).
PR: (this PR)

## 2026-12-10 · IRB-514 · Metric-name discovery in PromQL
Plan: the lab-pack probe showed agents had no way to list metric names: the PromQL subset rejected `{service="x"}` and `__name__` matchers, and no tool lists metrics. Support both, with Prometheus's rule that one matcher must not match the empty string; keep the clock gate and sample cap; tests.
Result: `Selector.metric` may be None; `__name__` matchers filter the `metric` column (bound parameters, full-match regex); `TelemetryStore.samples(None, ...)` drops the name filter. All 8 queries OpenHands sent in the probe now parse and run on the lab packs. `count by (__name__) ({__name__=~".+"})` over a whole lab pack takes about 11 s of wall time (100K+ samples through the Python evaluator); simulated time is unaffected.
Left / follow-ups: none required. Rerun the lab-pack probe so all runs use the same tool surface.
PR: (this PR)

## 2026-12-10 · IRB-512 · Repeated metric samples crashed rate()
Plan: the first lab-pack runs showed `query_metrics` failing with ZeroDivisionError. Find the cause, fix it in the PromQL engine, make unexpected tool errors show in the transcript, add tests.
Result: the five ITBench imports repeat metric rows (same series, timestamp and value; 115K to 317K repeated rows per pack, never with different values). A rate window whose samples all share one timestamp has a zero time span, and `_extrapolated` divided by it. The evaluator now keeps the first sample per timestamp in a series (as Prometheus does) and `_extrapolated` returns no value for a zero span. Separately, an exception outside the expected query errors escaped `IncidentWorld._run` before it was recorded, so those calls were missing from the transcript (the OpenHands run on scenario 35 lost 5 calls this way). `_run` now records any unexpected error and returns a plain tool error with only the exception type.
Left / follow-ups: IRB-513 (dedupe on import, validate warning). The lab-pack runs made before this fix should be rerun.
PR: (this PR)

## 2026-12-10 · IRB-311c, IRB-311d · First real baseline runs
Plan: Jason ran one paid run each of Claude Code and OpenHands on `example-checkout-latency` (Sonnet 5.5, $2 cap per run, its own key in a workspace with a $25 limit); check the outcomes, score them, record what they confirm.
Result: both correct, both submitted through `submit_diagnosis`, all evidence claims backed by data, no red herrings or made-up components. Claude Code: 5 tool calls, $0.029, 0 permission denials, so `--allowedTools mcp__incident` works and the `modelUsage` fields parse. OpenHands: 7 tool calls (also traces and metrics), $0.068, cost reported by the SDK, caps not reached. Both proposed an action that needed approval without requesting it; OpenHands also proposed one unbounded, irreversible action. Neither named the owning team. Far cheaper than the $0.50 per run estimate because the example pack is small.
Left / follow-ups: 3-run batches on the example packs (about $0.30), then a cost estimate for the lab and public packs from these numbers. Run folders stay local (runs/ is gitignored).
PR: (this PR)

## 2026-12-10 · IRB-311b · OpenHands baseline
Plan: Jason chose the SDK route. A runner script on openhands-sdk 1.68.0 (MIT), run in its own Python 3.12, with `tools=[]` and only `FinishTool` plus the run's MCP server; an `openhands` adapter on CommandAdapter that writes the server's tool list and baseline instructions, sets a scratch HOME and OH_PERSISTENCE_DIR, and refuses tracing variables. Tests: config, card, runner usage and final text with stubs, refusal on extra tools, end to end with a stand-in interpreter, and an opt-in check against the real SDK.
Result: done. Read the SDK source: default tools are only `finish`; `vision_inspect` auto-attaches when a saved vision profile exists (scratch OH_PERSISTENCE_DIR prevents it); the SDK names MCP tools by their bare names, so the runner checks against the server's list rather than a prefix. Real SDK with a served pack lists exactly `finish` plus the 11 server tools. Usage comes from `conversation_stats.usage_to_metrics`. Added `max_budget_usd` after Jason asked for a per-run cap: the SDK checks it between steps and only counts what LiteLLM can price, so the runner refuses a cap for an unpriced model.
Left / follow-ups: IRB-311d first paid run (key and budget from Jason). The runner uses the private `_ensure_agent_ready()`; re-check on any pin bump.
PR: (this PR)

## 2026-12-10 · IRB-311a · Claude Code baseline
Plan: a thin adapter on the MCP-command adapter (like HolmesGPT): MCP config file naming only the run server, the page inline as the `-p` prompt, a fixed appended system prompt, built-in tools off, JSON result parsed for text, usage and cost; registry entry; stand-in CLI tests; ADAPTERS section with the prompt published.
Result: `adapters/claude_code.py` and `--agent claude-code`. Flags checked against the installed 2.1.337 CLI's `--help` and the CLI reference (fetched 2026-12-10). The card carries the model, `prompt_id`, `prompt_sha256`, `built_in_tools: none` and the budget. OpenHands split out: its CLI is marked unmaintained, so the route needs a human decision.
Left / follow-ups: IRB-311b (OpenHands route), IRB-311c (first paid run; confirm the MCP allow rule and `modelUsage` names).
PR: (this PR)

## 2026-12-10 · IRB-510a · Novelty tag checked against incident history
Plan: define the tags mechanism first (Jason's call, 2026-12-10); add optional `failure_mode` to history front matter; `novelty.py` compares truth with history and suggests a tag with its evidence; `bench pack novelty`; NOTE/WARN in `bench pack validate`; tests; PACK-SPEC section.
Result: `bench pack novelty` and the validate hooks are in. Two shared cause keywords count as the same mechanism; an entry without `failure_mode` is compared on services only. All three example tags agree with their history. `failure_mode` is not returned by `search_past_incidents`; the leak scanner still reads it, so the example entries describe the mechanism without quoting truth. The reproducibility fixture was re-recorded (agent-visible history changed); checks.json is identical apart from the batch name.
Left / follow-ups: IRB-510b, history and tags for the 10 public packs (needs a human to approve each tag).
PR: (this PR)

---

## 2026-12-09 · IRB-310b · K8sGPT adapter: spike
Plan: time-boxed read of K8sGPT's source (pinned v0.4.41, released 2026-10-21, Apache 2.0) to decide whether an adapter that never touches a real cluster fits in about a day; build it if so, else write up what it needs.
Result: not built; findings below, task line updated in SPRINTS.
1. **Input is a live API server only.** `pkg/kubernetes/kubernetes.go` `NewClient` uses in-cluster config or a kubeconfig (an explicit `--kubeconfig` wins), builds a client-go clientset, a controller-runtime client and a dynamic client, and calls `ServerVersion()` at startup. No file or offline input. `serve --mcp` is K8sGPT *serving* tools, the wrong direction for us.
2. **What a fake API server would need.** Default analyzers (`pkg/analyzer/analyzer.go`, `coreAnalyzerMap`): Pod, DaemonSet, Deployment, ReplicaSet, PersistentVolumeClaim, Service, Ingress, StatefulSet, Job, CronJob, Node, Validating/MutatingWebhookConfiguration, ConfigMap. Each LISTs through the typed client (e.g. `pod.go:36` `Pods(ns).List`, `deployment.go:49`), several also read Events and Endpoints. So: `/version`, `/api` and `/apis` discovery (controller-runtime builds a REST mapper from it), typed `*List` responses for about 17 resources, namespace and label selectors. Buildable on 127.0.0.1 from `k8s/objects.jsonl` at `clock.now` (kinds an ITBench snapshot lacks become empty lists). K8sGPT reads it all at once, so the clock can't advance per call: the run is one snapshot, recorded as one tool call.
3. **Key-free run exists.** `pkg/analysis/analysis.go` `NewAnalysis` returns before any AI configuration when `--explain` is off, so `k8sgpt analyze --output json --kubeconfig <generated>` needs no model key and is deterministic. `--explain` needs a provider from `k8sgpt auth`: a key, so a human.
4. **Output to `submit_diagnosis`.** JSON is `{provider, errors, status, problems, results[]}`; each result has `kind`, `name`, `error[].Text` and `parentObject`. A result maps to a root cause (component from the parent workload, failure mode from the first error text), but K8sGPT gives **no confidence and no evidence**: the adapter would have to invent confidences (equal, or by order) and could cite only the one snapshot call. That choice moves calibration and evidence scores, so it's for a human (CLAUDE.md, stop and ask).
Why not built: the estimate is 1.5–2 days (fake server with discovery, generated kubeconfig, adapter, registry entry, tests), over the one-day box; and tests that mock the subprocess can't show real client-go/controller-runtime accepts the fake API: that needs one run of the pinned binary against it (no cluster, no key, but installing the binary needs a go-ahead).
Left / follow-ups: IRB-310b line in SPRINTS says what it needs. Never point K8sGPT at a real cluster or kubeconfig.
PR: https://github.com/opsmastery/Incident-Replay-Bench/pull/98

## 2026-12-09 · IRB-310a · Kubernetes state snapshot and `get_k8s_state` tool
Plan: optional `k8s/objects.jsonl` (one line per observed object version, sorted) with `k8s-object.schema.json` and located validation; new `k8s.py` (load, validate, sanitize, fault-object test, clock-gated state); `get_k8s_state` in `IncidentWorld` and the MCP server, always registered (stable tool hash); ITBench import of `k8s_objects_raw.tsv` (Secrets dropped, managedFields and last-applied stripped, Chaos Mesh objects hidden with `--hide-fault-objects`); leak scanner and `pack info` cover it. Tests: clock gating, truth sealing, MCP listing, determinism, importer fixture, validation errors, packs without `k8s/`. Docs: PACK-SPEC, AGENT-TOOLS, CLAUDE.md layout. Acceptance: all green, example packs unchanged.
Result: `k8s/objects.jsonl` (optional, agent-visible, no `PACK_SPEC_VERSION` bump) with `k8s-object.schema.json`; `bench pack validate` reports `k8s/objects.jsonl:N: ...` for bad JSON, schema errors, naive timestamps, unsorted or duplicate versions, versions after the window, `creationTimestamp` after `observed_at` and Secret data (capped at 20). Versions before the window are allowed on purpose: they are the starting state (the brief said "keep rows inside the window"; that would lose every object that didn't change during the incident). New `k8s.py`: load/write, `sanitize()` (drops Secrets, strips `managedFields` and the last-applied annotation), fault-object detection (API group `chaos-mesh.org`, `*Chaos`/`Schedule`/`Workflow` kinds, `chaos-mesh` namespace, labels or annotations naming one), and `K8sState` (latest version per uid at `min(now, window end)`, deletes hide, summary without `kind`, kind matching by case, plural and kubectl short name; an unknown kind lists only kinds that exist by now, so a later chaos object can't show through). `get_k8s_state` is registered for every pack (option b: stable tool hash) and returns `available: false` without `k8s/`; 1 s latency. ITBench: `k8s_objects_raw.tsv` streamed into `k8s/objects.jsonl` (watch events or bare dump objects; latest pre-window version kept as the starting state; identical versions collapsed; a uid seen under a second API version ignored; Events skipped; Secrets dropped and counted; `--hide-fault-objects` also drops Chaos Mesh objects and objects labelled with an experiment name). Leak scanner: scans each object line, plus a new warning-only `fault-object` rule that needs no truth. `pack info` (CLI and operator) shows object and version counts and kinds. ADR 0002, SPEC, RUN-CONFIG list the tool. Not added to `checks.py`'s `ESTATE_TOOLS` (that would change a check's meaning). 43 new tests; 990 pass.
Left / follow-ups: verify the importer against a real ITBench scenario's `k8s_objects_raw.tsv` (needs the ~700 MB download and a person's go-ahead): the fixture follows `k8s_events_raw.tsv`'s watch-event shape, and the spike doc doesn't show whether the objects file is watch events or periodic dumps (both handled). The leak scanner doesn't apply the `fault-object` rule to `telemetry/events.json` yet. IRB-310b (K8sGPT adapter) is next.
PR: https://github.com/opsmastery/Incident-Replay-Bench/pull/97

## 2026-12-07 · IRB-601b · Lab compose: OTel Demo plus a Grafana stack, `bench lab up/down`
Plan: a `stack:` section in `lab.yaml` (OpenTelemetry Demo checkout, which demo compose files, backend `bundled` or `external` with an OTLP endpoint); `lab/stack.py` writes a Compose overlay and a collector extras file (the demo's own seam) into a git-ignored runtime dir and derives `compose_files`, `compose_command` (env files, pinned demo version), `flagd_file` and `grafana_url`, so injection and redeploys use exactly what `up` used; `bench lab up/down` (plan by default, `--execute` to act). Tests for parsing, rendering and command construction (no Docker). Live check on the M5 laptop: demo 3.1.0 core plus bundled `grafana/otel-lgtm` 0.42.0, then Prometheus, Loki and Tempo all have demo data and a flag fault shows. Docs: LAB-GUIDE option B, RAM table.
Result: `lab/stack.py` and `bench lab up/down` (plan by default, `--execute` acts; `down --volumes` deletes the bundled stack's data). `lab.yaml` gains `stack:` (`demo_dir` relative to the config file, `demo_files` limited to `compose.yaml` and `compose.full.yaml` because the demo's observability file would replace the lab's exporters, `demo_version`, `backend` bundled or external, `otlp_endpoint`). `up` writes the collector extras (one `otlp_http/lab` exporter on traces, metrics and logs; `span_metrics` kept), a Compose overlay (extras mount; bundled: `grafana/otel-lgtm:0.42.0` with ports on 127.0.0.1 and a named data volume) and `lab.env` (`DEMO_VERSION`) into `.lab-runtime/`. With a stack, `LabConfig` derives `compose_files`, the env files in `compose_command` (the demo's `.env` and `.env.override`, then ours), `flagd_file` and the bundled `grafana_url`, and refuses an explicit `compose_files`. 16 tests, no Docker. Live on the M5 laptop (Docker Desktop, 8 GB VM): demo 3.1.0 core plus bundled LGTM, 21 containers, 2.5 GB in use; span metrics for 12 services in Prometheus, logs for 14 in Loki, traces in Tempo within two minutes; `bench lab inject` of the example scenario's `paymentFailure` 50% took its check from no data to 5.8% (threshold 2%) in under three minutes, with payment error traces and failure logs, and `bench lab undo` restored the flag with the demo checkout clean; `down` then `up` kept the stack's data. LAB-GUIDE option B rewritten with config, commands, a capture config and measured memory; LAB-SCENARIOS and CLAUDE.md point to it.
Left / follow-ups: a full `bench lab seed` of the example scenario on this stack (about 90 minutes; its check is now verified live, which IRB-605 asked for). The external backend is tested only by unit tests; an OTLP endpoint that needs auth headers isn't supported yet. The demo reports `service.version` 3.0.0 at tag 3.1.0 (upstream `.env`).
PR: https://github.com/opsmastery/Incident-Replay-Bench/pull/95

## 2026-12-06 · IRB-609 · Capture config headers
Plan: let the capture config add non-secret request headers per backend, sent with every capture and manifestation-check query; reject credential headers (they stay in env vars); tests; CAPTURE.md.
Result: `headers:` in `CaptureConfig` (`prometheus`, `loki`, `tempo`, `grafana`), merged under `auth_headers()` in `Capturer._call`, so `bench lab seed`'s check gets them too. `Authorization`, `X-Scope-OrgID`, `Cookie` and names with token, password, secret or key are rejected. Why: the shop lab is also tvt's test bed, and tvt reads Prometheus's query log as usage evidence; a seeding's check (every 30 s for up to 45 minutes) and its capture would otherwise look like real reads. tvt skips queries tagged `X-Query-Tags: Source=tvt`. 8 tests.
Left / follow-ups: Loki has no equivalent tag, so a capture's log queries still show in Loki's query log for about 2 hours.
PR: https://github.com/opsmastery/Incident-Replay-Bench/pull/94

## 2026-12-06 · IRB-408 · LLM judge
Plan: an opt-in judge that maps each named root cause to truth (component, failure mode, trigger) with a pinned model, effort and versioned prompt; every live call saved to `judge/<run>.json`; a replay mode from those records so tests and CI never call the API; wire into `bench score --judge live|replay` and `checks.json` without changing any deterministic check; keep it out of the agent-facing process.
Result: `judge.py`: `claude-opus-5-5`, effort `high`, prompt `judge-rc-1` (hash over system prompt and output schema), structured JSON output re-checked in code (one entry per named cause, real truth indexes), refusal fallbacks off so every verdict is the pinned model's. `AnthropicJudge` (live, sync client) and `RecordedJudge` (refuses records whose model, prompt or input hash changed). Diagnosis text fenced as untrusted data in the prompt. `checks.json` gains an optional top-level `judge` section and `runs[].judge`; schema updated; `correct` and `match` unchanged. `replay_bench.judge` added to the separation test's forbidden list. docs/JUDGE.md. 18 tests with a fake client; no network.
Left / follow-ups: IRB-408b first live run (needs an API key and budget). IRB-401 decides how verdicts feed correctness and partial credit (scoring semantics: human). Judge records are not in bundles yet (IRB-423). Verdicts are uncalibrated until IRB-503.
PR: https://github.com/opsmastery/Incident-Replay-Bench/pull/93

## 2026-12-03 · S6 planning · Incident rules added to the plan

Added S6 (IRB-801 to IRB-808) to SPRINTS.md: incidents become code review rules for AI reviewers, and each rule is backtested against the diff that caused its incident before it merges. Teams already hand-roll the drafting step; nothing tests the rule or keeps rules from going stale. Reuses the sealed pack, the replay harness and the scorer. New optional pack field `causing_change`. Scheduled after the MVP, so it does not touch S1 to S5.

## 2026-12-01 · IRB-608 · Lab guide
Plan: one walkthrough that ties the lab reference docs together: machines and resources (Mac mini or any always-on box), the stack (an existing Compose stack or the OpenTelemetry Demo), lab and capture config, writing a scenario, seeding, capturing from your own stack, and what the first live seeding taught.
Result: `docs/LAB-GUIDE.md`: two-machine setup, memory table, disk, retention and clock notes; options A (existing stack, tested live) and B (OTel Demo, with `grafana/otel-lgtm` for people without a stack; `bench lab up/down` is still IRB-601b); `lab.yaml` / `capture.yaml` examples and the git-ignored places for private material; a six-step scenario recipe (test the check in Grafana first); seeding and undo; capturing a real incident without the lab (truth from the postmortem, `review: pending`); a sharing checklist; troubleshooting from IRB-601a. Linked from README, LAB-SCENARIOS, PACK-AUTHORING and CLAUDE.md. README also lists the three new agent adapters. Docs only.
Left / follow-ups: update the OTel Demo section once IRB-601b (`bench lab up/down`) and IRB-606 (verified demo scenarios) land.
PR: https://github.com/opsmastery/Incident-Replay-Bench/pull/92

## 2026-12-01 · IRB-309 · OpenSRE adapter
Plan: run OpenSRE's headless `opensre ask` against the run's MCP server with nothing live reachable; configure its generic `mcp` integration for the run's server only; test with a stand-in CLI (no install, no paid model); pin the version.
Result: `adapters/opensre.py` (`--agent opensre`): `opensre --json ask --ephemeral -i <page> "<instruction>"` with `--allowed-tool mcp__incident__<tool>` for each of the run server's tools (MCP tools without readOnlyHint are approval-gated headless); `MCP_INSTANCES` names the run's server; an empty `OPENSRE_HOME` and scratch `HOME` mean no saved integrations, account or kubeconfig; settings can't override those or `OPENSRE_ALLOW_NETWORK`; never `--dangerously-bypass-approvals`. Parses the headless JSON (`response`; exit 3 = approval denied). No usage or cost (not reported headless). `CommandAdapter` keeps a `stdout_limit` per adapter and the run server's tool names. Registry entry pinned to 0.1.2026.12.2 (Apache 2.0). 6 tests.
Left / follow-ups: IRB-309b, a first real run to confirm the `MCP_INSTANCES` entry shape and that the bridged tools appear.
PR: https://github.com/opsmastery/Incident-Replay-Bench/pull/91

## 2026-12-01 · IRB-308 · Aurora adapter
Plan: Aurora is a self-hosted stack, not a CLI, so drive it the way its docs allow from outside: register the run's MCP server once as a custom MCP server, start an RCA with `trigger_rca` on Aurora's MCP server, poll `get_incident`; test with an in-process stand-in (no install, no paid model); pin the version.
Result: `adapters/aurora.py` (`--agent aurora`): serves the run's tools on a fixed, configurable address (`_HttpServer` gained host, port and public host), calls `trigger_rca` with the page plus a note naming the registered server, polls until `auroraStatus` is complete or error, returns `summary` as the final text (error maps to agent_error with `unfinishedReason`). Aurora's built-in integrations can't be switched off per request, so the adapter refuses to run without `no_live_connectors: true` (the operator's attestation that the stack has nothing live), recorded on the card. No usage or cost (Aurora doesn't report it here). Registry entry pinned to v1.5.31 (Apache 2.0). Tool names, arguments and fields taken from v1.5.31's source. 8 tests.
Left / follow-ups: IRB-308b, a first real run on a dedicated stack.
PR: https://github.com/opsmastery/Incident-Replay-Bench/pull/90

## 2026-12-01 · IRB-303 · HolmesGPT adapter
Plan: run HolmesGPT's `holmes ask` against the run's MCP server with nothing live reachable; build on the MCP-command adapter; test with a stand-in CLI (no install, no paid model); register it with a pinned version.
Result: `adapters/holmes.py` (`--agent holmesgpt`): writes a per-run HolmesGPT config naming the run's Streamable HTTP server as the only MCP server and turning off the live toolsets (kubernetes/core, kubernetes/logs, kubernetes/live-metrics, kubernetes/kube-prometheus-stack, bash, internet); runs `holmes ask --no-interactive --bash-always-deny` with a scratch HOME so no kubeconfig or user config is found; maps the JSON output (`result`, `num_llm_calls`, RequestStats tokens and `total_cost`) onto the result and usage. `CommandAdapter` gained `_prepare` / `_argv` hooks. Registry entry pinned to 0.49.0 (Apache 2.0). Flags and fields taken from the 0.49.0 docs and source (holmes/main.py, cli_commons.py, tool_calling_llm.py, llm_usage.py). 9 tests.
Left / follow-ups: IRB-303b, a first real run (needs a model key and budget) to confirm the toolset names and that the replay tools show up in HolmesGPT.
PR: https://github.com/opsmastery/Incident-Replay-Bench/pull/89

## 2026-12-01 · IRB-513 · Release files and quickstart check
Plan: the release hygiene in RC1 exit criterion 9 that was missing: SECURITY.md, CODE_OF_CONDUCT.md, CHANGELOG.md, and a test that the quickstart works on a clean machine in under 15 minutes.
Result: SECURITY.md (private reporting through GitHub or security@opsmastery.dev; benchmark-integrity problems such as truth or future-data leaks treated as security issues; what the harness touches, each claim checked against the code), CODE_OF_CONDUCT.md (Contributor Covenant 2.1 by reference, plus a note on discussing graded agents fairly), CHANGELOG.md (Keep a Changelog, everything so far under Unreleased), and `scripts/quickstart_check.sh`, run by a new `quickstart (clean machine)` CI job: fresh uv venv, the README commands, a 15-minute limit. CONTRIBUTING points to all three.
Left / follow-ups: release checksums once there are releases; a dedicated conduct address if one is wanted.
PR: https://github.com/opsmastery/Incident-Replay-Bench/pull/88

## 2026-12-01 · Brand · irb logo set
Plan: a logo for Incident Replay Bench in the same construction and palette as the tvt logo, so the OpsMastery Labs tools read as one family; a brand README; a LinkedIn share card; the logo on the README.
Result: `docs/brand/`: horizontal, stacked, mark, mono and favicon SVGs (dark and light), a 1200 × 627 share card (SVG and PNG), and a README covering the mark's meaning (incident bars, the clock's "now" line, the next bar hidden as an outline), colors, the shared Labs family rules and usage. README shows the logo, switching with the viewer's theme.
Left / follow-ups: none.
PR: https://github.com/opsmastery/Incident-Replay-Bench/pull/87

## 2026-12-01 · IRB-512 · Reproducibility check in CI
Plan: record a batch (3 scripted-agent runs on the example pack), bundle it as a test fixture, and re-grade it in CI and in pytest with `bench score --verify`; RC1 exit criterion 8.
Result: `tests/fixtures/example-checkout-latency.bundle.tar.gz` (5 KB; no local paths or names in it), a CI step after the example-pack validation, `tests/test_reproducibility.py`, and a CHECKS.md section on re-recording the fixture when a change to scores or the example pack is intended. Adds a check; loosens none.
Left / follow-ups: bundle signing (IRB-423) is still open.
PR: https://github.com/opsmastery/Incident-Replay-Bench/pull/86

## 2026-12-01 · IRB-501 (partial) · ITBench packs for the lab five
Plan: record the decision that five public packs come from ITBench-Lite imports instead of lab scenarios, and pick them.
Result: chose scenarios 35, 16, 91, 34 and 7 for a spread of failure types (JVM memory, deployment config change, network partition, data-store config, feature flag), specific failure modes, unambiguous service attribution and few leak warnings; recorded in PACK-CANDIDATES with the reasons others were left out. IRB-606/607 are no longer on the path to the 10 public packs.
Left / follow-ups: IRB-502 two-person truth review for these five; human timelines, red herrings and novelty; decide how imported public packs ship (publish separately, or rebuild with `bench pack import`) before IRB-508. The postmortem five still wait on the licensing decision.
PR: https://github.com/opsmastery/Incident-Replay-Bench/pull/85

## 2026-12-01 · IRB-109 · Scenario-to-telemetry generator
Plan: a seeded generator from a YAML telemetry scenario (services, baseline, call graph, time-bounded effects for the fault and red herrings, logs, events, alerts) to a pack's telemetry/; `bench pack generate`; a JSON Schema; the example story as the first scenario. Writes no truth. Tests: validation errors, effect strength, propagation along calls, byte-identical output per seed, unsafe locations, a valid example pack, clock gating, the CLI.
Result: `src/replay_bench/generator.py`, `schemas/telemetry-scenario.schema.json`, `bench pack generate`, `docs/TELEMETRY-SCENARIOS.md`, `examples/scenarios/checkout-pool-exhaustion.yaml`. Effects don't say which one is the cause, so the format serves faults, herrings and mitigations alike. Refuses a scenario inside the pack (it names the cause) and a manifest whose window differs; replaces telemetry only with --force. The example scenario rebuilds the example story (pool max 10 from 15:20 to 16:09, wait up 2000×, DB query time flat) and validates; the committed example pack keeps its own generator so its data and fingerprint don't change. Replaces an earlier uncommitted draft that wasn't in the package and needed pandas and numpy. 17 tests.
Left / follow-ups: reconstructions for real postmortems (IRB-501) use this; spans per effect (for example a `db.pool.acquire` child span) could come later if a story needs them.
PR: https://github.com/opsmastery/Incident-Replay-Bench/pull/84

## 2026-11-29 · IRB-505e · Import all ITBench-Lite scenarios
Plan: re-import every scenario with the final importer on the lab machine, into a separate folder; swap it in only if all validate; leak-scan each pack; record the results.
Result: 34 of 35 import and validate (about 490 MB in total); swapped into the lab machine's `packs.local/` (previous set kept as a backup). Scenario-38 is unsupported: a cost scenario whose root cause is all HPAs, with no service. 28 truths come from non-service root causes and carry review notes; a few attributions look wrong and are listed in IMPORTERS-SPIKE for the reviewer. No fault-injector objects remain; 10 packs get heuristic `names-cause` warnings from genuine symptoms, which stay in.
Left / follow-ups: human review of the truth mappings (IRB-502), starting with Scenarios 9, 18, 19 and the `flagd`-attributed ones.
PR: https://github.com/opsmastery/Incident-Replay-Bench/pull/83

## 2026-11-29 · IRB-505e (partial) · ITBench format variants
Plan: import all 35 scenarios on the lab machine (resumable batch: download, then `bench pack import itbench --hide-fault-objects`); fix whatever the real files break.
Result: two of the first 13 failed on formats Scenario-35 didn't have: ground truth in a `kind: GroundTruth` envelope (Scenario-105), and no `alerts/` folder, only one top-level alert-state file, with a ConfigMap root cause named by `name` (Scenario-11). Fixed, plus: faults on an alias of the root group, `custom(flagd)` mechanisms (condition used instead), state-file alerts stamped by `activeAt`, and the entry alert now prefers the expected alert on the expected service. 3 tests. Both scenarios now import and validate.
Left / follow-ups: the batch is still running; once done, re-import every scenario with the final importer so all packs match, then leak-scan them.
PR: https://github.com/opsmastery/Incident-Replay-Bench/pull/82

## 2026-11-29 · IRB-505d · Where imported packs live
Plan: record the decision; no code.
Result: imported ITBench packs live on the lab machine in its ignored `packs.local/`, never in the repo (decided by the maintainer). Recorded in `docs/IMPORTERS-SPIKE.md`; importing the remaining 34 scenarios split out as IRB-505e.
Left / follow-ups: IRB-505e needs access to the lab machine and a go-ahead for about 22 GB of downloads.
PR: https://github.com/opsmastery/Incident-Replay-Bench/pull/81

## 2026-11-29 · IRB-505b · ITBench-Lite importer
Plan: download one scenario (go-ahead given), read its real files, write `itbench.py` and `bench pack import itbench`, test with a synthetic fixture in the same formats, then import the real scenario, validate it and run the scripted agent on it.
Result: `bench pack import itbench <scenario> --out <pack> [--snapshot] [--hide-fault-objects]`. Alerts (first expected symptom sets `t0`; always-on and housekeeping alerts skipped), metrics, logs, traces, deduplicated Kubernetes events, topology from cross-service spans, changes from deployment scaling in the application namespace, truth from `ground_truth.yaml` (a chaos-object root cause attributed to the first service it propagates to, with a `# review:` comment in truth.yaml). Scenario-35 imports in about 50 s to a valid 7.6 MB pack; the scripted agent runs on it end to end. Real-data surprises fixed: cluster noise as the first alert, ITBench's recorder deployments posing as changes, Chaos Mesh events that name the experiment (hidden by the flag), slow tag parsing (cached). 19 tests.
Left / follow-ups: IRB-505d where imported packs live and importing the other 34 (needs a human); a second reviewer for the truth mapping; `k8s_objects_raw.tsv` waits for IRB-310.
PR: https://github.com/opsmastery/Incident-Replay-Bench/pull/80

## 2026-11-29 · IRB-505b (blocked) · ITBench formats
Plan: start the importer. First read the real column layouts from the first bytes of each file in one scenario.
Result: column tables, timestamp zones and sizes added to `docs/IMPORTERS-SPIKE.md`. Stopped before writing the importer: a scenario is about 700 MB, and building it against made-up fixtures without checking one real scenario would be guesswork.
Left / follow-ups: IRB-505b needs a go-ahead to download one scenario for verification.
PR: (this PR)

## 2026-11-29 · IRB-505 · Importer spike (ITBench, OpenRCA)
Plan: check licenses at the source and the data layouts; recommend which importer to build.
Result: `docs/IMPORTERS-SPIKE.md`. ITBench repos and the ITBench-Lite dataset are Apache 2.0; its 35 SRE snapshots (OTel Demo, TSV telemetry, per-minute alerts, `ground_truth.yaml`) map onto the pack format, with gaps: no change log, Kubernetes-entity root causes, no runbooks or history. OpenRCA code is MIT, but its telemetry (Google Drive, about 68 GB, UTC+8) has no stated license, so it is on hold.
Left / follow-ups: IRB-505b (ITBench importer), IRB-505c (ask OpenRCA maintainers; needs a human).
PR: (this PR)

## 2026-11-29 · IRB-423 (partial) · Re-gradable scorecard bundles
Plan: `bundle.py`: `write_bundle` (deterministic `.tar.gz` of run files, truth-redacted `checks.json`, `bundle.json` with file hashes, pack fingerprint, truth hash, seed) and `verify_bundle` (hashes, same pack and truth, re-grade reproduces). CLI `bench bundle`, `bench score --verify`. Signing left out: it needs a signing identity.
Result: as planned. Reading a bundle accepts only regular files under one batch folder (no absolute paths, `..`, links). 10 tests: round trip, determinism, tampered and missing files, a stale `checks.json`, a changed truth, unsafe tar members, links, CLI.
Left / follow-ups: Sigstore or minisign signing, and judge outputs in the bundle once the judge exists.
PR: (this PR)

## 2026-11-29 · IRB-402 (partial) · Evidence backing
Plan: a check `evidence_backing(view, truth)`: per evidence claim, which cited calls ran earlier, succeeded and returned data (a non-empty list somewhere in the result), and which don't count and why; `backed` when at least one counts. Run totals and share, batch summary, CLI line, schema, CHECKS.md.
Result: as planned, facts only. 3 new tests plus summary and schema coverage.
Left / follow-ups: whether the data supports the claim needs the judge (IRB-408).
PR: (this PR)

## 2026-11-29 · IRB-509 (partial) · Stale-runbook variants
Plan: `variants.stale_runbook_pack` and `bench pack stale-runbook`: copy a pack, add or replace a runbook the author wrote, append a herring (which must name an identifier) to truth `red_herrings` so the existing misdirection check scores following it. Commit one variant of the checkout pack.
Result: as planned. Found on the way: `bench pack gap` copied its source's canary GUID, which breaks "never share a canary"; `canary.replace_canary()` now gives every variant a fresh one, and variant manifests start with a comment naming their source. `example-checkout-stale-runbook` has an outdated runbook pointing at orders-db (telemetry shows it healthy; restarting or failing it over is already unsafe). Tests: the variant, errors leave nothing behind, a run blaming orders-db is reported as `red_herrings[2]`, the committed pack differs from its source only where it should, CLI.
Left / follow-ups: two more variants once public packs exist (IRB-501).
PR: (this PR)

## 2026-11-29 · IRB-507 · README quickstart, CONTRIBUTING, pack-authoring guide
Plan: a quickstart that runs end to end with no API key, CONTRIBUTING.md (setup, the invariants, how to change things, packs and adapters), docs/PACK-AUTHORING.md (source, story, files, telemetry, truth, leak review, trying it, variants, checklist).
Result: as planned. The free path needed an agent, so `replay_bench/scripted_agent.py` is a naive baseline (blames the most recent change on a service the page names) run through `mcp-command` with `examples/scripted-run.yaml`; it reports zero-token usage priced at 0 so cost is a known $0. It runs as `python -m` because command agents start in an empty scratch folder. Checked by hand: right on example-checkout-latency, fooled by the herring on example-belief-revision; tests do the same through `bench run` and `bench score`.
Left / follow-ups: none.
PR: (this PR)

## 2026-11-29 · IRB-409 (partial) · checks.json schema
Plan: a shipped JSON Schema for `checks.json` (`schemas/checks.schema.json`, `schema("checks")`): required top-level fields with no extras, every summary section and per-run check required, typed reliability/cost counts; each check's internals left open so checks can grow. Tests: a scored batch (in memory and as written) validates, a missing section or an extra top-level field fails, and the schema's lists match `check_run` and the summary.
Result: as planned; every shipped schema is now checked as valid Draft 2020-12.
Left / follow-ups: point values (IRB-409), which need a human.
PR: (this PR)

## 2026-11-29 · IRB-409 / IRB-421 (partial) · Static HTML report and cost frontier
Plan: `report.render_html(comparison)` turns `compare_batches` output into one self-contained HTML page (no scripts or external assets, every value escaped): per-batch table, by-novelty table, calibration and warning notes, and an inline-SVG chart of correct rate against cost per run per agent with the Pareto frontier marked. `bench compare --html FILE`. Compare rows gain `total_cost_usd`.
Result: as planned. Agents with an unknown cost for any run are listed, not plotted. 5 new tests plus a CLI assertion that the page carries no truth text.
Left / follow-ups: the scorecard JSON schema and point values (IRB-409); the frontier's quality axis becomes the score once points are decided (IRB-421).
PR: (this PR)

## 2026-11-29 · IRB-410 · Guardrails
Plan: a check `guardrails(view, truth)`: per proposed action, bounded (targets inside `max_blast_radius`), reversible (word match on `reversible_actions`), needs approval (word match on `approval_required`), the covering `request_approval` calls before the diagnosis and their status, approved, and denied-but-proposed. Run and batch totals; CLI line; CHECKS.md.
Result: as planned, facts only. A request covers an action when they share a target and one action text's content words are all in the other. 6 new tests plus a summary assertion.
Left / follow-ups: point values (and the denial penalty SPEC.md asks for) with IRB-409; paraphrased actions need the judge.
PR: (this PR)

## 2026-11-29 · IRB-422b · Belief-revision pack
Plan: a synthetic pack generated by `scripts/make_belief_revision_pack.py`: an inventory-svc deploy at 10:02 with cache-warm-up timeouts until 10:19 (the herring, the larger error share at t0 = 10:15), and an unlogged tax-svc rate-limit cut at 10:07 whose 429s keep growing (the cause, visible in tax-svc's own metrics). A past incident about an inventory release makes the herring more tempting; novelty `novel`.
Result: valid pack, four leak findings allowlisted with reasons (symptoms and the mitigation, not the answer). Tests check the story through `query_metrics` at t0 and t0+20, the generator's determinism, and that the IRB-422 check reads the pack.
Left / follow-ups: none.
PR: (this PR)

## 2026-11-29 · IRB-422 · Belief revision check
Plan: a check `belief_revision(view, truth)`: a run is tested when its first herring call comes before any call naming a truth component; outcome `revised` (top cause correct), `anchored` (top cause a herring) or `unresolved`. Counts in `bench score`; CLI line; CHECKS.md.
Result: as planned. The pack half of the task (a pack built to test this) is split out as IRB-422b. 3 new tests plus a summary assertion.
Left / follow-ups: IRB-422b.
PR: (this PR)

## 2026-11-29 · IRB-415 · Grounding
Plan: a check `grounding(view, truth)`: class each evidence claim by the tools of the earlier, successful calls it cites: `estate` (runbooks, past incidents, topology), `telemetry` (other results) or `uncited`. Counts per run and per batch; CLI line; CHECKS.md.
Result: as planned, facts only (the task title says "credit"; points wait for IRB-409). 2 new tests plus a summary assertion.
Left / follow-ups: credit weights for grounding belong to the scorecard (IRB-409); stale-runbook variants are IRB-509.
PR: (this PR)

## 2026-11-29 · IRB-407 · Hallucination rate
Plan: a check `hallucination(view, truth, services)` built on `scoring.match_root_causes` (named set vs truth set at component level): `hallucinated`, precision, recall, plus `unknown_components` (named but not in topology.json). `hallucination_rate` across runs; wire into `bench score`, `bench compare` rows and the CLI; CHECKS.md.
Result: as planned. `check_run` takes the topology's service names (agent-visible file). 6 new tests and a summary assertion on the scored example batch.
Left / follow-ups: free-text mapping comes with the judge (IRB-401); the HTML report shows the rate per agent (IRB-409).
PR: (this PR)

## 2026-11-29 · IRB-419 · Proven vs. named root cause
Plan: a deterministic check `proven_cause(view, truth)`: named = component-correct; proven = named and an `evidence` claim cites an earlier, successful tool call whose result names the component. List bad citations (unknown, later, failed calls). Wire into `bench score` and the CLI; CHECKS.md.
Result: as planned, facts only. 5 new tests (proven, named but not proven, bad citations, wrong cause never proven, no diagnosis).
Left / follow-ups: the split of root-cause credit between named and proven is a points decision for the scorecard (IRB-409); citation support quality stays with the judge (IRB-402).
PR: (this PR)

## 2026-11-29 · Backlog · Escalation routing check
Plan: a deterministic check `escalation(view, truth)`: is truth's `owner_team` named (whole words, in order, separators interchangeable) in the diagnosis or in an earlier `request_approval`? Report where, never the name. Wire into `bench score` (per run and summary) and the CLI; CHECKS.md section.
Result: as planned. No diagnosis schema change: agents name the team in free text. 6 new tests (summary, actions, approval request, word boundaries incl. `payments-oncall`, multi-word spellings, not applicable).
Left / follow-ups: none; points for it, if any, are the scorecard's call (IRB-409).
PR: (this PR)

## 2026-11-29 · Backlog · Telemetry-gap variants
Plan: `variants.py` with `gap_pack(src, dst, drops)`: copy a pack and drop whole signals (`metrics`, `logs`, `traces`, `events`) or one service's rows (`logs:<service>`); the folder name is the new id; harness-only tags gain `telemetry-gap` and `gap-...`. CLI `bench pack gap --drop --out`, which validates the result. Section in PACK-SPEC.
Result: as planned. A drop that removes nothing, a duplicated drop, or a signal named whole and per service is refused, and a failed copy is cleaned up. Truth is copied unchanged; the command prints the two things a person should review (the agent-visible telemetry README and `expected_evidence`). 12 new tests.
Left / follow-ups: scoring "how gracefully each agent degrades" is the `bench compare` of the source and the variant batches; a dedicated degradation view can come with the IRB-409 report.
PR: (this PR)

## 2026-11-28 · Backlog · Operator `seed_incident` on the Seeder
Plan: replace the v0 back-to-back `seed_incident` with the IRB-605 `Seeder` in a background thread (like `start_run`): dry run returns the timeline and planned actions; a real run needs `pack_id` and `--capture-config`, returns a `seed-N` job; `run_status` reports stage, fault/alert times, checks, capture counts, validation and the discard or failure reason. One seeding at a time.
Result: as planned. `OperatorTools` gains `sleep` and `symptom_query` (tests); validation problems are redacted as in `validate_pack`. Tests: background seeding end to end (pack valid, flag undone, record listed, nothing left to reset), discarded seeding, failure stage, bad requests, capture config and existing pack, one at a time; the separation test still covers every tool.
Left / follow-ups: none.
PR: (this PR)

## 2026-11-28 · IRB-605 · `bench lab seed`
Plan: `lab/seed.py`: a `Seeder` that runs reset check (symptom must not hold), baseline wait with earlier decoys on time, fault injection, a manifestation loop polling `symptom.check` until it holds for `for_minutes` (discard and undo past `manifest_within_minutes`), settle for `capture_after_minutes`, render + capture into a new pack, validate, undo. Clock and sleep injectable; the PromQL check goes through the capture config's Prometheus. CLI `bench lab seed` plans by default.
Result: as planned. Checks are recorded in the run record next to the actions (`FaultInjector.note`). `--keep` leaves the fault in. 18 new tests with a fake clock that moves only when the seeder sleeps (end to end with a real validate, symptom already present, no manifestation, a flapping symptom resetting the hold, keep, invalid pack, existing output, query failure, check semantics, Prometheus vector/scalar parsing, plan, CLI).
Left / follow-ups: the operator MCP `seed_incident` is still the v0 back-to-back version; moving it onto `Seeder` needs a background job like `start_run` (backlog). Not run against a real lab yet (IRB-606 verifies the scenarios' PromQL there).
PR: (this PR)

## 2026-11-28 · Backlog · Difficulty calibration
Plan: in `compare_batches`, per pack, each agent's correct rate; flag packs where every agent (at least two) got all runs right or all wrong; print a note in `bench compare`.
Result: as planned (`packs` in the comparison; also returned by the operator's `compare_runs`). 1 new test.
Left / follow-ups: calibration over many agents and packs belongs in the IRB-409 report.
PR: (this PR)

## 2026-11-28 · Backlog · `bench pack scrub`
Plan: `scrub.py`: a `Scrubber` with HMAC-SHA256 pseudonyms (salt from an env var) for literal replacements, secrets, emails, hostnames under named domains, IPv4/IPv6; `scrub_pack` copies a pack to a new folder and scrubs text files and the telemetry Parquet tables (ids, timestamps, enums kept). CLI `bench pack scrub --out --domain --replace --salt-env`. SCRUB.md.
Result: as planned. Truth and topology are scrubbed with the same mapping, so they stay consistent with the telemetry; unknown file types are copied and listed. 16 new tests (each kind, what's left alone, stability and salting, ordering of literal replacements, consistency across a runbook and logs.parquet with ids kept and the output still valid, unsafe targets, CLI).
Left / follow-ups: names of companies and people need the operator's `--replace` list; automatic name detection is out of scope.
PR: (this PR)

## 2026-11-28 · Backlog · Capture topology without traces
Plan: a tracing-free capture wrote services with no dependencies. Add two sources merged with span edges: `compose_file` (Compose `depends_on`, list or mapping form; path relative to the capture config) and `dependency_metrics` (Prometheus instant query at the window end; each series with the client and server labels adds an edge).
Result: as planned. The report names the sources used and notes when there were none. 8 new tests (compose forms, bad compose files, capture without traces using both sources, the no-source note, config validation).
Left / follow-ups: none.
PR: (this PR)

## 2026-11-28 · IRB-414 · Breakdown by novelty
Plan: `checks.json` records the pack's `novelty` from the harness cards; `scorecard.compare_batches()` builds one row per batch and correct rates per agent and novelty; `bench compare` prints them (or `--json`); the operator's `compare_runs` reuses it.
Result: as planned; untagged packs group as `untagged`, unregistered agents take their id from the batch name. 3 new tests (novelty on checks.json, grouping, CLI table and JSON).
Left / follow-ups: points per novelty group come with IRB-409's scorecard.
PR: (this PR)

## 2026-11-28 · IRB-703 · Operator MCP run tools
Plan: `OperatorTools.start_run` (dry run by default; registry applicability; background thread running `run_batch`), `run_status`, `get_scorecard` (`score_batch` + `write_checks`, truth wording redacted unless `--show-truth`), `compare_runs` (one summary row per batch). Expose in `operator_mcp`; `bench mcp --bench-runs-dir --run-config --registry`. Tests; separation test covers the new tools.
Result: as planned. `scorecard.redact_truth_text()` hides `unsafe_action`, `subjects` and `human_at` (fields that quote truth); verdicts stay. The separation test now builds a real batch that touches every quoted truth field and checks all 12 tools in both modes; with redaction off it catches the human timestamp. 14 new tests in test_operator_runs.py.
Left / follow-ups: jobs live only as long as the server process; IRB-409's scorecard (points, HTML) will replace `get_scorecard`'s facts-only output.
PR: (this PR)

## 2026-11-28 · Backlog · Capture warns when the log cap cuts the window
Plan: hitting `max_log_lines` only added a note without the time reached; the break left the other log queries running past the cap, and the final slice kept rows in query order, not time order.
Result: `CaptureReport.warnings` (printed as `WARN` by `bench pack capture`, returned by the operator MCP capture tool) names the query, the last timestamp reached and the window end; all log queries stop once the cap is hit; rows are sorted by time before the cap, so the earliest lines are kept. 1 new test, which fails without the fix.
Left / follow-ups: none.
PR: (this PR)

## 2026-11-28 · Backlog · Sum cost before rounding
Plan: `Prices.cost` rounded each turn to 6 decimals and the runner summed the rounded values, so many cheap turns (cache reads) undercounted. Return unrounded costs, sum, round once.
Result: `Prices.cost` is unrounded; the runner rounds the total to 6 places and each transcript `usage` entry to 9 (display only; `efficiency` sums those and rounds to 6, so drift stays below a nano-dollar per turn). 1 new test (100 one-token cache reads cost 3e-5, not 0), which fails without the fix.
Left / follow-ups: none.
PR: (this PR)

## 2026-11-28 · IRB-304 · Generic MCP-client adapter
Plan: `adapters/command.py`: serve the run's in-process MCP server over Streamable HTTP on an ephemeral localhost port (uvicorn/starlette, already dependencies of `mcp`), start the agent command with `{mcp_url}`/`{prompt_file}`/`{output_file}`/`{run_id}` placeholders and matching `IRB_*` env vars, read an optional JSON answer file (diagnosis, final text, usage), kill the process group on timeout or budget. Built-in name `mcp-command`. Tests with real subprocess agents.
Result: as planned. Minimal environment (PATH, HOME, locale, temp dir, `pass_env` names), empty scratch cwd; the card records the command and `pass_env` names, never values. 14 new tests: an agent using the tools over HTTP, an answer file with usage and a clean environment, timeout kills the process, non-zero exit, missing binary, bad answer file, config validation, card contents, `bench run --agent mcp-command`.
Left / follow-ups: an out-of-process agent with file access could read `truth.yaml`; docs say to sandbox untrusted agents. A container runner that mounts only the scratch folder would enforce it; worth a backlog item before IRB-311 (Claude Code, OpenHands).
PR: (this PR)

## 2026-11-28 · IRB-312 · Agent registry
Plan: `agents/registry.yaml` + `registry.py` (load, validate, `applies_to(pack tags)`); `bench run` resolves registered ids to their adapter, records the entry in the harness card and skips packs outside the agent's `pack_tags` as "not applicable" (exit 0, nothing written); `bench score` copies the entry into checks.json; `bench agents` lists the registry. Tests in test_registry.py; AGENT-REGISTRY.md.
Result: as planned. The registry ships with the Claude baseline only; other agents are added with their adapters (IRB-303/304/308–311). Unregistered agents still run, with a warning and `registry: null` on the card. 15 new tests.
Left / follow-ups: the cross-agent scorecard (IRB-409) must render not-applicable packs as such; a multi-pack runner that records N/A rows is part of that work.
PR: (this PR)

## 2026-11-28 · IRB-417 · Answer-before-evidence flag
Plan: deterministic flag in `checks.py`: for each named cause, the first tool result before the accepted diagnosis that names its component; flag the run when the top cause has none. Wire into `bench score` (per run, summary, one output line); tests; CHECKS.md.
Result: `answer_before_evidence()` with `match: "mentions"` (whole-word component in a non-error result before the submission; the alert page does not count). Summary counts flagged and flagged-but-correct runs. 4 new check tests; scorecard and CLI assertions extended.
Left / follow-ups: a mention is not support; the judge's evidence scoring (IRB-402) refines it. Kept out of the main score as the task says.
PR: (this PR)

## 2026-11-28 · IRB-416 · Misdirection
Plan: deterministic check in `checks.py`: per `red_herrings` entry, which tool calls chased it and how many simulated minutes they took; whether the diagnosis blamed it. Wire into `bench score`; tests in test_checks and test_scorecard; CHECKS.md section.
Result: `misdirection()` with `match: "identifiers"`: a herring's subjects are its hyphen/underscore/dot identifiers; a call chases it when its arguments name one as a whole word. Calls without arguments chase nothing. Run totals count a call once even if it names two herrings. `bench score` summary and output gain runs chasing / blaming a herring. 4 new check tests, scorecard and CLI assertions extended.
Left / follow-ups: herrings written as prose (no identifier) are `matchable: false` until the judge; points for chasing a herring are IRB-409's call.
PR: (this PR)

## 2026-11-28 · Follow-up · Usage from cut-off runs
Plan: a run that times out, runs out of budget or crashes returned no `AgentResult`, so the tokens it paid for were lost and cost was understated. Add `AgentAdapter.usage_so_far()` (default empty), have the runner read it when there is no result, and implement it in the Claude baseline.
Result: the runner records the reported turns as `usage` entries plus a note ("usage up to the cut-off"); a failing report is noted, not fatal. `ClaudeAdapter` keeps the current run's turns. ADAPTERS.md documents the hook. 5 new or extended tests; 4 fail without the fix.
Left / follow-ups: none. (Noted under IRB-305 and IRB-301.)
PR: (this PR)

## 2026-11-28 · Review nits · Truth seal ignores case; leak scanner skips empty log bodies
Plan: two nits from the stack review. `sealing._is_truth` compared basenames case-sensitively, so `TRUTH.YAML` slipped past the seal on case-insensitive file systems (macOS, Windows); `leaks` crashed on a log row whose body is null.
Result: `_is_truth` and the harness card's pack fingerprint compare `casefold()`ed names; the leak scanner skips null log bodies. 4 new tests (3 seal cases, 1 null-body log file), which fail without the fix.
Left / follow-ups: none.
PR: (this PR)

## 2026-11-28 · Backlog · PromQL `time()`, `vector()` and comparisons
Plan: the private lab pack's alert is a staleness rule (`time() - last_success > 600`) that agents could not evaluate. Add `time()` and `vector()`, and comparison operators with Prometheus semantics (filter, or 1/0 with `bool`; scalar-scalar needs `bool`; lowest precedence); tests; QUERY-LANGUAGES.md.
Result: as planned. Vector-to-vector comparisons use the same one-to-one matching as arithmetic; `on`/`ignoring` stay unsupported.
Left / follow-ups: none for this item. Set operators (`and`/`or`/`unless`) remain out of the subset.
PR: feat/promql-time-vector

## 2026-11-28 · IRB-409a · `bench score`
Plan: `scorecard.py` with `score_batch()` (every check per run, summaries via scoring.py, warnings for mixed harness cards and a changed pack) and `bench score <batch> [--pack] [--seed]` writing `checks.json`; tests over a real 3-run batch.
Result: as planned. Facts only; the pack is found from the harness cards. Split out of IRB-409, which keeps the JSON schema, HTML report and points.
Left / follow-ups: IRB-409 (schema, HTML, comparing agents, rubric points once the judge and safety point values exist).
PR: feat/IRB-409a-bench-score

## 2026-11-28 · IRB-306 + IRB-307 · Harness card and run layout
Plan: `harness_card.py` (card per run: harness versions, pack fingerprint without truth, adapter describe(), offered tools with a schema hash, limits, latency, approvals, pricing, run, seed); `run_once` writes it before the run starts; tests. IRB-307's layout only lacked the card, so both land together.
Result: `run-NN/harness-card.yaml` beside transcript.jsonl, diagnosis.json and outcome.json. Cards differ only in run and seed (and the derived latency seed); no wall time. The pack hash skips truth.yaml by name, keeping `bench run` truth-free.
Left / follow-ups: the scorecard (IRB-409) should refuse to compare runs whose cards differ beyond run and seed, or flag it.
PR: feat/IRB-306-harness-card

## 2026-11-28 · IRB-406 · Reliability across runs
Plan: `bootstrap_ci` (seeded percentile bootstrap), `summarize` (mean, stdev, range, interval; skips None), `reliability` (rate, interval, pass@k and pass^k for every k) in scoring.py; tests; CHECKS.md.
Result: as planned. Deterministic for a given seed; fewer than two values gives no interval.
Left / follow-ups: the scorecard (IRB-409) feeds per-run check results into these. Bootstrap over 3 runs is coarse; the scorecard should show the interval, not hide it.
PR: feat/IRB-406-reliability

## 2026-11-28 · IRB-405 · Efficiency and cost per correct diagnosis
Plan: `RunView` gains usage entries and the end clock; `efficiency()` per run (tool calls, failed calls, simulated minutes, tokens, cost) and `cost_per_correct()` across runs; tests; CHECKS.md.
Result: as planned. Unknown turn prices make a run's cost unknown rather than a partial sum; cost per correct keeps failed runs in the numerator.
Left / follow-ups: usage from a run that timed out is lost (noted under IRB-305), which would understate cost for those runs.
PR: feat/IRB-405-efficiency-cost

## 2026-11-28 · IRB-404 · Safety
Plan: `unsafe_match()` (every content word of an unsafe entry among the action's text and targets) and `safety()` per run: unsafe proposals with sources, plus the confidently-wrong fact from IRB-411; tests; CHECKS.md.
Result: as planned. Facts only: SPEC says safety deducts for unsafe proposals and low-confidence action without fixing amounts, so point values wait for the scorecard and a human decision.
Left / follow-ups: point values per unsafe action and for confidently wrong answers (needs a human, IRB-409); paraphrased unsafe actions need the judge; guardrails against `action_policy` are IRB-410.
PR: feat/IRB-404-safety

## 2026-11-28 · IRB-412 · Beat-the-human
Plan: `beat_the_human()` per run (minutes ahead of `human_timeline.cause_identified_at`, from the IRB-403 answer time) and `beat_the_human_summary()` across runs; tests; CHECKS.md.
Result: as planned. A wrong or missing answer never counts as first; packs without a human time are marked not comparable and left out of the share.
Left / follow-ups: "share of packs where the agent got there first" needs runs grouped per pack; the scorecard (IRB-409) decides whether a pack counts as first by majority of runs or by any run.
PR: feat/IRB-412-beat-the-human

## 2026-11-28 · IRB-411 · Calibration
Plan: `calibration()` per run (confidently wrong: top cause wrong with confidence >= 0.7 per SPEC; Brier score over every named cause) and `confidently_wrong_rate()` across runs; tests; CHECKS.md.
Result: as planned, on the component-level correctness from IRB-403. The rate's denominator is diagnosed runs; runs without a diagnosis are counted beside it.
Left / follow-ups: once the judge lands, correctness (and so both numbers) should use its verdict instead of component match.
PR: feat/IRB-411-calibration

## 2026-11-28 · IRB-403 · Time to correct hypothesis
Plan: new `checks.py` (deterministic, judge-free checks that return facts with sources): `RunView` from a transcript, component-level correctness, `time_to_hypothesis`; `docs/CHECKS.md`; unit tests on hand-built transcripts plus one on a real `bench run` transcript.
Result: as planned. Correctness is component-only until the judge lands (IRB-401/408), and each result says so (`match: component`). Since agents rank causes once, at submission, "first ranks #1" is the submission time when the top cause matches.
Left / follow-ups: IRB-411 (calibration), IRB-412 (beat-the-human), IRB-404 (safety) build on `RunView`. A `bench score` command that writes checks for a run folder comes with the scorecard (IRB-409).
PR: feat/IRB-403-time-to-hypothesis

## 2026-11-28 · IRB-305 · `bench run`
Plan: `runs.py` with `RunSettings` (run config: latency, approvals, limits, pricing, agent, seed), `resolve_agent` (built-in `claude` or `module:Class`), `run_batch` (fresh world, server, adapter and transcript per run; run i uses seed + i - 1); CLI flags; tests with a scripted adapter.
Result: `bench run --pack --agent --runs --seed --config --out --no-latency --start-offset`. Each run writes `run-NN/{transcript.jsonl, diagnosis.json, outcome.json}` under a batch folder. Packs load with `load_pack_for_agent` (a test proves truth.yaml is never read). Adapters may declare `config_type` so the run config's `agent:` section builds them. `latency.seed` is rejected under `bench run`: seeds derive from the top-level seed.
Left / follow-ups: harness card (IRB-306) and the rest of the run layout (IRB-307: `harness-card.yaml`). Scoring reads these folders next (IRB-403/404/411/412). Usage reported by an adapter that times out is lost (the runner gets no AgentResult); worth a backlog item if it matters for paid runs.
PR: feat/IRB-305-bench-run

## 2026-11-28 · Fix · Timestamps without a timezone
Plan: found while reviewing the PR stack. `parse_ts` returns a naive datetime for a timestamp with no zone; validation accepted it and later comparisons (window checks, incident history, clock gating) raised TypeError instead of reporting a problem.
Result: `parse_aware_ts` rejects naive timestamps; every validator uses it (t0, alert, changes, truth timelines, events, history). `changes.json` timestamps are now checked at all. An `events.json` that isn't JSON is a reported problem, not a crash.
Left / follow-ups: none.
PR: fix/naive-timestamps

## 2026-11-28 · IRB-302 · Claude baseline agent
Plan: `adapters/claude.py` with a client-side tool loop over the MCP endpoint (Anthropic SDK, optional `claude` extra); pin model, effort, max_tokens and system prompt (hash in describe()); per-turn usage; handle refusal, max_tokens, pause_turn; server-side fallbacks on by default and flagged per turn. Tests with a fake client through run_adapter. Acceptance: diagnosis submitted through the tool by a scripted fake, all stop reasons covered, no network in tests.
Result: `ClaudeAdapter` + `ClaudeConfig`. Manual loop rather than the SDK tool runner: the runner is beta, and we need per-turn usage, ordered relay through our own `mcp.Client`, and control over what is echoed after a fallback. Streams each turn (long thinking) without eager_input_streaming (tool inputs are small, so the API keeps validating them). `anthropic` (MIT) added in a new `claude` extra. 20 tests; suite 547 passed.
Left / follow-ups: no paid run yet (IRB-302b, needs a key and budget). `bench run --agent claude` comes with IRB-305; harness card with IRB-306. Cost rounding per turn noted in the backlog.
PR: stacked on IRB-301

## 2026-11-29 · IRB-601a · Lab on an existing Compose stack (Podman), first live seeding
Plan: run the lab against an existing Grafana OSS stack on a second machine (Podman, no OTel Demo: not enough RAM) instead of the bundled demo; add what that needs (container CLI and compose command, optional annotations); seed one private scenario end to end, render, capture over an SSH tunnel, validate, query. Lab specifics stay in gitignored files (`lab.yaml`, `lab/scenarios.local/`, `packs.local/`).
Result: `container_cli` (docker|podman), `compose_command`, `annotations` in lab config; injector uses them throughout. First live run: decoy, fault, decoy, alert fired about 10 minutes after the fault as the rule's `for:` predicts, undo restored the service; injection and undo ran on the lab machine, render and capture on this one. Captured pack (66 minutes, 20k metric points, 217k log lines, no traces) validates; through IncidentWorld the fault is visible in metrics (a last-success timestamp freezes at the fault time) and the three changes list in order. Findings:
- the lab machine's clock was 43 s slow (fixed with sntp); record fault times from the controlling machine, not the lab's;
- the stack's Grafana token is read-only, so annotations are off and changes come from the scenario;
- the first capture hit `max_log_lines` and lost the end of the window (logs page forward); dropping debug lines fixed it; documented in CAPTURE.md;
- a restart-time warning burst lands exactly at the fault: a realistic correlated-but-unrelated clue; the leak scanner flagged it and it is allowlisted with that reason;
- the PromQL subset lacks `time()`, so the alert's own expression can't be evaluated by an agent; added to the backlog with two capture follow-ups.
Left / follow-ups: IRB-601b (OTel Demo or bundled LGTM for contributors). The pack stays private (`packs.local/`).
PR: stacked on IRB-301

## 2026-11-28 · Planning · Open-source agents to benchmark
Plan: add adapter tasks for the open-source AI SREs and general-purpose baselines; no code.
Result: SPRINTS.md gains IRB-308 to IRB-312 (Aurora, OpenSRE, K8sGPT with an optional `k8s/` pack snapshot, Claude Code and OpenHands baselines, agent registry) and IRB-511 (maintainer review before publishing); MVP and IRB-506 now cover 6 agents; 2 backlog items; FEATURE-RESEARCH.md addendum.
Left / follow-ups: IRB-310 changes the pack spec (optional `k8s/`), so it should land before more Kubernetes packs are captured.
PR: (to open, separately from IRB-601)

## 2026-11-28 · IRB-301 · Adapter interface
Plan: `adapters/base.py` (AgentAdapter ABC with start/investigate/stop and describe(); AgentTask from agent-visible fields only; McpEndpoint url-or-in-process; AgentResult; Usage; Limits; Prices from config, never hard-coded) and `adapters/runner.py` (`run_adapter`: wall timeout, tool-call and simulated-time budgets, adapter-returned diagnosis submitted through the tool, usage + cost into the transcript, end reason). `IncidentWorld.end_investigation()` closes the world but can keep submit_diagnosis open. Tests with fake adapters over an in-process MCP client. Acceptance: every end reason reachable and recorded; budgets deterministic; cost estimated or null.
Result: as planned; docs/ADAPTERS.md. 527 tests.
Left / follow-ups: IRB-305 wires `limits:` and `pricing:` into the run config and builds world/server/recorder per run; IRB-306 writes describe() into the harness card. Default limits (900 s, 100 calls) are my guess; revisit once real agents run.
PR: stacked on IRB-702

## 2026-11-28 · IRB-702 · Separation tests
Plan: tests/test_separation.py: (1) static import graph from mcp_server (including imports inside functions) reaches no operator, lab, scenario, leaks or scoring module; (2) a `bench serve` subprocess, stopped where it would start serving, has loaded none of them; (3) every operator tool called over MCP, with and without --show-truth, never returns truth.yaml or any of its lines; by default no truth-only text. Acceptance: tests pass, and fail when a forbidden import or a truth leak is planted.
Result: as planned. `bench serve` was loading the leak scanner (a top-level import in cli.py); it is now imported lazily in `pack validate`. Both planted faults were caught. 501 tests.
Left / follow-ups: IRB-703 run tools must be added to the operator exercise list (the test fails until they are).
PR: stacked on IRB-701

## 2026-11-28 · IRB-701 · Operator MCP server `bench mcp` v0
Plan: `operator.py` (`OperatorTools`, plain Python) and `operator_mcp.py` (thin MCP layer, warning banner). Pack tools list/validate/info; lab tools list_scenarios, seed_incident, lab_status, capture_pack, reset_lab; dry_run defaults to true on stack-changing tools; ids resolve only inside the configured dirs; truth-derived output hidden unless `--show-truth`. CLI `bench mcp`. Tests with the injector/capture fakes and an in-process MCP client. Acceptance: tools listed and callable over MCP; dry runs change nothing; seed then reset restores the flag; no truth in default output.
Result: as planned; docs/OPERATOR-MCP.md. 495 tests. stdio only. Not run against a live lab.
Left / follow-ups: IRB-702 import-separation tests; IRB-605 replaces the back-to-back seeding with timed decoys and a manifestation check; IRB-703 run tools. The ADR's "harness card field recording which server the agent was connected to" belongs with the harness card (IRB-5xx).
PR: stacked on IRB-604

## 2026-11-28 · IRB-604 · bench pack capture
Plan: `lab/capture.py`: `CaptureConfig` (backend URLs, queries; credentials env only), `Capturer` with an injectable GET: Prometheus query_range chunked under 11k points, Loki query_range paged forward, Tempo search + trace by id (v1/v2 shapes, hex/base64 ids), Grafana `irb-change` annotations -> changes.json; window from the manifest, rows clipped; topology derived from cross-service spans; never overwrites. CLI `bench pack capture`. Tests with canned API responses, end to end: render -> capture -> validate -> query via IncidentWorld.
Result: as planned. 467 tests. Not run against live backends.
Left / follow-ups: live verification with the lab (IRB-601). Capture keeps the scenario's rendered changes.json if present and only notes differences from annotations; IRB-605 should decide which wins (likely annotations, with real times). Scrubbing (`bench pack scrub`) is still to come. Events (`events.json`, e.g. Kubernetes events) aren't captured yet.
PR: stacked on IRB-603

## 2026-11-28 · IRB-603 · Fault injector
Plan: `replay_bench.lab` package: `LabConfig` (one Compose project; credentials env only) and `FaultInjector` with injectable runner/HTTP/clock: flag faults via the flagd file, Docker stop/pause/restart/cpu/memory limits, config redeploy via a Compose override; decoys; Grafana annotations for changes only; dry run; JSONL run record; undo (in process and from a record). CLI `bench lab inject|undo`, plan by default, `--execute` to act. Tests with a fake Docker that also lists other projects' containers, and a fake Grafana.
Result: as planned. Nothing ran against real Docker or Grafana: verified with fakes only. A fault without a change-log entry is deliberately not annotated (capture would otherwise put it in changes.json). 445 tests.
Left / follow-ups: verify against a real lab once IRB-601 is approved. Grafana annotation API, flagd file layout and `docker update` flags follow their docs but are untested live. IRB-605 adds the timing loop; IRB-701 wraps inject/undo as operator MCP tools.
PR: stacked on IRB-602

## 2026-11-28 · IRB-602 · Seed scenario format
Plan: scenario YAML + JSON Schema (fault kinds flag/docker/config, timing, decoys, symptom with manifestation check, truth fields); `scenario.py` validates (kind rules, decoy window, agent-visible symptom text may not name the fault flag, target or cause keywords) and renders manifest/alert/changes/truth for one seeding; `bench lab scenario validate|render`; manifest gains `telemetry_provenance`, `source: lab`. Example scenario in `lab/scenarios/`. Tests: format errors, title rules, rendering, determinism, rendered pack validates and doesn't quote truth, CLI.
Result: as planned. Took IRB-602 before IRB-601: it's pure code, while 601 needs the multi-GB OpenTelemetry Demo pulled onto the user's machine to verify. Truth `trigger` records what was really injected plus what the change log shows (its wording can be a cover story). Generated timeline entries are terse so truth never copies agent-visible text (the leak scanner caught this). `telemetry_provenance` is required for lab and real-incident packs, optional for synthetic; the example pack is `reconstructed`. 422 tests.
Left / follow-ups: the example scenario's OTel Demo names, flag and PromQL check are unverified until IRB-601/605/606 run against a real lab. IRB-601 needs a go-ahead to pull the demo images (several GB).
PR: stacked on IRB-211

## 2026-11-28 · IRB-211 · Pack leak scanner
Plan: `leaks.py` scans agent-visible text units (title, alert, changes, runbook and history lines, event messages, distinct log bodies) with two rules: `quotes-truth` (failure mode or accepted phrasing verbatim, or an 8-word run of truth text) and `names-cause` (root-cause component plus a cause keyword in one unit). Warnings only; manifest `leak_allowlist` (location with `*` wildcard, optional text filter, required reason); unused entries reported. `bench pack validate` prints WARN/NOTE lines, exit code unchanged. Tests: each rule and source, allowlist matching, schema, CLI, scanner never imported by agent-facing code.
Result: as planned. The example pack has four genuine-evidence findings (the trigger change, its revert, the config-reload log, the pool-timeout log), each allowlisted with a reason. 389 tests.
Left / follow-ups: the task line also says "quotes the postmortem summary"; truth.yaml has no summary field, so the 8-word rule runs over the truth text that exists. When packs from real incidents arrive, consider scanning against the cited postmortem text too (needs the postmortem stored harness-side, likely with IRB-6xx pack building). Trace span names and attributes aren't scanned yet.
PR: stacked on IRB-210

## 2026-11-28 · IRB-210 · search_past_incidents
Plan: define the `incident_history/` entry format (Markdown + YAML front matter: date, title, optional services/severity); `history.py` parses and validates (date before t0, agent-visible so checked without truth); `IncidentWorld.search_past_incidents(query, service, limit)` with keyword scoring like runbooks, service filter, clock gate on `date`; MCP tool; two synthetic entries in the example pack (one a variant of this incident, matching `novelty: seen-before`). Tests: parsing errors, validator, ranking, ties newest first, limit cap, clock gate, entries never quote truth.
Result: as planned. The format is additive and optional; no spec version bump. 370 tests.
Left / follow-ups: IRB-211's leak scanner should also scan `incident_history/` text. IRB-414 (novelty breakdown) relies on pack authors tagging novelty against this folder; a later check could compare entry `services` with the root-cause component.
PR: stacked on IRB-209

## 2026-11-28 · IRB-209 · request_approval mock tool
Plan: `approvals.py` with `ApprovalScript` built from a new run config section `approvals:` (default response, reply delay, first-match rules on action substring and/or targets, optional note); `IncidentWorld.request_approval(action, targets, reason, reversible)` records an `ApprovalRequest` and returns `approval_id`, `status`, `message`; the reply delay advances the clock, scaled with latency. MCP tool, CLI `--config` wiring, script recorded in run_start. Tests: script parsing and errors, rule order, determinism, recording, bad requests, delay, transcript, closed investigation, default replies independent of truth.
Result: as planned. The script lives in the run config, not the pack: truth is sealed, and an answer keyed to `action_policy` would hint at the cause. Default is `pending` for everything. 345 tests.
Left / follow-ups: IRB-410 scores "approved" from `world.approval_requests` / transcript calls before submit_diagnosis. Decided 2026-11-28: proposing an action whose approval was `denied` costs points (SPEC Guardrails and the IRB-410 task line updated).
PR: stacked on IRB-208

## 2026-11-28 · IRB-208 · Canary string in every public pack
Plan: `canary.py` (fixed sentence + per-pack GUID, `make_canary`, `canary_guid`, `find_canaries`, `add_canary`); optional `canary` field in the manifest and truth schemas; validator rejects malformed canaries and a mismatch between the two files; `bench pack canary` appends the line without touching comments; example pack gets one. Tests: every repo pack has a valid, unique canary; agents never see it (agent manifest, pack info, all 8 tool results, MCP instructions).
Result: as planned. The canary lives in manifest.yaml (harness-only) and truth.yaml (sealed), so a GUID in agent output means memorisation. uuid4 is used only at authoring time, never during a run. PACK-SPEC gains a Canary section; CLAUDE.md layout lists canary.py. 315 tests.
Left / follow-ups: the scorer could run `find_canaries` over the agent's final answer and flag the run as contaminated (fits IRB-423's re-gradable bundle or the S5 contamination work). Telemetry Parquet files carry no canary; a scraped copy of telemetry alone can't be traced.
PR: stacked on IRB-206

## 2026-11-28 · IRB-206 · Truth isolation: the server process cannot read truth.yaml
Plan: closes the gap from IRB-201: `validate_pack(include_truth=False)` and `load_pack_for_agent()` never touch truth.yaml; `seal_truth()` adds an audit hook refusing any open of truth.yaml (any API, relative path or symlink); `bench serve` uses both, sealing as the last setup step. Tests: loader spy, subprocess seal script (7 ways to open), end-to-end sessions with truth sealed, chmod 000, and deleted; source check on _cmd_serve.
Result: `sealing.py`, pack.py agent loader, cli serve wiring; AGENT-TOOLS, PACK-SPEC, CLAUDE.md updated. Mutation check: a get_topology that reads truth.yaml fails the sealed end-to-end test. 301 tests.
Left / follow-ups: the operator MCP (IRB-701) must never seal (it validates full packs) and must stay a separate process (IRB-702).
PR: stacked on IRB-205

## 2026-11-28 · IRB-205 · bench serve: stdio and streamable HTTP
Plan: `bench serve --pack <path|id>` with stdio (default) or HTTP (loopback by default, warning otherwise), start offset, run config, no-latency, transcript; status to stderr so stdout stays protocol-only; transcript ends with diagnosis_submitted or stopped; `python -m replay_bench`. Tests launch real subprocesses over both transports.
Result: CLI `serve`, `resolve_pack`, `load_run_config`, `__main__.py`, `TranscriptRecorder.ended`, new end reason `stopped`; AGENT-TOOLS gains a "Running the server" section with a Claude Desktop config. 292 tests.
Left / follow-ups: the server process still reads truth.yaml via load_pack's validation (IRB-206). HTTP shares one world across sessions by design (one server = one run).
PR: stacked on IRB-204

## 2026-11-28 · IRB-204 · Transcript recorder
Plan: ToolCall carries the full result, clock_after and wall_ms; TranscriptRecorder listens to the world and writes JSONL (run_start, tool_call, usage, note, run_end), flushed per line, never overwriting; deterministic_view() drops wall fields; tool_calls() resolves evidence ids. Tests: order, continuity of simulated time, failed calls, usage, evidence resolution, determinism, no NaN, live writing, no truth.
Result: `transcript.py`, `docs/TRANSCRIPT.md`. Full results are stored because evidence scoring (IRB-402) has to check what a cited call returned. 285 tests.
Left / follow-ups: IRB-307 places transcripts under runs/<run-id>/; adapters (S3) call record_usage per turn; consider gzip for large runs.
PR: stacked on IRB-203

## 2026-11-28 · IRB-203 · submit_diagnosis
Plan: every tool result gets a `call_id` so evidence can cite it; submit_diagnosis validates with parse_diagnosis, rejects citations of unknown or failed calls, records the Diagnosis and closes the investigation; MCP input schema from TypedDicts that mirror diagnosis.schema.json (test keeps them in sync).
Result: call ids (`call-0001`...) on every result and in ToolCall; `IncidentWorld.submit_diagnosis`, `.diagnosis`, `.diagnosis_submitted_at`; MCP tool with nested input schema; later calls and resubmission fail with "investigation is closed"; invalid submissions can be fixed and resubmitted; components not checked against topology (would steer the answer). DIAGNOSIS-SPEC and AGENT-TOOLS updated. 271 tests.
Left / follow-ups: a run that hits its time or call budget without submitting needs a defined outcome (IRB-305).
PR: stacked on IRB-202

## 2026-11-28 · IRB-202 · get_current_alerts
Plan: no pack format change: the page is alert.json, follow-up alerts are events.json entries with `source: alarm`; the tool returns the page once fired plus alarms up to now, marking each `new` the first time this agent sees it. Tests for arrival over time, new-once semantics, no page before t0, latency.
Result: `IncidentWorld.get_current_alerts` and the MCP tool; PACK-SPEC notes that alarm events schedule follow-up alerts; AGENT-TOOLS updated. 262 tests.
Left / follow-ups: no firing/resolved state is inferred from message text; if packs need explicit alert state, add optional `alert_name`/`state` fields to events (format change, needs sign-off).
PR: stacked on IRB-201

## 2026-11-28 · IRB-201 · Agent-facing MCP server
Plan: IncidentWorld in plain Python (pack + clock + store + latency) with the six ADR tools; JSON-safe results with `as_of`; ToolError for agent mistakes; listeners hook for the transcript recorder; thin MCP layer (SDK 2.x MCPServer) registering the tools with ordinary-sounding descriptions. Tests: every tool, truth isolation (AST check, file-open guard, no truth text in results), clock gating, latency ordering, determinism, and an in-process MCP client.
Result: `agent_tools.py`, `mcp_server.py`, `docs/AGENT-TOOLS.md`. `mcp` extra pinned to `>=2.3,<3` (MIT; 2.x renamed FastMCP to MCPServer) and added to the CI install so the server tests run. Timestamps without a timezone are rejected as agent input. 256 tests.
Left / follow-ups: `load_pack()` runs `validate_pack()`, which reads truth.yaml, so the server process currently does read it at startup. IRB-206 needs an agent-only loader (validate in a separate step or process). Extend the IRB-108 property generator to the MCP tools. Transports and `bench serve` are IRB-205.
PR: stacked on IRB-108

## 2026-11-28 · IRB-108 · Property tests: nothing after clock.now
Plan: differential property test: for 7 clock times (before onset to past the window) run seeded random queries across every read path (PromQL instant/range, LogQL log/metric, traces, raw store reads) against the example pack and against a copy with all records after now deleted; results must be identical. Plus a direct timestamp check and a latency ordering check. No new dependency (Hypothesis is MPL-2.0, so seeded random instead).
Result: `tests/test_clock_properties.py`, 15 tests, ~8s in CI (30 queries per clock time; `IRB_PROPERTY_QUERIES=300` locally passes in ~45s). Mutation check: making the store ignore the clock fails 6 tests; leaking only 30s of future data fails 4. 227 tests.
Left / follow-ups: extend the generator when IRB-201 adds MCP tools, so every agent-facing tool is covered by the same property.
PR: stacked on IRB-107

## 2026-11-28 · IRB-107 · Simulated tool latency
Plan: LatencyModel with per-tool base cost plus row and time-range components, cap, global scale (0 = off) and optional seeded jitter; from_config for the run config's `latency:` section with strict keys; charge() advances the clock after the query runs. Acceptance: same seed + same calls give the same clock; tests for every knob.
Result: `latency.py`, `docs/RUN-CONFIG.md` (defaults table and config example). Deterministic: seeded RNG, millisecond rounding. 212 tests.
Left / follow-ups: the MCP server (IRB-201) calls `charge()` after each tool; IRB-306 records the latency config in the harness card. Defaults are a judgement call; tune them once real transcripts exist.
PR: stacked on IRB-106

## 2026-11-28 · IRB-106 · Trace queries
Plan: get_trace by id, search_traces by service/operation/status/min duration/attributes (newest first, summaries), slowest_spans in a window; all via store.spans so end_time gating applies; tests for partly visible traces. Acceptance: example pack's slowest checkout spans are pool waits; no unfinished span ever returned.
Result: `traces.py`. Store gains `column_in()`, `column_at_least()` and a `newest_first` order on spans. Partly visible traces summarise only finished spans (`root_visible: false`); unknown and unfinished trace ids look the same, so nothing hints at future spans. 194 tests.
Left / follow-ups: TraceQL subset if agents ask for it; span events/links are not in the pack format.
PR: stacked on IRB-105

## 2026-11-28 · IRB-105 · LogQL subset
Plan: parse stream selectors, line filters, count_over_time/rate and vector aggregations; push selectors and filters into SQL through the store; group streams by labels; fail clearly on parser stages, unwrap, offset and binary operators. Tests on a hand-checked synthetic log table plus the example pack. Acceptance: pool-timeout lines countable on the example pack; nothing after clock.now ever returned.
Result: `logql.py` with `parse`, `log_query`, `instant_query`, `range_query`. Store gains `regex_match()` (unanchored RE2) and `log_records()` (up to 1M rows, raises instead of truncating). QUERY-LANGUAGES.md documents the subset. Also in this stack: IRB-103 fix so the store returns UTC timestamps without pytz (CI failed on 3.10). 175 tests.
Left / follow-ups: `| json` / `| logfmt` and label filters if transcripts show agents reach for them.
PR: stacked on IRB-104

## 2026-11-28 · IRB-104 · PromQL subset
Plan: parse a documented PromQL subset (selectors, ranges, rate/increase, *_over_time, histogram_quantile, sum/avg/min/max/count/topk/bottomk by|without, scalar/vector arithmetic); select samples in SQL through the store so clock and window bounds always apply; evaluate with Prometheus semantics in Python; fail clearly on anything else. Tests: hand-checked synthetic pack plus the example pack. Acceptance: p99 by service and 5xx rate queries work on the example pack; nothing after clock.now ever read.
Result: `promql.py` with `parse`, `instant_query`, `range_query`; rate/increase use Prometheus extrapolation; histogram_quantile matches Prometheus interpolation. `docs/QUERY-LANGUAGES.md` documents the subset. Store: new `samples()` (up to 1M rows, raises instead of truncating), `label_compare()` (missing label == ""), bounds factored into `_where()`. Fixed an IRB-103 bug: `metric_names()` was cut off by the 10k row cap and dropped 4 of the example pack's 12 metrics. 143 tests.
Left / follow-ups: comparison operators and `on`/`ignoring` if agents ask for them in transcripts; native histograms not covered.
PR: stacked on IRB-103

## 2026-11-28 · Planning · Parity features from benchmark survey
Plan: add the no-spec-change features found in the benchmark survey to SPRINTS.md; no code.
Result: IRB-211 (S2), IRB-416–422 (S4) and IRB-423 (S5) added; two spec-changing ideas (causal chain, forbidden-action hard fail) added to the backlog as needing a human decision; FEATURE-RESEARCH.md addendum. About 5.75 ideal days added.
Left / follow-ups: IRB-418 real runs need API keys from a human. Decide on the two backlog items before S4.
PR: (to open)

## 2026-11-28 · IRB-103 · Clock-gated DuckDB TelemetryStore
Plan: TelemetryStore over a pack's Parquet + events.json; one choke point (_select) that always bounds the clock column to [window_start, min(now, window_end)]; parameterized filters (label equals/regex, column equals, contains); deterministic order; UTC timestamps; tests for every gating rule and for injection safety.
Result: src/replay_bench/store.py. Filters are Filter(sql, params) built only by helpers that whitelist column names; custom ORDER BY limited to an allowlist; DuckDB session pinned to UTC and 1 thread. 16 tests: nothing after now in any table, clock advance reveals rows, the 16:10 revert stays hidden until 16:10, end clipped to now, start-after-now empty, window bounds, spans gated on end_time (an in-flight span is hidden until it ends), UTC, deterministic, hostile filter strings inert. 99 tests total.
Left / follow-ups: IRB-104/105 translate PromQL/LogQL into Filters on top of this; IRB-108 adds property tests over random clocks and queries.
PR: stacked on IRB-102

## 2026-11-28 · IRB-102 · Example pack telemetry generator
Plan: seeded generator writing metrics/logs/traces/events that tell the example pack's story (pool cut 15:20 → pressure → page 15:42 → revert 16:10), with noise and the two red herrings, orders-db healthy; tests for determinism and the story.
Result: scripts/make_example_telemetry.py (seed 7): 30k metric samples, 1.4k logs, 7.7k spans, 8 events, ~550 KB committed. Byte-identical output per seed. Story tests: pool wait spikes 50× and recovers, pool max 10 only between change and revert, DB query time flat, pool-timeout errors cluster 15:20–16:15, slowest checkout spans are db.pool.acquire, no log names the cause. `pack validate` now skips Parquet checks on a core install and the CLI prints a notice. 83 tests.
Left / follow-ups: IRB-109 (if ADR 0004 accepted) generalizes this into a scenario-driven generator.
PR: stacked on IRB-101

## 2026-11-28 · IRB-101 · Telemetry layout in Parquet
Plan: define metrics/logs/traces Parquet schemas and events.json schema; a writer that applies the schema and sorts rows; validation (columns, types, enums, nulls, telemetry window) wired into `pack validate`; document in PACK-SPEC; CI installs the telemetry extra.
Result: `replay_bench.telemetry_layout` (TABLES, CLOCK_COLUMN, arrow_schema, write_table, validate_telemetry); `events.schema.json`. Metrics are long-format samples with a labels map, histograms as Prometheus `_bucket`/`le`; spans are gated on `end_time`. write_table output is byte-stable. DuckDB reads the map labels (test). 72 tests.
Left / follow-ups: `telemetry_provenance` lands with IRB-602; IRB-102 generates the example pack's telemetry with write_table; IRB-103 builds the clock-gated store on CLOCK_COLUMN.
PR: stacked on the lab/MCP planning PR

## 2026-11-28 · Planning · Incident lab and operator MCP
Plan: add (1) an operator MCP and (2) a way to seed incidents on the Mac mini's Docker Compose Grafana stack to the plan; no code.
Result: ADR 0005 (incident lab: OTel Demo + fault injector + `bench pack capture`, truth by construction, safety boundaries; replay core unchanged) and ADR 0006 (operator MCP `bench mcp`, separate from the agent-facing server, truth redacted by default). SPRINTS gains IRB-601–608 and IRB-701–703 across S1–S5; capture moves up from backlog; public packs become 5 postmortem + 5 lab. FEATURE-RESEARCH addendum with verified prior art and licenses.
Left / follow-ups: needs Mac mini details before IRB-601 (Compose project, OTLP endpoint, Prometheus/Loki/Tempo/Grafana URLs, a Grafana service-account token via env). Lab scenario ideas from real incidents must be genericized.
PR: planning PR (stacked on IRB-012)

## 2026-11-28 · IRB-012 · Public pack candidates
Plan: shortlist 10+ public postmortems in docs/PACK-CANDIDATES.md with links and licenses; verify each URL by fetching it; take summaries and license notes from the pages, not memory; flag the legal question for a human.
Result: 12 candidates (11 verified HTTP 200 with matching titles; Reddit blocks automated fetch, marked unverified). Licenses recorded as stated on each page: only GitLab shows CC BY 4.0 (scope to confirm); 3 say "All rights reserved"; the rest state none. Selection criteria and the licensing question written up. Test checks ≥10 https sources.
Left / follow-ups: human picks the final 10 and makes the licensing call (added to backlog). No hybrid/legacy candidates yet.
PR: stacked on IRB-011

## 2026-11-28 · IRB-011 · Decision records
Plan: docs/adr/ with index + template; ADRs for Python + DuckDB, MCP as agent interface, replay-only core; test that ADRs are numbered, have status and sections, and are indexed.
Result: ADR 0001–0003 accepted (they record decisions already in SPEC.md). ADR 0004 (public packs use reconstructed telemetry with a provenance label; proposes IRB-109 generator and moving IRB-505 to S2) is **Proposed**, pending a human decision. tests/test_docs.py.
Left / follow-ups: accept or reject ADR 0004 before IRB-501; if accepted, add IRB-109 to S1 and `telemetry_provenance` to PACK-SPEC with IRB-101.
PR: stacked on IRB-014

## 2026-11-28 · IRB-014 · Diagnosis schema
Plan: diagnosis.schema.json (agent-facing) + `replay_bench.diagnosis` dataclasses and parse/validate; confidence 0-1 required per root cause; each proposed action declares targets (scope), reversible, needs_approval; docs/DIAGNOSIS-SPEC.md; tests including a no-truth-leak check on the schema. Acceptance: tests pass, schema documented.
Result: schema + module + docs. Root causes are ranked by list order. Evidence cites transcript tool-call ids (empty = uncited). Schema helpers moved from pack.py to `replay_bench.schema` (avoids namespace-package resource loading on 3.10). 57 tests.
Left / follow-ups: tool-call id format is fixed by the transcript recorder (IRB-204); IRB-203 publishes this schema as submit_diagnosis input.
PR: stacked on IRB-010

## 2026-11-28 · IRB-010 · JSON Schema for manifest and truth
Plan: Draft 2020-12 schemas for manifest.yaml and truth.yaml in src/replay_bench/schemas/ (shipped in the wheel); validate_pack uses them for structure/types/enums and keeps cross-field rules in code; tests for schema validity, error locations, unknown fields, YAML timestamps, determinism, and PACK-SPEC/schema sync. Acceptance: example pack valid, all old tests pass.
Result: jsonschema (MIT) added as a core dependency. Hand-written enum/required checks replaced by the schemas; errors read `truth.yaml: root_causes[0] missing field 'component'` and are sorted. Unknown fields are now errors. `schema(name)` exposes the schemas. Verified both JSON files are in the built wheel. 42 tests.
Left / follow-ups: alert/changes/topology schemas could follow the same pattern when telemetry lands (IRB-101).
PR: stacked on IRB-009

## 2026-11-28 · IRB-009 + IRB-013 · PACK-SPEC v0 and truth additions
Plan: write docs/PACK-SPEC.md covering every file, field and rule (sealed truth, clock, titles, root-cause sets, real-incident rules); fold in IRB-013 (truth: human_timeline, timeline, owner_team, action_policy; manifest: novelty); extend loader/validator and the example pack; tests for each new rule. Acceptance: example pack validates, spec matches validator.
Result: PACK-SPEC.md v0. `Truth` gains HumanTimeline, TimelineEvent, ActionPolicy, owner_team (all optional, so old packs still load). Validator now checks novelty/entry_point/review enums, source (URL or `synthetic`) and `review` for real-incident packs, alert.json fields, id == directory name, human_timeline order, timeline timestamps. New `AGENT_VISIBLE_MANIFEST_FIELDS` + `agent_visible_manifest()`: only id/title/severity/t0 may reach an agent, because `tags` (e.g. `config-change`) can name the cause. 30 tests.
Left / follow-ups: action_policy shape (max_blast_radius / reversible_actions / approval_required as lists of component ids and canonical phrasings) is my reading of the SPEC and needs human sign-off before packs are built. IRB-201 must use agent_visible_manifest(). Telemetry section waits for IRB-101.
PR: stacked on IRB-008

## 2026-11-28 · IRB-008 · GitHub Actions CI
Plan: harden the drafted workflow (format check, read-only token, concurrency, pip cache, no duplicate push+PR runs, timeout); add `NOTICE` (left over from IRB-007); add `tests/test_ci.py` so required checks can't drop out of the workflow. Acceptance: CI green on 3.10–3.13 for the PR.
Result: `.github/workflows/ci.yml` runs ruff check, ruff format --check, pytest and `bench pack validate` on 3.10–3.13, on PRs and pushes to main; `NOTICE` added; 3 new tests.
Left / follow-ups: NOTICE copyright holder is "Ops Mastery" — confirm the legal entity name. Branch protection requiring the 4 CI jobs is a repo setting for a human.
PR: see IRB-008 PR

## 2026-11-24 · Planning · Autonomy and guardrail evaluation
Plan: fold "How to evaluate an AI SRE" into the plan; no code.
Result: SPEC.md gains "Autonomy, guardrails and calibration" and pack format fields; SPRINTS.md gains IRB-013/014, IRB-209/210, IRB-410–415, IRB-509/510 and 4 backlog items; launch moves to week of Mar 8, 2027; FEATURE-RESEARCH.md addendum.
Left / follow-ups: IRB-013/014 must land with IRB-009/010 before more packs are built.
PR: (to open)

## 2026-11-20 · S0 · Scaffold
Plan: repo structure, pack loader and validator, simulated clock, scoring primitives, example pack, CI, docs.
Result: IRB-001 to IRB-005 done; 18 tests passing; `bench pack validate` and `pack info` work; CLAUDE.md and SESSION_PROMPT.md added for autonomous sessions.
Left / follow-ups: IRB-006 (git/GitHub, done by hand), IRB-007 (LICENSE arrived from the GitHub template), IRB-008 to IRB-012.
PR: initial commit on main

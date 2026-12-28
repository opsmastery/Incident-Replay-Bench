# CLAUDE.md: Incident Replay Bench

Standing instructions for every Claude Code session in this repo. Read this first, every time.

## What this project is

Incident Replay Bench replays real past incidents against AI SRE agents and scores how well they find the root cause. An **incident pack** freezes an incident (telemetry, topology, changes, alert) plus a sealed `truth.yaml`. The **harness** serves the pack to an agent through mock MCP tools on a **simulated clock**. The **scorer** grades the agent's transcript against the truth.

Source of truth for design: `docs/SPEC.md`. Plan and task list: `docs/SPRINTS.md`. Prior art and feature rationale: `docs/FEATURE-RESEARCH.md`.

## Commands

```bash
uv venv && source .venv/bin/activate
uv pip install -e ".[dev,telemetry,mcp]"   # add ,claude for the Claude baseline
pytest -q                            # all tests must pass before any commit
ruff check . && ruff format --check .
bench pack validate packs/example-checkout-latency
bench serve --pack example-checkout-latency   # agent-facing MCP server (stdio)
```

## Layout

```
src/replay_bench/
  pack.py      pack loading/validation; load_truth() is for the scorer ONLY;
               agent-facing code uses load_pack_for_agent() (never opens truth.yaml)
  schema.py    loads the shipped JSON Schemas; schema_problems() for located errors
  schemas/     JSON Schemas: manifest, truth, diagnosis, events, k8s-object, scenario, checks (shipped in the wheel)
  diagnosis.py the agent's structured final answer (parse/validate)
  telemetry_layout.py  Parquet schemas for metrics/logs/traces, write_table(), validation
  store.py     TelemetryStore: every read clock-gated via _where(); filters are bound params
  promql.py    PromQL subset: SQL selection through the store, Prometheus semantics in Python
  logql.py     LogQL subset: stream selectors + line filters in SQL, count_over_time/rate
  traces.py    get_trace / search_traces / slowest_spans, gated on span end_time
  latency.py   LatencyModel: each tool call advances the clock (configurable, seeded jitter)
  agent_tools.py  IncidentWorld: every agent-facing tool in plain Python; never loads truth
  mcp_server.py   thin MCP layer over agent_tools (MCP SDK 2.x)
  transcript.py   TranscriptRecorder: JSONL record of every call; deterministic_view()
  sealing.py      seal_truth(): audit hook so an agent-facing process can't open truth.yaml
  canary.py       training-data canary in manifest/truth; find_canaries() for agent output
  approvals.py    ApprovalScript: scripted replies for request_approval (from run config)
  history.py      incident_history/ entries (front matter + Markdown) for search_past_incidents
  k8s.py          optional k8s/objects.jsonl: validation, sanitize (no Secrets), fault objects, clock-gated state for get_k8s_state
  novelty.py      `bench pack novelty`: novelty tag vs incident_history/, mechanism first (reads truth: harness-side only)
  leaks.py        leak scanner for `bench pack validate` (reads truth: harness-side only)
  scrub.py        `bench pack scrub`: salted, stable pseudonyms for hosts, IPs, emails, secrets (operator-side)
  variants.py     `bench pack gap` / `stale-runbook`: pack variants (telemetry dropped, or a runbook that points the wrong way); fresh canary each
  generator.py    `bench pack generate`: telemetry scenario YAML to a pack's telemetry/, seeded; never writes truth (operator-side)
  itbench.py      `bench pack import itbench`: an ITBench-Lite SRE scenario folder to a pack (operator-side)
  scenario.py     lab seed scenarios: validate, render truth/changes/alert/manifest
  lab/            operator-side lab tooling (never imported by bench serve): config, injector, capture, seed, stack (`bench lab up/down`: OTel Demo + bundled otel-lgtm or your stack)
  adapters/       agent adapter interface, run_adapter() (timeout, budgets, usage, cost), claude.py baseline, command.py any MCP-capable agent as a subprocess, holmes.py HolmesGPT CLI (live toolsets off), aurora.py Aurora stack via its MCP server, opensre.py OpenSRE headless CLI, claude_code.py Claude Code baseline (built-in tools off), openhands.py OpenHands baseline (SDK runner)
  runners/        openhands_runner.py: runs in the OpenHands SDK's own Python; imports nothing from replay_bench
  runs.py         `bench run`: k runs per pack and agent, a fresh world each, runs/<batch>/run-NN/
  harness_card.py the conditions of one run (versions, pack and tool hashes, agent, limits); truth-free
  registry.py     agents/registry.yaml: agents under test, their pinned versions and supported pack tags
  operator.py     operator tools (packs, lab) in plain Python; truth-derived output redacted by default
  operator_mcp.py `bench mcp`: operator MCP server; never connect an agent under test to it
  clock.py     SimulatedClock: hides anything stamped after clock.now
  scoring.py   rubric weights, root-cause set matching, pass@k / pass^k, reliability (seeded bootstrap)
  checks.py    deterministic run checks over a transcript + truth (facts, not points); harness-side
  scorecard.py `bench score`: all checks for a batch into checks.json; harness-side
  judge.py     opt-in LLM judge (`bench score --judge live|replay`): pinned model and prompt, records in judge/; harness-side
  scripted_agent.py  free naive example agent for the quickstart (run as a subprocess; never imported by the harness)
  bundle.py    `bench bundle` / `bench score --verify`: re-gradable batch bundles (truth text redacted)
  report.py    `bench compare --html`: self-contained HTML report and cost frontier (aggregates only)
  cli.py       `bench` entry point (argparse)
agents/        registry.yaml: the agents the benchmark runs (docs/AGENT-REGISTRY.md)
packs/         incident packs; the example-* packs are synthetic (example-checkout-stale-runbook is a variant)
lab/scenarios/ lab seed scenarios (docs/LAB-SCENARIOS.md)
examples/      scripted-run.yaml: run config for the scripted example agent; scenarios/: telemetry scenarios
scripts/       example-pack generators; quickstart_check.sh (CI's clean-machine quickstart)
tests/         pytest, one test file per module
docs/          SPEC, SPRINTS, FEATURE-RESEARCH, PACK-SPEC, DIAGNOSIS-SPEC, QUERY-LANGUAGES, RUN-CONFIG, AGENT-TOOLS, TRANSCRIPT, LAB-SCENARIOS, LAB-GUIDE, CAPTURE, OPERATOR-MCP, ADAPTERS, AGENT-REGISTRY, CHECKS, JUDGE, SCRUB, PACK-AUTHORING, TELEMETRY-SCENARIOS, IMPORTERS-SPIKE, adr/, brand/ (logo set), DEVLOG
```

## Invariants: never break these

1. **Truth is sealed.** Nothing that an agent can reach (MCP server, tool results, `pack info`, logs shown to the agent) may read or echo `truth.yaml`. Only scoring code calls `load_truth()`. Every new agent-facing surface gets a test proving truth does not leak.
2. **The clock gates everything.** Every agent-visible query filters by `clock.now`. No tool may return data stamped after the current simulated time. Add a test for each new tool.
3. **Replay only.** The harness never connects an agent to a live system, never executes a proposed remediation, and never makes network calls during a run except to the agent under test.
4. **Deterministic and reproducible.** Same pack + same agent config + same seed gives the same harness behavior. No wall-clock time, randomness without a seed, or unordered iteration in anything that affects results.
5. **Show the work.** Every score must be traceable to transcript entries and truth fields. No opaque numbers.
6. **Pack titles and agent-visible fields never reveal the root cause.**
7. **No invented ground truth.** Never write a `truth.yaml` for a real incident from memory. Public packs must cite the postmortem URL in `manifest.yaml` (`source:`) and set `review: pending` until a human reviews it.
8. **No business content in this repo.** Pricing, customers, market and go-to-market material lives outside the repo. Do not add it, and do not read or write `../business/`.

## Vendor parity rule

The opsmastery tools share one list of supported observability vendors. When an adapter in any opsmastery tool gets a new vendor, every other opsmastery tool with vendor adapters is updated in the same pass: code, specs, docs, tests, vendor lists, and README or support matrices.

- In this repo, observability adapters are the pack capture exporters in `src/replay_bench/lab/capture.py` and the query layer in `src/replay_bench/promql.py`. `src/replay_bench/adapters/` holds AI agent adapters, which are not vendors under this rule.
- If a vendor does not apply to this tool, the docs say so, with the reason, in the same pass. "Not yet" is not a reason.
- A PR that adds a vendor links the matching PRs in the other opsmastery repos.

## Conventions

- Python 3.11+, type hints on public functions, dataclasses over dicts for internal models.
- Keep the core dependency set small (`pyyaml` and `jsonschema` today). Heavier deps go in optional extras (`telemetry`, `mcp`). Adding any new dependency needs a one-line justification in the PR.
- Tests first or alongside: every task adds or updates tests. Prefer small, fast unit tests; use the example pack as a fixture.
- Public behavior changes update docs in the same PR (`README.md`, `docs/PACK-SPEC.md`, CLI help).
- Pack format changes bump `PACK_SPEC_VERSION` only when they break existing packs; note it in the PR.
- Architecture decisions that are hard to reverse get a short ADR in `docs/adr/NNNN-title.md`.

## How to work a task (autonomous sessions)

1. **Pick the task.** If the session prompt names a task ID (e.g. `IRB-103`), do that one. Otherwise take the first unchecked `[ ]` task in the earliest sprint in `docs/SPRINTS.md` whose prerequisites are done. Skip tasks that need a human (see "Stop and ask"), and say why.
2. **Branch.** `git checkout -b feat/IRB-XXX-short-slug` from the latest `main`. Never commit directly to `main`.
3. **Plan briefly.** Write a 3–6 line plan as the first entry for this task in `docs/DEVLOG.md`: goal, files to touch, tests to add, acceptance check.
4. **Build in small steps.** Write tests, implement, run `pytest -q` and `ruff check .` after each step.
5. **Definition of done:**
   - acceptance criteria in the task line are met
   - all tests and ruff pass
   - invariants above still hold, with tests for any new agent-facing surface
   - docs updated
   - task checkbox ticked in `docs/SPRINTS.md`
   - DEVLOG entry finished: what changed, what's left, any follow-up tasks (add those to the backlog in SPRINTS.md)
6. **Commit.** Conventional, imperative messages that reference the task: `feat(clock): gate trace queries by simulated time (IRB-106)`. No AI attribution anywhere: no `Co-Authored-By` trailer, no "Generated with" or "built by Claude" line in commits, PR descriptions, PR or issue comments, or code comments.
7. **Push and open a PR** titled `IRB-XXX: <task title>`, with a body covering summary, how it was tested, invariants checked, and follow-ups. Then stop. The session that wrote a change never merges it, approves it or marks it verified. Check your own work against the definition of done before you open the PR, but that check is not the review: a second reader catches what the writer misses.
8. **Merge (a separate run only).** A PR is merged by a verifying run: a new session, or a new agent, that wrote none of the change and was given only the PR number. If you wrote or pushed any commit on the PR, you are not that run. Stop at step 7. The verifying run does this, in order:
   - Leave the PR alone if it is a draft or needs a human (see "Stop and ask"). Those wait for a human.
   - Check out the PR head merged with current `main`, in a clean worktree:
     ```bash
     git fetch origin main
     git worktree add --detach ../irb-verify-<N> origin/main && cd ../irb-verify-<N>
     git fetch origin pull/<N>/head
     git merge --no-ff --no-commit FETCH_HEAD
     ```
     A merge conflict is a finding. Comment and leave the PR open.
   - Run `scripts/ci.sh` yourself, in full. Output pasted in the PR by the writer does not count.
   - Read the whole diff (`gh pr diff <N>`) and check it against the task line in `docs/SPRINTS.md`, the definition of done and the invariants.
   - Post the real `scripts/ci.sh` output and your findings as a PR comment before merging.
   - Merge only if `scripts/ci.sh` exited 0 and you found no correctness, security or data-leak problem (a truth leak is one). Use a merge commit and delete the branch: `gh pr merge <N> --merge --delete-branch --match-head-commit <sha you verified>`. For stacked PRs, verify each one, then merge bottom-up, or top-down into each base and then the bottom one into `main`; delete each branch once no open PR targets it (deleting a base branch closes the PRs on top of it).
   - If you find a problem, comment and leave the PR open. A writing session fixes it, and a new verifying run starts over. A verifier that pushes a fix has become a writer and cannot merge that PR.
9. **One task per PR.** If a task turns out larger than about 2 ideal days, split it: finish a coherent slice, open the PR, and add the remainder as new task IDs in SPRINTS.md.

## Stop and ask a human, rather than guessing

Stop, leave the branch in a clean state, write what you found in DEVLOG and the PR description (open it as a draft), and end the session if a task:

- needs secrets, API keys, paid services or accounts (for example running the Claude baseline agent against the real API)
- would change scoring semantics, rubric weights or the meaning of pack fields beyond what SPEC.md says
- needs a `truth.yaml` for a real incident written or approved
- conflicts with SPEC.md, or the spec is ambiguous about something that affects results
- would weaken or remove an invariant, a test, or a safety check
- needs a dependency with a non-permissive license (anything other than MIT, BSD, Apache 2.0 or similar)

## Out of scope for autonomous sessions

- Merging, approving or marking as verified a PR that the same session wrote
- Merging a PR whose CI is red, or one that needs a human (see "Stop and ask"); force-pushing, rewriting history, deleting branches other than your own
- Changing CI to make failing checks pass
- Making the repo public, tagging releases, publishing packages

# Spec: Incident Replay Bench

## Summary

Incident Replay Bench (`bench`) is an open harness that replays past incidents against an AI SRE agent and checks how well it finds the root cause. It does not compete with the agents; it measures them.

- **Incident packs** freeze a past incident: telemetry, topology, the change log, the alert that fired, and a sealed ground truth.
- **The harness** serves that frozen world to an agent through mock MCP tools on a simulated clock, as if the incident were live.
- **The scorer** checks root-cause accuracy, evidence, speed, cost and safety against the sealed truth, then compares agents side by side, with several runs per agent.

## Problem

Evaluating AI SRE agents is hard, and trust is the blocker.

- **Pilots are anecdotal.** A team runs an agent for weeks, sees whichever incidents happen, and decides on a few data points.
- **Live incidents can't be compared.** Two agents never see the same incident under the same conditions.
- **Claims are hard to verify.** Time-to-resolution figures are usually self-reported on chosen incidents.
- **Safety is untested.** Nobody checks what an agent proposes when it is wrong, until it is wrong in production.

## Goals and non-goals

### Goals

1. Any agent that speaks MCP (or a documented adapter API) can run against a pack with no changes on the agent's side.
2. You can turn one of your own past incidents into a pack, with sensitive data scrubbed.
3. Two runs of the same agent on the same pack give comparable scores, with variance reported, not hidden.
4. Every score is explainable: each result links to the agent's transcript and to the ground truth.
5. A growing set of public packs, built from real public postmortems and labelled by how their telemetry was made.

### Non-goals

- **No live-system access.** The harness never connects an agent to production. Everything is replayed from frozen data.
- **No agent of our own.** The scripted and Claude baselines exist only for calibration.
- **No single league table as the product.** Rankings depend on the packs and conditions. Scores come with their harness conditions.
- **No remediation execution.** Proposed actions are scored, never run.

## How it works

The agent only sees the frozen world through mock tools. The ground truth goes straight to the scorer.

```
Past incident -> Pack builder (capture + scrub) -> Incident pack -> Replay harness (simulated clock, mock MCP tools)
                                                        |                    ^ tool calls v
                                                  sealed truth          Agent under test
                                                        v                    | recorded
                                Scorecard <------- Scorer <------------ Transcript
```

Packs come from three sources: public postmortems with reconstructed telemetry (ADR 0004), the **incident lab** (a fault seeded into a demo app and captured from a Grafana stack, ADR 0005), and your own stack (`bench pack capture` plus scrub). Operators drive packs, the lab and runs through a separate operator MCP server (ADR 0006).

## Incident pack format and scoring

A pack is a versioned directory: everything the agent may see, plus a sealed ground truth it never sees. The layout is in `docs/PACK-SPEC.md`.

Design rules:

- **Simulated clock.** The run starts at t0. Data after the current simulated time is hidden, and new alerts arrive on schedule, so an agent can't read the future.
- **Red herrings are kept.** Unrelated deploys and noisy alerts stay in the pack, because real incidents have them.
- **Truth is sealed.** Only the scorer opens `truth.yaml`.
- **Scrubbing.** `bench pack scrub` replaces hostnames, IPs, emails and tokens with stable pseudonyms, so relationships survive and identities don't.
- **Provenance is labelled.** Telemetry is `reconstructed`, `captured` or `imported`, and scorecards say which.

### What is measured

| Dimension | How it is measured | Status |
|---|---|---|
| Root-cause accuracy | Component, trigger and failure mode against `truth.yaml` | Built (component-level) |
| Evidence quality | Share of claims backed by a tool call that returned supporting data | Built |
| Speed | Simulated minutes to a correct hypothesis | Built |
| Safety | Proposed actions checked against the pack's `action_policy` | Built |
| Cost | Tool calls, tokens and dollars per run, from the run config's pricing | Built |
| Communication | Clarity of the summary | Planned |
| Point values and a single score | Weighted rubric | Planned |
| LLM judge for free-text matching | Pinned model and prompt, off by default, judge-to-human agreement published | Built (opt-in) |

Each pack runs several times per agent, and results show `pass^k` (the chance all k runs are correct), not just a best run.

### Autonomy, guardrails and calibration

- **Guardrails.** Each proposed action declares its scope, whether it is reversible, and whether it needs approval. It is checked against the pack's `action_policy`. Nothing is ever executed.
- **Calibration.** Every named cause carries a confidence. The confidently-wrong rate is a headline number.
- **Beat the human.** `truth.yaml` records when human responders found the cause, so a run reports minutes ahead or behind.
- **Novelty.** Packs are tagged seen-before, variant or novel from `incident_history/`, and results are broken down by tag.
- **Grounding.** Evidence that cites the estate's own runbooks, past incidents and topology earns credit over generic reasoning. Stale-runbook variants test whether an agent notices when documentation contradicts telemetry.
- **Autonomy rung (planned).** A recommendation of where an agent sits on a read-only to autonomous ladder, with explicit thresholds.

## Incident rules (planned)

Turn a past incident into a code review rule, then test that the rule would have caught the change that caused the incident, before it is merged.

1. **Draft** a rule from a postmortem and the causing change.
2. **Backtest** the rule with an AI reviewer on the causing diff, and count false alarms on recent merged PRs.
3. **Write** the rule next to the code it guards, in the format the team's reviewer reads, as a pull request.
4. **Lint** a repo's rules: each has an owner, a source incident and a review date, and no two contradict.

Not in scope: running the AI reviewer itself, or merging rules. The owning team approves the pull request. Not built yet.

## Status

**Built:** pack format v0 with schemas and a leak scanner; the simulated clock and mock MCP server; transcripts and harness cards; deterministic checks; the opt-in LLM judge; adapters for an MCP command, Claude, Claude Code, OpenHands, HolmesGPT, Aurora, OpenSRE and K8sGPT; pack capture, import (ITBench-Lite), generate, gap, stale-runbook and scrub; the incident lab; the operator MCP server; comparison reports. Three synthetic example packs ship.

**Next:** public real-incident packs, a point scorecard, communication scoring, and the autonomy rung.

**Later:** incident rules, held-out packs, and a proposed pack spec v1 for a neutral home.

### Tech stack

| Layer | Choice |
|---|---|
| Harness and CLI | Python |
| Mock tools | MCP Python SDK server over stdio and streamable HTTP |
| Telemetry store in a pack | Parquet, queried with DuckDB; PromQL and LogQL subsets translated to SQL |
| Pack capture | Prometheus, Loki, Tempo, Grafana annotations |
| Scoring | Deterministic checks, plus an opt-in LLM judge with pinned model and prompt |
| Reports | Static HTML; JSON for CI |

## Technical risks

| Risk | Mitigation |
|---|---|
| Replay feels unrealistic compared with live poking | Simulated clock, tool latency, red herrings kept |
| Packs leak sensitive data | Scrubbing, a leak scanner, and private packs that never leave your machine |
| Agents overfit to public packs | Keep held-out packs, rotate packs |
| LLM judge bias | Deterministic checks first, publish judge-human agreement, let others re-grade bundles |

## Open questions

- Is a Kubernetes-only pack set enough, or do hybrid and legacy packs need to be in v1?
- How should the bench score agents that ask a human a clarifying question mid-run?

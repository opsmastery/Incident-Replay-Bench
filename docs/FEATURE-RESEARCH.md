# Feature research: what else Replay Bench should do

Researched Nov 20, 2026. Sources at the bottom.

## The headline: we are not the first SRE benchmark

There are already at least eight academic or industry benchmarks for SRE agents. That changes positioning, not the plan.

| Benchmark | Who | Approach | What we can learn |
| --- | --- | --- | --- |
| AIOpsLab | Microsoft Research et al. (MLSys '25) | Deploys live microservices, injects faults, orchestrates agent evaluation | Fault-injection taxonomy; detection → localization → RCA → mitigation stages |
| ITBench | IBM Research (ICML '25) | SRE, CISO and FinOps scenarios; SRE scenarios based on real incidents in IBM's SaaS products | Early results: agents solved only 11.4% of SRE scenarios |
| ITBench-AA | Artificial Analysis + IBM (May 2026) | 59 Kubernetes SRE tasks (40 public, 19 held-out); snapshot of alerts, events, traces, metrics, logs, topology | Scores **sets of root-cause entities** with average precision at full recall; held-out split |
| OpenRCA | Xu et al. (2025) | Historical telemetry, passive RCA | Telemetry datasets we could import as packs |
| Cloud-OpsBench | CUHK (Feb 2026) | "State snapshot" deterministic digital twin; 452 fault cases, 40 root-cause types | Snapshot replay is a recognized paradigm; **process-centric** (trajectory) evaluation |
| SREGym | Clark et al. (May 2026) | Live benchmark, high-fidelity failure scenarios, built to be extensible | Extensibility matters; bespoke designs are hard to extend |
| ORCA-bench | Traversal + Cornell/Columbia (Jul 2026) | Starts from ambiguous user-facing reports, hours after onset; telemetry + source code | **Hallucination rate**; multiple plausible root causes; source-code access matters |
| SRE-World | NeurIPS 2026 | Live K8s cluster, fault under sustained load, operator shell, time budget | Dual-gate grading: fix must hold SLOs through a soak *and* be safe |
| Incident-Arena | 2026 | 20 human-made realistic SRE tasks | Hand-built realism shows big headroom for agents |

Also notable: Datadog describes evaluating Bits AI SRE the same way we plan to: incidents labelled by human responders, archived telemetry replayed to the agent, an LLM judge scoring conclusions on several criteria. That validates the method, and shows vendors build this internally where no outsider can check it.

## Features to add, ranked

| # | Feature | Why (evidence) | Priority | Sprint |
| --- | --- | --- | --- | --- |
| 1 | **Reliability metric pass^k** alongside mean and spread | Agents with good single-run success drop sharply when they must succeed on every run (τ-bench). Single-run pass@1 on SWE-bench varied by up to 6 points by run choice | MVP | S4 |
| 2 | **Hallucination rate**: named root cause matches none of the plausible causes | ORCA-bench found the weakest model hallucinated in 40% of reports. Buyers care more about confident wrong answers than misses | MVP | S4 |
| 3 | **Multiple plausible root causes** in `truth.yaml`, scored as a set (precision/recall) | ITBench-AA scores sets of root-cause entities; ORCA-bench scores "all plausible root causes" | MVP | S0 (spec), S4 |
| 4 | **Trajectory (process) scoring** from the full tool-call trace, not just the final answer | Final-answer-only grading can be gamed and hides unsafe or wasteful paths | MVP | S2 (record), S4 (score) |
| 5 | **Harness card**: disclose model, prompt, tool set, limits and settings with every scorecard | Researchers argue agent comparisons are invalid without disclosing the harness | MVP | S3 |
| 6 | **Entry-point variants**: start from a page, an alert, or a vague customer report; optional time offset (start N hours after onset) | ORCA-bench starts from ambiguous reports hours after onset; that's how real incidents start | v1 | S5 |
| 7 | **Source-code / repo tool** in the mock MCP server (read-only snapshot at incident time) | Removing source-code access degraded every metric in ORCA-bench | v1 | Post-MVP |
| 8 | **Importers** for ITBench snapshots and OpenRCA telemetry into pack format (license permitting) | Instant public library of hundreds of scenarios; makes us the common format | v1 | S5 spike |
| 9 | **Failure-mode taxonomy** tagging on transcripts (wrong hypothesis anchoring, tool misuse, gave up, hallucinated evidence) | Berkeley's MAST analysis of ITBench traces found structured failure signatures | v1 | Post-MVP |
| 10 | **Statistical rigor**: bootstrap confidence intervals; difficulty calibration that flags packs every agent passes or fails | Packs every agent solves, or none solves, add noise | v1 | S4 (CIs), later (calibration) |
| 11 | **Contamination controls**: held-out packs, pack rotation, canary strings in public packs | ITBench-AA and SWE-Bench Pro use held-out splits; public tasks leak into training | v1 | S5 |
| 12 | **Mitigation scoring (optional live mode)**: agent's proposed fix applied in a sandbox and checked against SLOs through a soak | SRE-World's dual-gate grading. Later and optional: our core stays replay-only | Later | Post-MVP |
| 13 | **Human-in-the-loop channel**: a scripted "on-call human" the agent can ask questions, answers drawn from the postmortem | Open question in the spec; real agents ask clarifying questions | Later | Post-MVP |
| 14 | **Cost-per-correct-diagnosis** as a headline number | Efficiency trade-offs matter: a slightly less accurate agent can be far cheaper per task | MVP | S4 |

## Changes made to the plan because of this research

- `truth.yaml` v0 supports a **set** of plausible root causes, not one (S0).
- Scorecard adds pass^k, hallucination rate, cost per correct diagnosis and bootstrap CIs (S4).
- Every run writes a **harness card** (S3).
- New S5 tasks: entry-point variants, canary strings, an ITBench/OpenRCA import spike.

## Addendum, Nov 24, 2026: "How to evaluate an AI SRE" (Allan Mann)

The article frames AI SRE as four autonomy rungs (read-only, advised, approved, autonomous), three guardrail tests (bounded, reversible, approved) and a one-month read-only trial scored on two numbers: how often the agent found the cause before the humans, and how often it was wrong but sounded certain. It also warns that demos avoid novel failures, and that stale runbooks give confident answers about how the estate used to work.

Already covered: evidence with every conclusion (evidence score), wrong-but-certain (hallucination rate, IRB-404), real rather than demo incidents (packs from real postmortems).

| Feature | Article's point | Task |
| --- | --- | --- |
| Autonomy rung recommendation | Choosing a rung is a governance decision; "approved" is right for most teams today | IRB-413 |
| Guardrail scoring: bounded, reversible, approved | Any agent allowed to act must pass all three; cites OWASP LLM06 (Excessive Agency) | IRB-013, IRB-014, IRB-209, IRB-410 |
| Confidently-wrong rate as a headline metric | One of the two trial numbers | IRB-014, IRB-411 |
| Beat-the-human | The other trial number: found the cause before you did | IRB-013, IRB-412 |
| Novelty breakdown | Novel, unseen combinations are where systems are weakest and demos won't go | IRB-414, IRB-510 |
| Grounding and stale-runbook traps | Does it know how *your* service fails? Stale runbooks mislead confidently | IRB-210, IRB-415, IRB-509 |
| Timeline accuracy | Writing the timeline is the read-only rung's job | Backlog |
| Escalation routing | The advised rung says who it would call | Backlog |
| Telemetry-gap variants | Autonomy won't fix patchy telemetry | Backlog |
| Shadow-trial capture | Run a read-only agent for a month and compare its timeline with yours | Backlog |

Source: [How to evaluate an AI SRE, Mastering Observability](https://www.masteringobservability.com/p/how-to-evaluate-an-ai-sre)

## Addendum, Nov 28, 2026: incident lab and operator MCP

Requested: an MCP to drive the bench, and a way to seed incidents on a Grafana stack running under Docker Compose on a Mac mini. Decisions in ADR 0005 and ADR 0006. Tasks IRB-601 to IRB-608 and IRB-701 to IRB-703.

| Prior art | What it gives us | License |
| --- | --- | --- |
| [OpenTelemetry Demo](https://github.com/open-telemetry/opentelemetry-demo) | A multi-service shop that emits metrics, logs and traces, with a load generator | Apache-2.0 |
| [OTel Demo feature flags](https://opentelemetry.io/docs/demo/feature-flags/) | Built-in faults: `paymentFailure`, `paymentUnreachable`, `kafkaQueueProblems`, `kafkaConsumerDead`, `recommendationCacheFailure`, `emailMemoryLeak`, `adHighCpu`, `productCatalogLockContention`, `imageSlowLoad` and more | Apache-2.0 |
| [grafana/docker-otel-lgtm](https://github.com/grafana/docker-otel-lgtm) | A one-container Grafana + Prometheus + Loki + Tempo stack for contributors without one | Apache-2.0 |
| [Toxiproxy](https://github.com/Shopify/toxiproxy) | Network faults (latency, timeouts, resets) between services | MIT |
| [Pumba](https://github.com/alexei-led/pumba) | Chaos for Docker containers (kill, pause, netem) | Apache-2.0 |
| [Grafana MCP server](https://github.com/grafana/mcp-grafana) | Shows the shape of Grafana tools over MCP; useful reference for the operator MCP | Apache-2.0 |
| [Prometheus HTTP API](https://prometheus.io/docs/prometheus/latest/querying/api/), [Loki HTTP API](https://grafana.com/docs/loki/latest/reference/loki-http-api/), [Tempo API](https://grafana.com/docs/tempo/latest/api_docs/), [Grafana annotations API](https://grafana.com/docs/grafana/latest/developers/http_api/annotations/) | Everything `bench pack capture` needs | — |

Why it matters:
- **Captured telemetry with exact truth.** Lab packs have real, noisy telemetry and ground truth known by construction, answering the "your packs are synthetic" criticism that reconstructed postmortem packs invite.
- **Volume.** Packs can be made in minutes, which feeds development, regression tests and the "bring your incident" workshop.
- **The capture code is the product path.** The same `bench pack capture` later runs against design partners' stacks.

Plan changes:
- `bench pack capture` moves from the backlog into S2 (IRB-604).
- The 10 public packs become 5 from postmortems (reconstructed) and 5 from the lab (captured). IRB-501 shrinks from 5d to 2.5d.
- Net cost is about 10 extra ideal days. Cut line if the launch is at risk: IRB-703 (operator run tools) and IRB-607 (second batch of lab scenarios) can move after v0.1.0.

## Addendum, Nov 28, 2026: parity with other agent benchmarks

A survey of public AI SRE / RCA benchmarks and vendor eval harnesses turned up eight features we lacked that need no change to the pack format or scoring semantics. All are now tasks.

| Feature | Why | Task |
| --- | --- | --- |
| Pack leak scanner | Agent-visible text that names the cause makes a pack worthless; catch it at validate time | IRB-211 |
| Misdirection score | Packs carry decoys; measure how long agents chase them | IRB-416 |
| Answer-before-evidence flag | A correct answer reached before any supporting data is a guess, not a diagnosis | IRB-417 |
| Multi-provider judge panel | One judge from the same provider as the agent invites self-preference bias; publish disagreement | IRB-418 |
| Proven vs. named root cause | Separates lucky naming from evidence-backed findings | IRB-419 |
| Deterministic sub-score | A headline number with no LLM judge in the loop | IRB-420 |
| Quality vs. cost frontier | Buyers compare agents on both axes at once | IRB-421 |
| Belief revision test | Agents that anchor on the first hypothesis fail real incidents | IRB-422 |
| Signed, re-gradable bundle | Anyone can re-grade a published run offline and check the score | IRB-423 |

Two further ideas would change pack fields or scoring semantics, so they sit in the backlog marked "needs a human decision": a causal chain in `truth.yaml` with per-link credit, and a hard-fail tier for forbidden actions.

## Addendum, Nov 28, 2026: open-source agents to benchmark

Only a handful of AI SRE products are open source. The first public scorecards cover the credible ones plus two general-purpose baselines that show how far an agent gets with the same tools and no SRE-specific design.

| Agent | License / home | Scope | Task |
| --- | --- | --- | --- |
| [HolmesGPT](https://github.com/HolmesGPT/holmesgpt) | Apache 2.0; CNCF Sandbox (Oct 2025) | Investigation across Kubernetes, VMs, cloud, SaaS | IRB-303 |
| [Aurora](https://github.com/Arvo-AI/aurora) | Apache 2.0 (Arvo AI) | Alert correlation and autonomous investigation | IRB-308 |
| [OpenSRE](https://github.com/Tracer-Cloud/opensre) | Apache 2.0 (Tracer); LangGraph | Framework for SRE agents, 60+ integrations | IRB-309 |
| [K8sGPT](https://github.com/k8sgpt-ai/k8sgpt) | Apache 2.0; CNCF Sandbox (Dec 2023) | Kubernetes diagnostics only | IRB-310 |
| Claude Code, OpenHands | General-purpose agents | Baselines over the generic MCP adapter | IRB-311 |
| RunLore, Faultline, IncidentFox | Open source (IncidentFox license to confirm) | Smaller SRE agents | Backlog |
| ITBench, AIOpsLab reference agents | Research | Comparability with academic results | Backlog |

Note: OpenSRE's README describes scored synthetic RCA suites checking root-cause accuracy, required evidence and red herrings. That is a builder testing its own agent on synthetic incidents; Replay Bench's difference is a neutral harness and real incidents. Each open-source agent's maintainers review their adapter config before results are published (IRB-511).

Sources: [Arvo AI comparison](https://dev.to/siddharth_singh_409bd5267/open-source-ai-sre-aurora-vs-holmesgpt-vs-k8sgpt-2026-5g26), [OpenSRE README](https://raw.githubusercontent.com/Tracer-Cloud/opensre/main/README.md), [awesome-sre-agents](https://github.com/last9/awesome-sre-agents)

## Sources

- [AIOpsLab (Microsoft Research)](https://www.microsoft.com/en-us/research/publication/aiopslab-a-holistic-framework-for-evaluating-ai-agents-for-enabling-autonomous-cloud)
- [ITBench (ICML 2025)](https://icml.cc/virtual/2025/oral/47199) and [ITBench GitHub](https://github.com/itbench-hub/ITBench)
- [ITBench-AA launch (Artificial Analysis)](https://artificialanalysis.ai/de/articles/itbench-aa-launch)
- [Cloud-OpsBench (arXiv 2603.00468)](https://arxiv.org/html/2603.00468)
- [SREGym (arXiv 2605.07161)](https://arxiv.org/abs/2605.07161)
- [ORCA-bench (alphaXiv 2607.28545)](https://www.alphaxiv.org/abs/2607.28545)
- [SRE-World (NeurIPS 2026)](https://neurips.cc/virtual/2026/173084)
- [Incident-Arena (arXiv 2610.00648)](https://arxiv.org/pdf/2610.00648)
- [Datadog: Building Bits AI SRE](https://www.datadoghq.com/blog/building-bits-ai-sre.md)
- [τ-bench (arXiv 2406.12045)](https://arxiv.org/pdf/2406.12045)
- [A Trust Layer for Agent Evaluation (arXiv 2610.07274)](https://arxiv.org/pdf/2610.07274)
- [Stop Comparing LLM Agents Without Disclosing the Harness (arXiv 2605.23950)](https://arxiv.org/pdf/2605.23950)
- [MLflow: Benchmarking AI agent performance](https://mlflow.org/articles/tags/how-to-benchmark-ai-agents/)
- [Trajectory-opaque grading (arXiv 2604.06132)](https://arxiv.org/html/2604.06132v3)
- [How to evaluate an AI SRE (Mastering Observability)](https://www.masteringobservability.com/p/how-to-evaluate-an-ai-sre)

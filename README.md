# Incident Replay Bench

Replay real past incidents against AI SRE agents and score how well they find the root cause.

> Status: pre-alpha (Sprint 0). Not ready for use yet.

An **incident pack** freezes a past incident: telemetry, topology, changes, the alert that fired, and a sealed ground truth. The **harness** serves that frozen world to an agent through mock MCP tools on a simulated clock. The **scorer** grades root-cause accuracy, evidence, speed, safety and cost, across several runs per agent.

## Quick start

```bash
uv venv && source .venv/bin/activate
uv pip install -e ".[dev]"
pytest
bench pack validate packs/example-checkout-latency
bench pack info packs/example-checkout-latency
```

The pack format is specified in [docs/PACK-SPEC.md](docs/PACK-SPEC.md).

Replay a pack against an agent (needs the `mcp` and `telemetry` extras, plus `claude` for the Claude baseline, which calls the paid API on every run):

```bash
uv pip install -e ".[telemetry,mcp,claude]"
bench agents                        # the agents in agents/registry.yaml
bench run --pack example-checkout-latency --agent claude --runs 3 --config run.yaml
bench score runs/<batch-folder>     # deterministic checks into checks.json
bench compare runs/<batch> runs/<batch>  # several batches side by side, by pack novelty
```

Run config: [docs/RUN-CONFIG.md](docs/RUN-CONFIG.md). Adapters: [docs/ADAPTERS.md](docs/ADAPTERS.md). Agent registry: [docs/AGENT-REGISTRY.md](docs/AGENT-REGISTRY.md).

## Layout

```
src/replay_bench/   pack loader, simulated clock, scoring, CLI
packs/              incident packs (example-checkout-latency is synthetic)
tests/              pytest suite
docs/SPEC.md        technical spec
docs/SPRINTS.md     sprint plan and task list
docs/FEATURE-RESEARCH.md   prior art and features to add
```

## Principles

- **Replay only.** Agents never touch a live system.
- **Truth is sealed.** Only the scorer reads `truth.yaml`.
- **Show the work.** Every score links back to the transcript and the truth.
- **Report variance.** Several runs per agent; pass^k, not just a best run.

## License

Apache 2.0. See `LICENSE`.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/irb-logo-dark.svg">
    <img src="docs/brand/irb-logo-light.svg" alt="irb" height="96">
  </picture>
</p>

# Incident Replay Bench

Replay real past incidents against AI SRE agents and score how well they find the root cause.

> Status: pre-alpha. The harness, the deterministic checks and an opt-in LLM judge work.
> Point values and public real-incident packs are still to come. See
> [known limitations](docs/limitations.md) before you rely on a score.

An **incident pack** freezes a past incident: telemetry, topology, changes, the alert that fired, and a sealed ground truth. The **harness** serves that frozen world to an agent through mock MCP tools on a simulated clock. The **scorer** grades root-cause accuracy, evidence, speed, safety and cost, across several runs per agent.

## Quick start

See [docs/INSTALL.md](docs/INSTALL.md) for requirements and [docs/QUICKSTART.md](docs/QUICKSTART.md) for what each step prints.

Install, check the example pack, and replay it against a free scripted agent (no API key,
no cost):

```bash
uv venv && source .venv/bin/activate
uv pip install -e ".[dev,telemetry,mcp]"
bench pack validate packs/example-checkout-latency
bench pack info packs/example-checkout-latency      # what an agent may learn; never truth

bench run --pack example-checkout-latency --agent mcp-command \
    --config examples/scripted-run.yaml --runs 3
bench run --pack example-belief-revision --agent mcp-command \
    --config examples/scripted-run.yaml --runs 3
bench score runs/<batch-folder>                     # deterministic checks into checks.json
bench score runs/<batch-folder> --judge live        # opt-in LLM judge (paid; docs/JUDGE.md); --judge replay re-grades offline
bench compare runs/*/ --html report.html            # side by side, plus an HTML report
```

The scripted agent (`src/replay_bench/scripted_agent.py`) is a naive baseline: it blames
the most recent change on a service the page names. It gets the first pack right and falls
for the planted red herring in the second, which is the point: the bench tells
investigation from guessing.

### Replay a real agent

- **Any MCP-capable agent**: `--agent mcp-command` starts it as a subprocess pointed at
  the run's MCP server ([docs/ADAPTERS.md](docs/ADAPTERS.md)).
- **The Claude baseline**: `uv pip install -e ".[claude]"`, then `--agent claude` with a
  run config ([docs/RUN-CONFIG.md](docs/RUN-CONFIG.md)). It calls the paid API on every run.
- **Open-source SRE agents**: `--agent holmesgpt`, `--agent aurora` and `--agent opensre`
  run HolmesGPT, Aurora and OpenSRE against the replay tools with their live integrations
  off (install the pinned versions yourself; [docs/ADAPTERS.md](docs/ADAPTERS.md)).
- **K8sGPT**: `--agent k8sgpt` runs K8sGPT's rule-based analyzers over a pack's
  Kubernetes snapshot through a read-only fake API on 127.0.0.1. No model, $0 per run;
  packs tagged `kubernetes` with `k8s/objects.jsonl` only ([docs/ADAPTERS.md](docs/ADAPTERS.md)).
- **General-purpose baseline**: `--agent claude-code` runs Claude Code with its built-in
  tools off and a fixed, published prompt ([docs/ADAPTERS.md](docs/ADAPTERS.md)), and
  `--agent openhands` runs an OpenHands SDK agent the same way. Both call a paid model API
  on every run.
- **Interactively**: `bench serve --pack example-checkout-latency` serves the agent tools
  over stdio for an MCP client such as Claude Desktop.

`bench agents` lists the registered agents ([docs/AGENT-REGISTRY.md](docs/AGENT-REGISTRY.md)).
What the checks measure: [docs/CHECKS.md](docs/CHECKS.md).

### Write a pack

The format is specified in [docs/PACK-SPEC.md](docs/PACK-SPEC.md); the how-to is
[docs/PACK-AUTHORING.md](docs/PACK-AUTHORING.md). To seed incidents on a demo app or your
own stack and capture them as packs, see the lab guide, [docs/LAB-GUIDE.md](docs/LAB-GUIDE.md).
To contribute, see [CONTRIBUTING.md](CONTRIBUTING.md).

## Layout

```
src/replay_bench/   pack loader, simulated clock, scoring, CLI
examples/           run config for the free scripted agent
packs/              incident packs (the example-* packs are synthetic)
tests/              pytest suite
docs/                guides, command reference (docs/commands/), reference, limitations
docs/SPEC.md         technical spec
```

Docs: [install](docs/INSTALL.md), [quickstart](docs/QUICKSTART.md), [commands](docs/commands/README.md), [configuration reference](docs/reference.md), [known limitations](docs/limitations.md).

## Principles

- **Replay only.** Agents never touch a live system.
- **Truth is sealed.** Only the scorer reads `truth.yaml`.
- **Show the work.** Every score links back to the transcript and the truth.
- **Report variance.** Several runs per agent; pass^k, not just a best run.

## License

Apache 2.0. See `LICENSE`.

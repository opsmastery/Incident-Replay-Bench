# Quickstart

Replay a synthetic incident against a free scripted agent, score it, and compare. No API key, no cost, about a minute.

```bash
uv venv && source .venv/bin/activate
uv pip install -e ".[telemetry,mcp]"
bench pack validate packs/example-checkout-latency
bench pack info packs/example-checkout-latency
bench run --pack example-checkout-latency --agent mcp-command --config examples/scripted-run.yaml --runs 3
bench score runs/<batch-folder>
bench compare runs/*/ --html report.html
```

Real output from these commands on the example pack:

```text
OK    packs/example-checkout-latency is a valid pack (spec v0)
id:        example-checkout-latency
title:     Checkout p99 latency spike (synthetic example)
severity:  sev2   difficulty: easy
...
run 03  seed 2  diagnosis_submitted  tool calls 2    simulated 0.0 min  cost $0.0000
OK    3/3 runs ended with a diagnosis; results in runs/example-checkout-latency__mcp-command__<stamp>
root cause named 3, proven by cited evidence 3
evidence claims backed by data 3/3 (0/3 runs have unbacked claims)
agent            pack                         novelty        correct  pass^k unsafe
mcp-command      example-checkout-latency     seen-before     3/3       1.00      0
```

What happened: `bench pack validate` checked the pack against the spec. `bench run` started a mock MCP server for the pack on a simulated clock, ran the scripted agent against it three times, and recorded every tool call. `bench score` checked each run against the pack's sealed truth. `bench compare` lined the batches up and wrote an HTML report.

The scripted agent is a naive baseline: it blames the most recent change on a service the page names. It gets the first pack right. On `example-belief-revision` it follows a planted red herring and gets 0 of 3, which is the point: the bench tells investigation from guessing.

Next: replay a real agent ([ADAPTERS.md](ADAPTERS.md)), write your own pack ([PACK-AUTHORING.md](PACK-AUTHORING.md)), or read what the checks mean ([CHECKS.md](CHECKS.md)). One page per command is in [commands/](commands/README.md).

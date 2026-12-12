# Known limitations

Read these before you rely on a score. irb is pre-alpha.

## What exists

- Three synthetic example packs ship in the repo. There are no public real-incident packs yet.
- There is no PyPI package, no tagged release, and no signed archive. Install from source ([INSTALL.md](INSTALL.md)).
- CI runs on Linux with Python 3.10 to 3.13. macOS and Windows are untested in CI. Windows is not supported.

## Scoring

- Correctness is component-level: did the agent name the right component and cause. There is no point-value scorecard yet.
- The LLM judge is opt-in, paid and off by default. Without it, free-text conclusions are not graded for quality.
- `pass^k` over 3 runs is a small sample. Treat a difference between two agents on one pack as a hint, not a ranking.
- The scripted baseline is deliberately naive. It is a floor, not a competitor.

## Packs

- Packs are small and mostly synthetic or lab-captured. Telemetry from a demo app is not a real business. Scorecards label provenance as `reconstructed`, `captured` or `imported`.
- Imported ITBench-Lite scenarios keep the source's ground truth and may differ from your environment.
- The PromQL and LogQL support is a subset ([QUERY-LANGUAGES.md](QUERY-LANGUAGES.md)). An agent that uses a query the subset rejects gets an error, as it would from a strict backend.
- A pack is only as good as its truth. A second reviewer should check `truth.yaml` before a pack is used to compare agents ([CONTRIBUTING.md](../CONTRIBUTING.md)).
- Training-data leaks are possible: canaries help detect them but cannot prove an agent never saw an incident.

## Agents

- Adapters exist for `mcp-command`, `claude`, `claude-code`, `openhands`, HolmesGPT, Aurora, OpenSRE and K8sGPT. Each needs its own install at a pinned version, and some call a paid API on every run.
- K8sGPT runs only on packs tagged `kubernetes` that carry a Kubernetes snapshot.
- Results depend on the harness conditions: prompt, tools offered, limits, latency. They are recorded in the harness card. Compare agents only under the same conditions.

## Lab

- `bench lab` acts on containers in the configured Compose project. Review the plan before `--execute`.
- The lab seeds faults in a demo app, so incidents are realistic but not real.

## Reporting a gap

Open an issue with your version, the command and what you saw. Use synthetic or scrubbed data only. Never attach a real pack, transcript or token.

# Contributing

Thanks for helping. Incident Replay Bench is only useful if its scores can be trusted, so
most of this page is about the rules that keep them trustworthy.

## Set up

```bash
uv venv && source .venv/bin/activate
uv pip install -e ".[dev,telemetry,mcp]"
pytest -q
ruff check . && ruff format --check .
```

Python 3.10 or later. CI runs the tests on 3.10 to 3.13, plus ruff and CodeQL.

## The rules that matter

1. **Truth is sealed.** Nothing an agent can reach (the MCP server, tool results,
   `bench pack info`, anything shown to the agent) may read or echo `truth.yaml`. Only
   scoring code calls `load_truth()`. A new agent-facing surface needs a test proving truth
   does not leak.
2. **The clock gates everything.** Every agent-visible query filters by the simulated
   `clock.now`. A new tool needs a test that it returns nothing stamped later.
3. **Replay only.** The harness never connects an agent to a live system and never runs a
   proposed remediation.
4. **Deterministic.** Same pack, agent config and seed give the same harness behavior: no
   wall-clock time, unseeded randomness or unordered iteration in anything that affects
   results.
5. **Show the work.** Every number traces back to transcript entries and truth fields.
6. **No giveaways.** Pack titles and agent-visible text never reveal the root cause.
7. **No invented ground truth.** Never write `truth.yaml` for a real incident from memory.

The full list is under "Invariants" in [CLAUDE.md](CLAUDE.md); the design behind them is in
[docs/SPEC.md](docs/SPEC.md).

## Making a change

- Branch from `main`; one change per pull request.
- Add or update tests with the change. Prefer small, fast unit tests; the example packs
  are the fixtures.
- Update the docs in the same pull request when behavior changes (`README.md`, the
  relevant `docs/*.md`, CLI help).
- Keep the core dependencies small (`pyyaml`, `jsonschema`). Heavier ones go in optional
  extras. A new dependency needs a one-line reason in the pull request and a permissive
  license (MIT, BSD, Apache 2.0 or similar).
- Changes to scoring semantics, rubric weights or the meaning of pack fields need a
  maintainer's agreement first: open an issue before writing code.
- A hard-to-reverse design decision gets a short ADR in `docs/adr/`.
- Commit messages are imperative and say what changed: `feat(clock): gate trace queries
  by simulated time`.

## Contributing a pack

Read [docs/PACK-AUTHORING.md](docs/PACK-AUTHORING.md). In short: a public postmortem with
a license that allows it, every truth field traceable to that postmortem, `review: pending`
until a second reviewer approves, a canary, and a clean `bench pack validate`. Don't name
companies, customers or people the public source doesn't.

## Contributing an agent adapter

Most agents that can talk to an MCP server need no code: the `mcp-command` adapter starts
them as a subprocess ([docs/ADAPTERS.md](docs/ADAPTERS.md)). Add the agent to
`agents/registry.yaml` with a pinned version ([docs/AGENT-REGISTRY.md](docs/AGENT-REGISTRY.md)).
Runs against paid model APIs cost money; say so in the pull request, and never commit keys.

## Vendor parity rule

The opsmastery tools share one list of supported observability vendors. When an adapter in any opsmastery tool gets a new vendor, every other opsmastery tool with vendor adapters is updated in the same pass: code, specs, docs, tests, vendor lists, and README or support matrices.

- In irb, the observability adapters are the pack capture exporters in `src/replay_bench/lab/capture.py` (Prometheus, Loki, Tempo, Grafana) and the query layer in `src/replay_bench/promql.py`. The agent adapters in `src/replay_bench/adapters/` connect AI agents, not vendors, and are not covered by this rule.
- If a vendor does not apply to this tool, the docs say so, with the reason, in the same pass. "Not yet" is not a reason.
- A PR that adds a vendor links the matching PRs in the other opsmastery repos.

## Reporting a problem

Open an issue with the command you ran, what you expected and what happened. If you find a
way for an agent to see truth or future telemetry, please report it privately as
[SECURITY.md](SECURITY.md) describes: it invalidates scores. Everyone taking part follows the
[code of conduct](CODE_OF_CONDUCT.md).

When you change the README quickstart, keep `scripts/quickstart_check.sh` in step: CI runs it
on a clean machine and fails if it breaks or takes longer than 15 minutes. Notable changes go
in [CHANGELOG.md](CHANGELOG.md) under Unreleased.

# Security policy

## Reporting a vulnerability

Please don't open a public issue. Report it privately through GitHub: the repository's
**Security** tab, then **Report a vulnerability**, or email security@opsmastery.dev. You'll
get an acknowledgement within three working days and a first assessment within ten.

Include the version (`pip show incident-replay-bench`), the command you ran and what you
saw. Leave API keys, real telemetry and unredacted packs out of the report; a synthetic
reproduction is enough.

**Benchmark-integrity problems count as security problems.** If you find a way for an agent
under test to read `truth.yaml`, see telemetry stamped after the simulated clock, or reach a
live system, report it privately the same way: it invalidates scores, and publishing it
before a fix lets anyone game the benchmark.

## Supported versions

Only the latest release, pre-releases included, gets fixes until `v1.0.0`.

## What the harness touches

Incident Replay Bench is built so that an agent under test can't reach anything real, and
can't learn the answer from the harness:

- **Replay only.** During a run the harness serves a frozen pack. It never connects an agent
  to a live system, never executes a proposed remediation, and makes no network calls except
  to the agent under test (ADR 0003).
- **Truth is sealed.** The agent-facing server installs a Python audit hook that refuses to
  open `truth.yaml`; only scoring code reads it. Every agent-facing surface has a test that
  truth does not leak. The operator server (`bench mcp`) redacts truth-derived fields unless
  `--show-truth` is passed, and must never be connected to an agent under test.
- **The clock gates every query.** No tool returns data stamped after the simulated `now`;
  property tests check this for every table.
- **Agents get a minimal environment.** A command agent runs as a subprocess in an empty
  scratch folder with only `PATH`, `HOME`, locale, a temp dir and the variables its run
  config names in `pass_env`.
- **Credentials come from the environment** (for example `ANTHROPIC_API_KEY`,
  `GRAFANA_TOKEN`, `PROMETHEUS_TOKEN`, `IRB_SCRUB_SALT`), never from flags or files, and are
  never written to a pack, a transcript, a harness card or a bundle.
- **Operator tools that touch real systems are separate.** `bench pack capture` and
  `bench lab` read Prometheus, Loki, Tempo and Grafana, and the lab injects faults into a lab
  stack you configure. None of them is importable by `bench serve`.
- **Imported data is untrusted.** `bench pack import` parses downloaded datasets without
  executing them (`ast.literal_eval`, never `eval`). Keep downloads in their own folder.
- **Packs can carry sensitive data.** A pack captured from a real estate holds its
  telemetry: run `bench pack scrub` before sharing one, and treat bundles and transcripts
  like the pack they came from.

## Release integrity

There are no releases yet. Before `v0.1.0`, releases will be built in CI and their checksums
published with the release notes.

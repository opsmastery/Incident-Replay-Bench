# 0001. Python for the harness, Parquet + DuckDB for pack telemetry

Status: Accepted
Date: 2026-11-28

## Context

The harness must serve agents, talk MCP, run judges and ship as a CLI that SREs can install. The agents we evaluate (HolmesGPT, in-house agents, LLM SDK-based agents) and their tooling live mostly in Python. Packs hold hours of metrics, logs and traces that the mock tools must query quickly, filtered by a simulated clock, with no server to run. Packs also have to be portable files that can be versioned, scrubbed and copied into air-gapped environments.

## Decision

- Write the harness, scorer and CLI in **Python 3.11+** (the floor was raised from 3.10 on Dec 28, 2026). Keep the core dependencies small (`pyyaml`, `jsonschema`) and put heavy ones in extras.
- Store pack telemetry as **Parquet** files (OTLP-shaped metrics, logs and traces; layout in IRB-101).
- Query them in-process with **DuckDB** (the `telemetry` extra). PromQL and LogQL subsets are translated to SQL, and every query carries a `timestamp <= clock.now` predicate.

## Consequences

- No database server: a pack is a directory, and `pip install` is the whole setup. This works on-prem and air-gapped.
- DuckDB and pyarrow are large wheels, so they stay out of core. Validating a pack doesn't need them.
- We own a PromQL/LogQL-to-SQL translator. It will only ever cover a subset, which must be documented, and unsupported queries must fail clearly rather than return wrong data.
- Python is slower than Go or Rust, but replay workloads are small (one incident at a time), so speed isn't the bottleneck.

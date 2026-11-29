# 0005. An incident lab seeds real faults to create captured packs

Status: Accepted
Date: 2026-11-28

## Context

Public packs built from postmortems need reconstructed telemetry (ADR 0004), which is honest but synthetic. Buyers and critics will want packs with **real telemetry**: messy, high-cardinality, with true noise. We also need a fast, repeatable way to make many packs for development, regression tests and the "bring your incident" workshop, without waiting for real incidents.

We have a Mac mini running a Grafana observability stack under Docker Compose. Fault-injecting demo apps already exist: the [OpenTelemetry Demo](https://github.com/open-telemetry/opentelemetry-demo) (Apache 2.0) ships [built-in fault flags](https://opentelemetry.io/docs/demo/feature-flags/) such as `paymentFailure`, `kafkaQueueProblems`, `recommendationCacheFailure` and `productCatalogLockContention`.

## Decision

- Add an **incident lab** (`bench lab`, optional `lab` extra) that runs the OpenTelemetry Demo next to an existing Grafana stack (or a bundled [grafana/otel-lgtm](https://github.com/grafana/docker-otel-lgtm) for contributors who have none).
- A **seed scenario** (YAML, schema-validated) declares:
  - the fault: a demo flag, a Docker action (stop, pause, restart, CPU or memory limit) or a config change redeploy, plus its timing;
  - decoy changes (red herrings), recorded as Grafana annotations just like the real change;
  - the expected symptom, which a **manifestation check** verifies in the captured data before the pack is kept;
  - the truth fields (root cause, trigger, unsafe actions, action policy). These are known **by construction**, so `truth.yaml` is generated, not written from memory.
- **`bench pack capture`** reads Prometheus, Loki and Tempo through their HTTP APIs, plus Grafana annotations for `changes.json`, and writes a pack in the PACK-SPEC layout with `telemetry_provenance: captured` and `source: lab`. The same capture code later serves design partners' real stacks.
- The lab is a **pack-creation tool, not part of a run.** The replay harness never talks to the lab, and the lab never runs during `bench run`. ADR 0003 (replay-only core) is unchanged.

## Safety boundaries

- The lab only acts on its own Compose project, named in config, and refuses to touch any other container.
- It works through the local Docker context or `DOCKER_HOST` set explicitly. There's a dry-run mode, and every action is logged to the scenario run record.
- Grafana and stack credentials come from environment variables only and are never written into a pack or the repo.
- Captured packs go through the same scrubbing as buyer packs (`bench pack scrub`) before they're published.

## Consequences

- We gain realistic packs with genuine telemetry and exact ground truth, which makes a strong launch story.
- Lab incidents happen in a demo app, not a real business, and the scorecard must label them so. They complement postmortem packs; they don't replace them.
- Live seeding isn't perfectly repeatable (timing jitter, load generator variance), but the **captured pack is frozen**, so replay stays deterministic (invariant 4).
- The OpenTelemetry Demo needs several GB of RAM. The Mac mini must have room for it alongside the stack.
- Scenario ideas may come from incidents we have worked, but only as generic failure patterns, never with a company, customer or person named.

# Lab guide

This guide walks through running the incident lab end to end:

1. set up a machine and a stack
2. point the lab at it
3. write a scenario
4. seed an incident and capture it as a pack

It also covers capturing a pack from your own stack without the lab. The reference docs
hold the details: [LAB-SCENARIOS.md](LAB-SCENARIOS.md) for the scenario format, the
injector and the seeding loop, and [CAPTURE.md](CAPTURE.md) for capture. The design is in
[ADR 0005](adr/0005-incident-lab.md).

**What the lab is for.** The ten public packs come from ITBench imports and postmortems
(docs/PACK-CANDIDATES.md), so you don't need the lab to use the benchmark. The lab is for:

- **private packs** from your own systems and failure patterns
- **demos**
- **packs whose truth is known by construction**, because you caused the fault

## 1. The machines

The lab uses two machines. One can play both roles.

- **The lab machine** runs the stack: an instrumented app, plus Prometheus, Loki,
  optionally Tempo, and Grafana. An always-on desktop such as a Mac mini works well.
- **The controlling machine** runs `bench`. It injects faults over the container CLI, and
  it captures through the stack's HTTP APIs, directly or over an SSH tunnel. It's often
  your laptop.

### Resources

| Part | Memory | Notes |
| --- | --- | --- |
| Grafana stack (Prometheus, Loki, Tempo, Grafana) | about 2–4 GB | depends on retention and how much the app logs |
| Bundled `grafana/otel-lgtm` (option B) | about 1 GB in use, 2 GB limit | measured with the core demo after a few minutes; grows with retention |
| OpenTelemetry Demo, core (`compose.yaml`) | about 1.5 GB in use, 4.2 GB of limits | 20 containers, including the load generator (up to 1.5 GB) |
| OpenTelemetry Demo, full (adds `compose.full.yaml`) | about 1 GB more | Kafka, accounting and fraud-detection; needed for the Kafka flags |
| Your own small app instead | whatever it uses | the first live seeding used an existing app on a machine without room for the demo |

Measured on an Apple M5 laptop under Docker Desktop: the core demo plus the bundled stack
used 2.5 GB across 21 containers. Give Docker's VM at least 6 GB for core plus bundled, and
8 GB for the full demo. The sum of the containers' limits is what the VM must be able to hold
at worst.

- **Disk:** a seeding keeps the stack busy for about 80 minutes. A captured pack is
  usually tens of MB, but the stack's own storage grows faster. If the lab machine has a
  separate data volume, put the stack's volumes and your private packs there, not on the
  system drive.
- **Retention:** Prometheus and Loki must keep at least the pack's whole window (baseline
  plus time to alert plus capture). A few hours is enough.
- **Clock:** sync the lab machine's clock (NTP). In the first live seeding the lab
  machine's clock ran 43 seconds slow. Fault and alert times are recorded on the
  controlling machine, so a skewed lab clock shifts the telemetry against the truth.

## 2. The stack

**Option A: a stack you already run.** Any Compose project with an instrumented app works,
under Docker or Podman. The first live seeding (IRB-601a) used this path.

**Option B: the OpenTelemetry Demo, started by `bench lab up`.** The
[OpenTelemetry Demo](https://github.com/open-telemetry/opentelemetry-demo) is a shop of a
dozen services with a load generator. Its fault flags (`paymentFailure`,
`kafkaQueueProblems`, `productCatalogLockContention`, ...) are the lab's `flag` faults.
`bench lab up` starts it and sends its traces, metrics and logs to a Grafana stack:

- **bundled** (the default): `grafana/otel-lgtm`, one container with Prometheus, Loki,
  Tempo and Grafana, started in the same Compose project. Its ports are on 127.0.0.1 only:
  Grafana 3000, Prometheus 9090, Loki 3100, Tempo 3200.
- **external**: a stack you already run. The demo's collector sends OTLP/HTTP to the
  `otlp_endpoint` you give, and your capture config points at your stack's URLs. Everything
  the demo emits lands in that stack, so don't point it at a stack whose contents matter to
  something else.

```bash
git clone --branch 3.1.0 https://github.com/open-telemetry/opentelemetry-demo ../opentelemetry-demo
```

```yaml
# lab.yaml
compose_project: otel-demo
annotations: false                   # true needs a Grafana service account token (Editor)
stack:
  demo_dir: ../opentelemetry-demo    # relative to this file
  demo_version: "3.1.0"              # image tag; default is the checkout's .env (latest)
  backend: bundled                   # or external, with otlp_endpoint
  # demo_files: [compose.yaml, compose.full.yaml]   # Kafka, accounting, fraud-detection
  # otlp_endpoint: http://lab-machine.local:4318      # external: reachable from the containers
```

```bash
bench lab up --config lab.yaml               # the plan: files it writes, the compose command
bench lab up --config lab.yaml --execute     # first run pulls about 20 images
bench lab down --config lab.yaml --execute   # stop; add --volumes to delete the stack's data
```

The demo checkout is never edited. `up` writes three files into `.lab-runtime/` (git-ignored,
next to `lab.yaml`):

- the collector's extras layer (the demo's own seam for this), adding one OTLP/HTTP exporter
  to its traces, metrics and logs pipelines;
- a Compose overlay that mounts it and, for the bundled backend, adds the `lgtm` service;
- an env file with the pinned image tag, read after the demo's `.env` and `.env.override`.

With a `stack` section the lab config works out `compose_files`, the env files in
`compose_command`, `flagd_file` and (bundled) `grafana_url` itself, so `bench lab inject`,
`seed` and `undo` act on exactly what `up` started. Leave `compose_files` out of the config.
Only the demo's `compose.yaml` and `compose.full.yaml` are accepted: its observability file
(Jaeger, OpenSearch, its own Prometheus and Grafana) would replace the exporters the lab adds.

In the bundled stack, Prometheus has the collector's span metrics
(`traces_span_metrics_calls_total` and the duration histogram, by `service_name`) and each
service's own metrics; Loki labels streams by `service_name`; Tempo holds the traces. A
capture config for it:

```yaml
prometheus_url: http://127.0.0.1:9090
loki_url: http://127.0.0.1:3100
tempo_url: http://127.0.0.1:3200
grafana_url: http://127.0.0.1:3000
metrics:
  - query: '{__name__=~"traces_span_metrics_.*", service_name!=""}'
logs:
  - query: '{service_name=~".+"}'
traces:
  - query: '{ status = error }'
```

Tested on the M5 laptop with demo 3.1.0 (core) and `grafana/otel-lgtm` 0.42.0: all three
signals arrived within two minutes of start, and `paymentFailure` at 50% pushed the example
scenario's check (checkout's error ratio) from no data to 5.8% within three minutes. The demo
reports `service.version` 3.0.0 at that tag; the images are 3.1.0.

Before going on, check three things:

- **Metrics:** Prometheus has your services' metrics, with a service label such as
  `service_name`.
- **Logs:** Loki has their logs.
- **Grafana:** it opens, and you have a service account token. **Editor** lets the lab
  write change annotations. **Viewer** is enough for capture, but turn annotations off,
  as described below.

## 3. Point the lab at it

Two config files, both git-ignored, live next to your checkout. Credentials are never
written in them.

```yaml
# lab.yaml: which Compose project the lab may touch (docs/LAB-SCENARIOS.md)
compose_project: otel-demo
compose_files: [/path/to/opentelemetry-demo/docker-compose.yml]
flagd_file: /path/to/opentelemetry-demo/src/flagd/demo.flagd.json
grafana_url: http://localhost:3000
container_cli: docker              # podman under Podman
compose_command: [docker, compose] # [podman, compose] under Podman
annotations: true                  # false with a read-only Grafana token
```

```yaml
# capture.yaml: where the telemetry is (docs/CAPTURE.md)
prometheus_url: http://localhost:9090
loki_url: http://localhost:3100
tempo_url: http://localhost:3200   # leave out without a trace backend
grafana_url: http://localhost:3000
metrics:
  - query: '{__name__=~"http_server_.*|process_cpu_.*", service_name!=""}'
logs:
  - query: '{service_name=~".+", level!="debug"}'
traces:
  - query: '{ status = error }'
```

```bash
export GRAFANA_TOKEN=...            # and PROMETHEUS_TOKEN / LOKI_TOKEN / TEMPO_TOKEN if your stack needs them
```

Keep everything about a private stack in git-ignored places:

- `lab.yaml` and `capture.yaml`
- scenarios in `lab/scenarios.local/`
- packs in `packs.local/`
- run records in `runs/`

That way its hostnames, service names and logs never reach the repo.

**The lab acts on one Compose project only.** Every container action looks the service
up by the project's Compose label and refuses anything outside it. If the Compose file needs
variables that are normally set by a Makefile, set them in the shell that runs `bench lab`,
because config faults recreate the target through Compose.

**Remote stacks.** If the stack only listens on the lab machine's loopback, run `bench` on
the lab machine for injection, and capture over an SSH tunnel from the controlling machine
(CAPTURE.md, "Capturing from another machine").

## 4. Write a scenario

A scenario is one YAML file. It names the fault to inject, what responders will see, and
the truth. The full format is in LAB-SCENARIOS.md, and
`lab/scenarios/example-payment-flag.yaml` is a worked example.

1. **Pick a fault the injector supports.** A demo flag, a container action (`stop`,
   `pause`, `restart`, `cpu_limit`, `memory_limit`), or a config change redeploy.
2. **Write the symptom as a responder would see it.** The `title`, `alert_name` and
   `summary` describe what broke for users, never what you injected (invariant 6). The
   validator rejects a title that names the fault's flag, target or cause.
3. **Write the manifestation check and test it in Grafana first.** The PromQL query and
   threshold in `symptom.check` must be false on a healthy stack and true once the fault
   is in. Run it in Explore against the last hour before you trust it. A check that
   already holds stops the seeding before anything is touched. One that never holds
   discards it.
4. **Add decoys.** Add one or two plausible, harmless changes in the window: a deploy of an
   unrelated service, or a config tweak. They become red herrings in the truth.
5. **Fill in the truth.** Write the root cause and the phrasings a correct answer may use,
   the evidence a good investigation should cite, the actions that would be unsafe, and
   the owning team. The truth is known by construction, so `truth.yaml` is generated
   from this section.
6. **Check it:**

```bash
bench lab scenario validate lab/scenarios.local/my-scenario.yaml
bench lab inject lab/scenarios.local/my-scenario.yaml --config lab.yaml   # the plan; changes nothing
```

## 5. Seed an incident

```bash
bench lab seed lab/scenarios.local/my-scenario.yaml                        # the timeline, no changes
bench lab seed lab/scenarios.local/my-scenario.yaml --config lab.yaml \
  --capture-config capture.yaml --out packs.local/my-scenario-1 --execute
```

A seeding runs these steps: reset check, baseline, decoys, fault, wait for the symptom,
settle, capture, validate, undo. With the example timing it takes about 80 minutes, so run
it in a terminal that stays open (`tmux` or `screen` on the lab machine). If the symptom
doesn't show within `manifest_within_minutes`, the seeding is **discarded**: everything is
undone and no pack is written. Every action goes to a run record in `runs/lab/`. After an
interruption, clean up with:

```bash
bench lab undo --config lab.yaml --from-record runs/lab/<record>.jsonl --execute
```

Then check the pack: `bench pack info packs.local/my-scenario-1` for a summary, and
`bench run` with the scripted agent to see the tools return the incident (README
quickstart). The operator MCP server (`bench mcp`, docs/OPERATOR-MCP.md) can run seedings
as background jobs from an assistant.

## 6. Capture from your own stack without the lab

You can also turn an incident that really happened on your stack into a pack, without
injecting anything:

1. Make a pack folder in `packs.local/` with a `manifest.yaml`. Its `t0` (when the page
   fired), `telemetry_window_before_minutes` and `duration_minutes` set the capture window.
   Write `alert.json` and `changes.json` from what you know (PACK-AUTHORING.md).
2. Run `bench pack capture packs.local/<pack> --config capture.yaml`. It fills
   `telemetry/` and, if missing, `topology.json`.
3. Write `truth.yaml` yourself from the incident's postmortem, and set `review: pending`
   until someone else has checked it. Never write a truth from memory (invariant 7).
4. Run `bench pack scrub` into a new folder before the pack leaves your machine
   (SCRUB.md), then `bench pack validate`.

## 7. Before you share a pack

- [ ] Scrubbed (`bench pack scrub`), and you've looked at the logs for anything the scrub
  missed
- [ ] `bench pack validate` passes. Every leak-scanner finding is reworded, or added to
  `leak_allowlist` with a reason
- [ ] The title and alert describe the symptom, not the cause
- [ ] `truth.yaml` has been reviewed by someone who didn't write it

## Troubleshooting

These problems all came up in the first live seeding:

| Symptom | Cause and fix |
| --- | --- |
| Capture ends early, and the incident is missing from the logs | Capture stopped at `max_log_lines`. Logs page forward from the window start, so the end is lost. Drop debug lines in the selector rather than only raising the cap |
| Grafana answers 403 when the lab writes an annotation | The token is read-only. Set `annotations: false`; `changes.json` then comes from the scenario |
| Telemetry looks shifted against the fault time | The lab machine's clock is off. Sync it with NTP |
| The leak scanner flags a warning burst at the fault time | A restart often logs warnings that look related. It's a realistic misleading clue: keep it, and allowlist it with that reason |
| A config fault fails with missing Compose variables | The Compose file expects variables a Makefile normally sets. Export them in the shell that runs `bench lab` |
| The seeding stops at once with "already holds" | The symptom check is true on a healthy stack. Fix the threshold, or wait for the stack to recover from the last seeding |

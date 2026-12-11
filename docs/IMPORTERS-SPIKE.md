# Spike: importing ITBench snapshots or OpenRCA telemetry (IRB-505)

Question: can we turn incidents from existing research benchmarks into packs, so results
here can be compared with published ones? Checked 2026-11-29 against the repositories'
own LICENSE files (GitHub API) and the published file listings.

## Recommendation

1. **Build an importer for ITBench-Lite SRE snapshots first** (follow-up IRB-505b). The
   license is clear (Apache 2.0), the layout is regular, the environment is the
   OpenTelemetry Demo our lab already uses, and each scenario ships machine-readable
   ground truth, so truth stays traceable (invariant 7).
2. **Hold OpenRCA** until its telemetry has a stated license. The code is MIT, but the
   README publishes the telemetry through a Google Drive folder with no data license.
   Asking the maintainers is a human step; record the answer in `docs/PACK-CANDIDATES.md`.

## ITBench

| | |
| --- | --- |
| Repos | `itbench-hub/ITBench`, `itbench-hub/ITBench-Scenarios`: **Apache-2.0** |
| Data | Hugging Face `ibm-research/ITBench-Lite`, card license **apache-2.0** |
| SRE snapshots | 35 scenarios under `snapshots/sre/v0.2-.../Scenario-N/` |
| Environment | OpenTelemetry Demo on Kubernetes (services such as `checkout`, `payment`, `cart`) |

Each SRE scenario folder holds:

| File | What | Maps to |
| --- | --- | --- |
| `alerts/alerts_at_<time>.json` | alert snapshots, one per minute | `alert.json` (the first paging alert at or after the fault's onset sets `t0`; see PACK-SPEC), later ones as `events.json` |
| `metrics/pod_*_raw.tsv`, `metrics/service_*_raw.tsv` | per-pod and per-service time series | `metrics.parquet` |
| `otel_traces_raw.tsv` | OTel spans (ClickHouse export columns: `Timestamp`, `TraceId`, `SpanId`, `ParentSpanId`, `SpanName`, `SpanKind`, `ServiceName`, `Duration`, `StatusCode`, ...) | `traces.parquet` |
| `otel_logs_raw.tsv` | OTel log records | `logs.parquet` |
| `k8s_events_raw.tsv`, `k8s_objects_raw.tsv` | Kubernetes events and object state | `events.json`; topology; a future `k8s/` snapshot (IRB-310) |
| `ground_truth.yaml` | `fault` (entity, kind, condition, mechanism), the expected `alerts`, and `groups` of entities with one marked `root_cause: true` | `truth.yaml` `root_causes` (component = the root-cause group's entity) |

Gaps an importer has to handle:

- **No change log.** The fault is injected, not deployed, so `changes.json` would be
  empty or built from Kubernetes events (a rollout, a quota object appearing). An empty
  change log makes some scenarios easier than real incidents and some harder; tag them.
- **Root causes are Kubernetes entities**, sometimes a Namespace or ResourceQuota rather
  than a service. The topology has to include such entities, or the importer must map them
  to the nearest service and say so in the pack's review notes.
- **No runbooks, past incidents, owner team or human timeline.** Those checks are not
  applicable to imported packs; `novelty` should be `untagged` unless history is added.
- **Titles.** Scenario names like `Scenario-102` are safe; alert names are symptoms.
  Run the leak scanner anyway: `condition` text in ground truth must not appear in
  agent-visible files.
- **Timestamps** in the TSVs have no zone marker; confirm UTC against the alert files
  before converting.

Observed formats (one scenario, read from the first bytes of each file):

| File | Columns |
| --- | --- |
| `metrics/service_*_raw.tsv` | `metric_name`, `timestamp`, `value`, `service_name`, `namespace`, `bucket_le`, `tags` (a Python-literal dict, not JSON), `metric_type`, `status_code` |
| `metrics/pod_*_raw.tsv` | `metric_name`, `timestamp`, `value`, `pod_name`, `namespace`, `tags` |
| `otel_logs_raw.tsv` | ClickHouse OTel export: `Timestamp`, `TraceId`, `SpanId`, `SeverityText`, `SeverityNumber`, `ServiceName`, `Body`, `ResourceAttributes`, `LogAttributes`, ... |
| `k8s_events_raw.tsv`, `k8s_objects_raw.tsv` | the same log columns plus `EventName`; `Body` is the Kubernetes object as CSV-quoted JSON |
| `alerts/alerts_at_<time>.json` | Prometheus rule state: a list of `{labels, annotations, state, activeAt, value}`, including always-on alerts such as `Watchdog` that an importer must drop |

Timestamps in the TSVs carry no zone; alert `activeAt` values are UTC (`Z`). `tags` and
`ResourceAttributes` need `ast.literal_eval`, never `eval`.

Size: one scenario is about 700 MB (traces about 250 MB, logs about 100 MB). An importer
must stream the TSVs and should downsample or window them to the pack's telemetry window;
a full scenario is far larger than the example packs. Verifying an importer needs at least
one real scenario downloaded, which needs a person's go-ahead.

Licensing for imported packs: keep the Apache 2.0 license and attribution with each pack
(`source:` the dataset URL plus scenario path, a `LICENSE`/`NOTICE` note in the pack's
README), `telemetry_provenance: captured`, `review: pending` until a second reviewer
checks the truth mapping (IRB-502).

## OpenRCA

| | |
| --- | --- |
| Repo | `microsoft/OpenRCA`: **MIT** (code) |
| Data | Google Drive folder linked from the README; **no data license stated** |
| Size | 335 failures over three systems (Bank, Telecom, Market), about 68 GB of telemetry |

Layout: `{SYSTEM}/query.csv` (tasks), `{SYSTEM}/record.csv` (the faults: time, component,
reason) and `{SYSTEM}/telemetry/{YYYY_MM_DD}/{log,metric,trace}`. The README warns that
all faults are recorded in **UTC+8**, a trap for any importer. `record.csv` would map to
`truth.yaml`, but OpenRCA tasks are queries over a day of telemetry, not alert-driven
incidents, so each pack would need an alert synthesized from the record, which is
invented packaging and must be labeled as such.

Until the data license is known, nothing derived from it goes in this repo.

## Not done in this spike

No importer code: that is IRB-505b. No data was copied into the repo.

## Importer (IRB-505b)

`bench pack import itbench` (`src/replay_bench/itbench.py`), documented in PACK-SPEC,
"Imported packs". Checked against Scenario-35 (614 MB, JVM heap stress on `ad` via Chaos
Mesh), downloaded to a scratch folder and not committed:

- About 50 seconds; the pack is 7.6 MB (583k metric samples, 90k log records, 10k spans,
  168 events with fault objects hidden). `bench pack validate` passes.
- The first firing alert is `PrometheusNotConnectedToAlertmanagers`, cluster noise; the
  page is `RequestErrorRate` on `frontend-proxy`, so `t0` uses the ground truth's
  expected alerts.
- The Kubernetes events include about 140 Chaos Mesh events naming the experiment (the
  leak scanner flags 41). `--hide-fault-objects` drops them; the scanner then reports
  nothing.
- Deployment scaling in the window was all ITBench's recording tooling
  (`clickhouse-unified-recorder`, `topology-monitor`); outside the application namespace,
  so left out. `changes.json` is empty for this scenario.
- The free scripted agent runs against it end to end through `bench run` and `bench score`.

Where imported packs live (IRB-505d): on the lab machine, in its ignored `packs.local/`,
never in this repo. Each is 7–8 MB and `review: pending`, and the raw scenarios (600–700 MB
each) are best downloaded and imported on that machine directly. Anyone else can rebuild a
pack from the public dataset with the same command. Still open: a second reviewer for the
truth mapping (IRB-502).

## Batch import (IRB-505e)

All 35 scenarios in the `v0.2-B96DF826-…` snapshot were downloaded (about 29 GB raw) and
imported on the lab machine with `--hide-fault-objects`, all with the same importer
version. 34 import and validate; packs total about 490 MB (8–24 MB each), taking 50–435 s
each, about 2 minutes on average.

- **Not supported: Scenario-38.** It is a FinOps cost scenario: the alert is
  `high_cost_variation` on the namespace and the root cause is every horizontal pod
  autoscaler, with no propagation to a service. The importer refuses it ("cannot map root
  cause … to a service"). Mapping it would mean inventing truth, and adding HPAs to the
  topology would give the answer away.
- **Root causes that are not services (28 of 34).** Chaos Mesh experiments (JVMChaos,
  NetworkChaos, StressChaos, PodChaos, Schedule), the `flagd-config` ConfigMap, a
  NetworkPolicy and a Namespace quota. Each is attributed to the first service it
  propagates to, with a `# review:` note in `truth.yaml`. These are what a reviewer should
  check first (IRB-502). Some attributions look questionable and need a human: a
  product-catalog delay attributed to `checkout` (Scenario-18), an email–checkout partition
  attributed to `quote` (Scenario-19), `flagd-config` attributed to `load-generator`
  (Scenario-9), and five `flagd-config` cases attributed to `flagd` itself rather than to
  the service whose flag was flipped.
- **Changes.** 14 packs have an empty `changes.json` (no application deployment scaled in
  the window).
- **Leak scan.** No pack contains fault-injector objects once they are hidden. 10 packs
  still get `names-cause` warnings, all from the system's own evidence: quota rejections
  when ad pods were created, crash-loop events for the broken container, checkout's Kafka
  errors during a partition, and routine `Requesting quote` lines in shipping. These are
  what an SRE would see, so they stay in; the scanner is a heuristic and these are its
  expected false positives.


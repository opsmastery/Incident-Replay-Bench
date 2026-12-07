# Capturing a pack from a live stack

`bench pack capture` exports telemetry, changes and topology from Prometheus, Loki, Tempo and
Grafana into a pack, in the PACK-SPEC layout (IRB-604). The lab uses it after seeding an
incident (ADR 0005), and the same code works against your own stack.

```bash
bench lab scenario render lab/scenarios/example-payment-flag.yaml \
    --fault-at 2026-01-10T14:00:00Z --alert-at 2026-01-10T14:04:30Z --out packs/lab-payment-0110
bench pack capture packs/lab-payment-0110 --config capture.yaml
bench pack validate packs/lab-payment-0110
```

The pack folder must already have a `manifest.yaml`: its `t0`,
`telemetry_window_before_minutes` and `duration_minutes` set the window. Every captured row
is clipped to that window.

## Config

```yaml
prometheus_url: http://localhost:9090      # or a Grafana datasource proxy URL
loki_url: http://localhost:3100
tempo_url: http://localhost:3200
grafana_url: http://localhost:3000         # annotations -> changes.json
service_labels: [service_name, service, job]   # first label present = component id
step_seconds: 15
metrics:
  - query: '{__name__=~"http_server_.*|process_cpu_.*", service_name!=""}'
  - query: 'sum by (service_name) (rate(traces_span_metrics_calls_total[1m]))'
    name: service_call_rate                # needed when the series have no __name__
    type: gauge                            # default: counter for _total/_count/_sum/_bucket
logs:
  - query: '{service_name=~".+"}'
    limit: 5000                            # page size
traces:
  - query: '{ status = error }'            # TraceQL
    limit: 200
max_log_lines: 200000                      # capture stops here; see the note below
max_traces: 500
compose_file: ../otel-demo/docker-compose.yml   # optional: depends_on -> topology (relative to this file)
headers:                                   # optional, non-secret, per backend (IRB-609)
  prometheus: {X-Query-Tags: Source=lab}
dependency_metrics:                        # optional: client/server series -> topology
  - query: 'sum by (client, server) (increase(traces_service_graph_request_total[2h]))'
    client_label: client
    server_label: server
```

Credentials come from environment variables only, and a config key that looks like a
credential is rejected. `headers` (IRB-609) adds non-secret request headers per backend
(`prometheus`, `loki`, `tempo`, `grafana`), for example a query tag so a stack's own usage
logs can tell the lab's checks and captures from real reads. Every capture and
manifestation-check query to that backend carries them. Header names that carry
credentials (`Authorization`, `X-Scope-OrgID`, anything with token, password, secret or key)
are rejected:

| Variable | Sent as |
| --- | --- |
| `PROMETHEUS_TOKEN`, `LOKI_TOKEN`, `TEMPO_TOKEN`, `GRAFANA_TOKEN` | `Authorization: Bearer ...` |
| `LOKI_ORG_ID`, `TEMPO_ORG_ID` | `X-Scope-OrgID` (multi-tenant) |

They are never written to the pack or printed.

## What it writes

| Output | From |
| --- | --- |
| `telemetry/metrics.parquet` | Prometheus `query_range`, chunked under 11,000 points per series. `__name__` becomes `metric`, the other labels go to `labels` |
| `telemetry/logs.parquet` | Loki `query_range`, paged forward. Stream labels and structured metadata go to `labels`; `level` gives `severity`; `trace_id` / `span_id` are kept |
| `telemetry/traces.parquet` | Tempo `/api/search`, then `/api/traces/<id>` for each hit. Accepts the v1 (`batches`) and v2 (`resourceSpans`) shapes, hex or base64 ids; a span is kept if it ended inside the window |
| `changes.json` | Grafana annotations tagged `irb-change` (`service:` and `type:` tags), written only if the pack has no `changes.json` yet. If the scenario already rendered one and it differs, the rendered file is kept and a note says so |
| `topology.json` | only if missing: services seen in metrics, logs and spans. Dependencies come from spans (a span whose parent belongs to another service), `compose_file` (`depends_on`, list or mapping form) and `dependency_metrics` (an instant query at the window end; each series with both labels adds `client -> server`). The report says which sources were used, and notes when there were none |

Existing telemetry files are never overwritten: capture into a fresh pack folder.

Captured data can hold sensitive values (hostnames, user ids in logs). Scrub before
publishing a pack (ADR 0005) with `bench pack scrub` (docs/SCRUB.md). The leak scanner in `bench pack validate` also runs on
captured logs.

The Prometheus, Loki, Tempo and Grafana APIs are used as documented, but capture has only
been tested against canned responses so far. Live verification comes with the lab
(IRB-601).

Logs are paged forward from the start of the window, so a capture that hits `max_log_lines`
loses the *end* of the window, which is where the incident is. The capture then stops every
log query, keeps the earliest lines in time order, and prints a `WARN` with the query it was
reading and the last timestamp reached (the operator MCP tool returns it under `warnings`). Check the time range in the
capture report, and narrow chatty streams in the selector (for example
`{service_name=~"shop|worker", level!="debug"}`) rather than only raising the cap.

## Capturing from another machine

If the stack only listens on the lab machine's loopback, capture over an SSH tunnel and point the config at the local ends:

```bash
ssh -N -L 19090:127.0.0.1:9090 -L 13100:127.0.0.1:3100 user@lab-host &
bench pack capture packs.local/<pack> --config capture.yaml   # prometheus_url: http://127.0.0.1:19090
```

Without a trace backend, leave out `tempo_url` and `traces`. Services then come from the
metric and log service labels, and dependencies from `compose_file` or `dependency_metrics`
if you set them (Compose service names must match the telemetry's service labels; a
service-mesh metric such as `istio_requests_total` with `source_workload` /
`destination_workload` works as well as a service graph). With neither, `topology.json`
lists services with no dependencies and the report says so.

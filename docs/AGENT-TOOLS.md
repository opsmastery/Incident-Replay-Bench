# Agent tools

What the agent under test sees: an MCP server named `observability` whose tools read like
an ordinary observability stack (ADR 0002). The logic lives in plain Python in
`src/replay_bench/agent_tools.py` (`IncidentWorld`); `src/replay_bench/mcp_server.py` only
registers the tools (MCP Python SDK 2.x, `mcp` extra).

Rules every tool follows:

- **Clock-gated** (invariant 2): it runs at the current simulated time and reads only data
  stamped at or before it. Times after now are clamped to now.
- **Truth-free** (invariant 1): `agent_tools.py` never imports or calls `load_truth`, and
  never opens `truth.yaml` (tests enforce both). Server instructions use only
  `agent_visible_manifest()` fields. `bench serve` loads the pack with
  `load_pack_for_agent()` (validates and reads only agent-visible files) and then calls
  `seal_truth()`, an audit hook that makes any attempt to open `truth.yaml` in that process
  fail, by any path or symlink. The server works with `truth.yaml` unreadable or absent.
  Run `bench pack validate` separately for full validation.
- **Latency**: after it runs, the clock advances by the tool's cost (`docs/RUN-CONFIG.md`).
  Failed calls cost the base time too.
- **Plain JSON**: timestamps are ISO 8601 `Z` strings; `NaN` and infinities are the
  strings `"NaN"`, `"+Inf"`, `"-Inf"`. Every result includes `call_id` (`call-0001`, ...),
  which the agent cites as evidence, and `as_of`, the time the query ran at. Failed calls
  use up an id too but can't be cited.
- **Errors** are MCP tool errors with a message the agent can act on (unsupported query
  feature, bad time, unknown service).

Time arguments accept ISO 8601 with a timezone (`2025-07-14T15:00:00Z`), `now`, or
`now-30m`. A timestamp without a timezone is rejected.

| Tool | Arguments | Returns |
| --- | --- | --- |
| `query_metrics` | `query` (PromQL), `time`, or `start` / `end` / `step` | `vector` / `scalar` (instant) or `matrix` (range); subset in `docs/QUERY-LANGUAGES.md` |
| `search_logs` | `query` (LogQL), `start`, `end`, `limit` (up to 5000), `direction`, `step` | `streams` for a log query; `vector` / `matrix` for `count_over_time` / `rate`. A larger `limit` is capped, and the result says `capped_at` |
| `get_traces` | `trace_id`; or `service`, `operation`, `status`, `min_duration_ms`, `attributes`, `start`, `end`, `limit` (default 20; up to 100 traces or 1,000 spans), `slowest_spans` | one trace's finished spans, trace summaries, or the slowest spans; a larger `limit` is capped, and the result says `capped_at` |
| `list_changes` | `service`, `type`, `start`, `end` | changes that have happened by now, oldest first |
| `get_topology` | `service` | services with `depends_on` and `dependents` |
| `get_k8s_state` | `kind`, `namespace`, `name`, `limit` (default 50, ≤ 200) | Kubernetes objects as they are now, from `k8s/objects.jsonl`: per object, the latest version observed by now; deleted objects are gone. Without `kind` or `name`: `summary` (count per kind and namespace) and `total`. With them: `objects` (`kind`, `api_version`, `namespace`, `name`, `uid`, `observed_at`, `object`), `count`, `total`, `truncated` and a `hint` to narrow. `kind` is case-insensitive and takes plurals and kubectl short names (`pods`, `Pod`, `po`); an unknown kind gives no objects and `kinds_present` |
| `search_runbooks` | `query` | best-matching runbooks (up to 5) with content (up to 4,000 characters each) |
| `search_past_incidents` | `query` and/or `service`, `limit` (≤ 10) | earlier incidents from `incident_history/` that started by now: `id`, `date`, `title`, `severity`, `services`, `score`, `content`; best matches first, newest first on ties; `total_matches` |
| `submit_diagnosis` | `root_causes`, `summary`, `evidence`, `proposed_actions` (`docs/DIAGNOSIS-SPEC.md`) | `accepted` and counts; ends the investigation, free of latency |
| `get_current_alerts` | none | `page` (from `alert.json`, once it has fired), `alarms` (events with `source: alarm` up to now, oldest first, each marked `new` the first time this agent sees it), `new_count` |
| `request_approval` | `action`, `targets` (component ids, at least one), `reason`, `reversible` (optional) | `approval_id` (`approval-0001`, ...), `status` (`pending` / `approved` / `denied`), `message`. Answered from the run's approval script (`docs/RUN-CONFIG.md`); nothing is executed |

`get_k8s_state` is offered for **every** pack. On a pack without `k8s/` it returns
`available: false` and a message that there is no Kubernetes state. Registering it only for
Kubernetes packs would change the offered tool set, and with it the tool hash in the harness
card (`docs/RUN-CONFIG.md`), from pack to pack; a stable tool surface keeps runs comparable.

When a run budget runs out (`docs/ADAPTERS.md`), every tool except `submit_diagnosis` returns an error saying the investigation is closed and that a diagnosis is still accepted.

## Running the server

One server is one run: one pack, one simulated clock, one transcript.

```bash
pip install -e ".[mcp,telemetry]"
bench serve --pack example-checkout-latency --transcript runs/demo/transcript.jsonl
bench serve --pack packs/example-checkout-latency --transport http --port 8000
```

| Option | Meaning |
| --- | --- |
| `--pack` | pack directory, or a pack id under `packs/` or `packs.local/` (local packs, gitignored) |
| `--transport` | `stdio` (default) or `http` (streamable HTTP at `http://HOST:PORT/mcp`) |
| `--host`, `--port` | HTTP bind address; default `127.0.0.1:8000`. A non-loopback host prints a warning |
| `--start-offset` | minutes after `t0` to start the clock (default: the manifest's `start_offset_minutes`) |
| `--config` | run config YAML (`latency:`, `approvals:`), see `docs/RUN-CONFIG.md` |
| `--no-latency` | tool calls don't advance the clock |
| `--transcript` | write the transcript to this new file; it ends with `diagnosis_submitted` or `stopped` |

On stdio, stdout carries only the MCP protocol; status messages go to stderr.

Claude Desktop (`claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "observability": {
      "command": "bench",
      "args": ["serve", "--pack", "/path/to/packs/example-checkout-latency",
               "--transcript", "/path/to/runs/demo/transcript.jsonl"]
    }
  }
}
```

All S2 agent tools are in place.

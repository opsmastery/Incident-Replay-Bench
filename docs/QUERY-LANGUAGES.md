# Query languages

Agents query a pack's telemetry with familiar languages. The harness supports a documented
subset of each; a query outside the subset fails with a clear error and never returns
partial or approximate data (ADR 0001).

Every query is gated by the simulated clock: data stamped after `clock.now` is never read,
and query times after `clock.now` are clamped to it.

## PromQL (IRB-104)

Implementation: `src/replay_bench/promql.py`. Each vector selector becomes one
parameterized DuckDB query over `metrics.parquet` (clock bounds and the telemetry window
always applied, label values bound as parameters). Functions, aggregations and arithmetic
are evaluated in Python with Prometheus semantics.

| Feature | Supported |
| --- | --- |
| Selectors | `name{l="v", l!="v", l=~"re", l!~"re"}`; regexes are RE2 and fully anchored; a missing label equals `""` |
| Range selectors | `name[5m]`, only as the argument of a range function |
| Instant lookback | 5 minutes |
| Functions | `rate`, `increase` (Prometheus extrapolation, counter resets; a range whose samples all share one timestamp has no rate), `avg_over_time`, `min_over_time`, `max_over_time`, `sum_over_time`, `count_over_time`, `histogram_quantile` (classic `_bucket` series with `le`), `abs`, `time()` (evaluation time in Unix seconds), `vector(scalar)` |
| Aggregations | `sum`, `avg`, `min`, `max`, `count`, `topk`, `bottomk`; `by (...)` / `without (...)` before or after the arguments |
| Arithmetic | `+ - * /` on scalars and vectors; vector-to-vector matching is one-to-one on identical label sets after dropping the metric name, or on the labels in `on (...)`, or on all but those in `ignoring (...)` (the result keeps only the `on` labels, or drops the `ignoring` ones). `group_left` / `group_right` after `on` or `ignoring` allow many-to-one matching: the result keeps the "many" side's labels, plus any labels listed in `group_left (...)` copied from the "one" side; each "one" side sample must be unique per match |
| Comparisons | `== != > < >= <=`, lowest precedence. Without `bool` they filter, keeping the vector's samples and labels; with `bool` they return 1 or 0 and drop the metric name; two scalars need `bool`. Staleness alerts such as `time() - last_success_timestamp_seconds > 600` work as written. `on (...)` and `ignoring (...)` work as for arithmetic |
| Set operators | `and`, `or`, `unless` between two vectors, with optional `on (...)` / `ignoring (...)`; labels are kept as they are. `or` binds loosest, then `and` / `unless`, then comparisons, as in Prometheus |
| Range queries | `start`, `end`, `step`; at most 11,000 points per series |
| Limits | at most 1,000,000 raw samples read per selector |

Selectors without a metric name work as in Prometheus: `{service="checkout-api"}` reads every metric with that label, and `__name__` matchers (`=`, `!=`, `=~`, `!~`) select by metric name, for example `{__name__=~"http_.+"}` or `count by (__name__) ({service="checkout-api"})` to list the metrics a service has. At least one matcher must not match the empty string, and `name{__name__="x"}` (the name set twice) is an error. The 1,000,000-sample cap still applies, so a broad selector over a long range fails with a message asking you to narrow it.

A series that repeats a sample at the same timestamp (imported data can) keeps the first one, as Prometheus does; the rest are ignored.

Not supported (error): `offset`, `@`, subqueries, `%`, `^`,
and any function not listed.

Results follow the Prometheus HTTP API shapes: `vector` (instant), `matrix` (range) and
`scalar`, sorted by label set. Instant selectors keep `__name__`; functions, aggregations
and arithmetic drop it.

## LogQL (IRB-105)

Implementation: `src/replay_bench/logql.py`. Stream selectors and line filters become one
parameterized DuckDB query over `logs.parquet`; stream labels come from the `labels` map.

| Feature | Supported |
| --- | --- |
| Stream selectors | `{service="checkout-api", level=~"error\|warn"}` with `= != =~ !~`; regexes fully anchored; at least one matcher must not match the empty string, as in Loki |
| Line filters | `\|= "text"`, `!= "text"`, `\|~ "re"`, `!~ "re"` (regex unanchored); chain as many as needed; backtick strings are raw |
| Log queries | streams grouped by label set; `direction` backward (newest first, default) or forward; `limit` default 100, max 5,000; default range is the hour before `end` |
| Metric queries | `count_over_time(<log query>[5m])`, `rate(<log query>[5m])` (lines per second) |
| Aggregations | `sum`, `avg`, `min`, `max`, `count`, `topk`, `bottomk` with `by (...)` / `without (...)` |
| Range queries | `start`, `end`, `step`; at most 11,000 points per series |

Not supported (error): parser stages (`| json`, `| logfmt`, `| pattern`, `| regexp`),
label filters, `line_format`, `label_format`, `unwrap` and the `*_over_time` functions
that need it, `bytes_over_time`, `offset`, and binary or comparison operators.

Results: `streams` for log queries (`{"stream": {...}, "values": [(ts, line)]}`), `vector`
and `matrix` for metric queries.

## Traces (IRB-106)

Implementation: `src/replay_bench/traces.py`. No query language: three reads shaped like
the Tempo / Jaeger APIs. Spans are gated on `end_time`, so a span is invisible until it
has finished, and a trace can be partly visible (children done, root still running).
Nothing reports that hidden spans exist.

| Read | Arguments | Returns |
| --- | --- | --- |
| `get_trace` | `trace_id` (32 hex characters) | finished spans ordered by start time; unknown and not-yet-finished traces both return no spans |
| `search_traces` | `service`, `operation`, `status` (`ok`/`error`/`unset`), `min_duration_ms`, `attributes` (exact match), `start`, `end`, `limit` (≤ 100) | newest traces with a finished span matching every filter, each summarised: root service and name (`root_visible`), start, duration, span and error counts, services |
| `slowest_spans` | `service`, `operation`, `status`, `start`, `end`, `limit` (≤ 1,000) | slowest finished spans, ties broken deterministically |

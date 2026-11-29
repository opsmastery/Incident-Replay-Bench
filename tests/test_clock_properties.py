"""IRB-108: property tests for invariant 2 (the clock gates everything).

Property: for any clock time and any query, the result equals the result of the same
query against a copy of the pack from which every record stamped after ``clock.now`` has
been physically deleted. A query that peeked at future data, even indirectly (through an
aggregate, an extrapolation, a trace summary or a "has more" hint), would differ.

Queries are generated from a seeded ``random.Random`` (no extra dependency), so failures
reproduce exactly; the failing seed and query are printed. Set ``IRB_PROPERTY_QUERIES`` to
run more queries per clock time locally.
"""

from __future__ import annotations

import json
import os
import random
import shutil
from datetime import timedelta
from pathlib import Path

import pytest

pytest.importorskip("duckdb")
pq = pytest.importorskip("pyarrow.parquet")
pc = pytest.importorskip("pyarrow.compute")

from replay_bench import logql, promql, traces
from replay_bench.clock import SimulatedClock
from replay_bench.pack import load_pack, parse_ts
from replay_bench.store import TelemetryStore, contains, label_compare
from replay_bench.telemetry_layout import CLOCK_COLUMN, TABLES

EXAMPLE = Path(__file__).parent.parent / "packs" / "example-checkout-latency"
PACK = load_pack(EXAMPLE)
QUERIES_PER_CLOCK = int(os.environ.get("IRB_PROPERTY_QUERIES", "30"))

# Clock offsets (minutes from t0) covering before the fault, the onset, the page, mitigation,
# the end of the window and past it.
OFFSETS = [-300.0, -25.5, -0.25, 0.0, 17.75, 120.0, 400.0]

GAUGES = ["db_pool_wait_seconds", "db_pool_active_connections", "process_cpu_utilization"]
COUNTERS = ["http_server_requests_total", "http_server_request_duration_seconds_count"]
SERVICES = ["checkout-api", "search-api", "payments-gateway", "web-frontend", "nope"]
RANGES = ["1m", "2m", "5m", "10m", "1h"]
WORDS = ["timed out", "pool", "health", "GET", "500", "orders", "zzz"]


def _truncated_copy(tmp: Path, now) -> Path:
    """A copy of the example pack with every record after ``now`` deleted."""
    dst = tmp / EXAMPLE.name
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(EXAMPLE, dst)
    tel = dst / "telemetry"
    for table in TABLES:
        path = tel / f"{table}.parquet"
        t = pq.read_table(path)
        keep = pc.less_equal(t.column(CLOCK_COLUMN[table]), now)
        pq.write_table(t.filter(keep), path)
    events = json.loads((tel / "events.json").read_text())
    (tel / "events.json").write_text(
        json.dumps([e for e in events if parse_ts(e["timestamp"]) <= now])
    )
    return dst


def _random_query(rng: random.Random, now, trace_ids: list[str]):
    """Return (description, fn(store) -> result)."""
    t0 = PACK.t0
    when = t0 + timedelta(minutes=rng.uniform(-360, 180))  # may lie in the future
    start = when - timedelta(minutes=rng.choice([5, 30, 90]))
    step = timedelta(minutes=rng.choice([1, 2, 5]))
    svc = rng.choice(SERVICES)
    r = rng.choice(RANGES)
    kind = rng.randrange(12)

    if kind == 0:
        q = rng.choice(GAUGES + COUNTERS)
        if rng.random() < 0.5:
            q += f'{{service="{svc}"}}'
        return f"promql instant {q} @ {when}", lambda s: promql.instant_query(s, q, when)
    if kind == 1:
        q = f"sum by (service) (rate({rng.choice(COUNTERS)}[{r}]))"
        return f"promql range {q} {start}..{when}", lambda s: promql.range_query(
            s, q, start, when, step
        )
    if kind == 2:
        q = (
            "histogram_quantile(0.9, sum by (le, service) "
            f"(rate(http_server_request_duration_seconds_bucket[{r}])))"
        )
        return f"promql instant {q} @ {when}", lambda s: promql.instant_query(s, q, when)
    if kind == 3:
        f = rng.choice(["max_over_time", "avg_over_time", "count_over_time"])
        q = f"{f}({rng.choice(GAUGES)}[{r}])"
        return f"promql range {q}", lambda s: promql.range_query(s, q, start, when, step)
    if kind == 4:
        q = f'topk(2, rate(http_server_requests_total{{code=~"5.."}}[{r}]))'
        return f"promql instant {q}", lambda s: promql.instant_query(s, q)
    if kind == 5:
        q = f'{{service="{svc}"}} |= "{rng.choice(WORDS)}"'
        d = rng.choice(["backward", "forward"])
        lim = rng.choice([1, 10, 100])
        return f"logql log {q} {d} {lim}", lambda s: logql.log_query(s, q, start, when, lim, d)
    if kind == 6:
        q = f'sum by (service) (count_over_time({{level=~"error|warn"}}[{r}]))'
        return f"logql range {q}", lambda s: logql.range_query(s, q, start, when, step)
    if kind == 7:
        q = f'rate({{service="{svc}"}} |~ "{rng.choice(WORDS)}" [{r}])'
        return f"logql instant {q} @ {when}", lambda s: logql.instant_query(s, q, when)
    if kind == 8:
        tid = rng.choice(trace_ids)
        return f"get_trace {tid}", lambda s: traces.get_trace(s, tid)
    if kind == 9:
        status = rng.choice([None, "ok", "error"])
        md = rng.choice([None, 100.0, 1000.0])
        lim = rng.choice([1, 5, 20])
        return f"search_traces {svc} {status} {md} {lim}", lambda s: traces.search_traces(
            s, service=svc, status=status, min_duration_ms=md, limit=lim
        )
    if kind == 10:
        lim = rng.choice([1, 10, 50])
        return f"slowest_spans {svc} {lim} ..{when}", lambda s: traces.slowest_spans(
            s, service=None if svc == "nope" else svc, end=when, limit=lim
        )
    # kind 11: raw store reads
    which = rng.choice(["metrics", "logs", "spans", "events", "metric_names"])
    if which == "metrics":
        m = rng.choice(GAUGES)
        return f"store.metrics {m}", lambda s: s.metrics(
            m, [label_compare("labels", "service", svc)], start, when
        )
    if which == "logs":
        w = rng.choice(WORDS)
        return f"store.logs {w}", lambda s: s.logs(
            [contains("body", w)], start, when, newest_first=True
        )
    if which == "spans":
        return "store.spans", lambda s: s.spans(start=start, end=when, slowest_first=True)
    if which == "events":
        return "store.events", lambda s: s.events(start, when)
    return "store.metric_names", lambda s: s.metric_names()


def _trace_ids() -> list[str]:
    """Trace ids from the whole pack, including traces that end in the future."""
    t = pq.read_table(EXAMPLE / "telemetry" / "traces.parquet", columns=["trace_id"])
    ids = sorted(set(t.column("trace_id").to_pylist()))
    return ids[:: max(1, len(ids) // 200)]


@pytest.mark.parametrize("offset", OFFSETS)
def test_results_never_depend_on_records_after_now(offset, tmp_path):
    clock = SimulatedClock.starting_at(PACK.t0, offset)
    now = clock.now
    truncated = load_pack(_truncated_copy(tmp_path, now))
    ids = _trace_ids()
    rng = random.Random(f"IRB-108:{offset}")
    with (
        TelemetryStore(PACK, SimulatedClock.starting_at(PACK.t0, offset)) as full,
        TelemetryStore(truncated, SimulatedClock.starting_at(PACK.t0, offset)) as cut,
    ):
        for i in range(QUERIES_PER_CLOCK):
            desc, run = _random_query(rng, now, ids)
            got, want = run(full), run(cut)
            assert got == want, f"offset={offset} query #{i}: {desc}"


@pytest.mark.parametrize("offset", OFFSETS)
def test_no_returned_timestamp_is_after_now(offset):
    """A cruder check on the same generator: every timestamp in every result is <= now."""
    rng = random.Random(f"IRB-108-ts:{offset}")
    ids = _trace_ids()
    with TelemetryStore(PACK, SimulatedClock.starting_at(PACK.t0, offset)) as store:
        bound = store.upper_bound()
        for i in range(QUERIES_PER_CLOCK):
            desc, run = _random_query(rng, store.clock.now, ids)
            for ts in _timestamps(run(store)):
                assert ts <= bound, f"offset={offset} query #{i}: {desc} returned {ts}"


def _timestamps(obj):
    """Every datetime (or ISO timestamp string under a 'timestamp' key) inside a result."""
    from datetime import datetime

    if isinstance(obj, datetime):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            if k == "timestamp" and isinstance(v, str):
                yield parse_ts(v)
            else:
                yield from _timestamps(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from _timestamps(v)


def test_latency_never_lets_a_query_see_its_own_future():
    """Queries run at the time they are asked; the clock moves only afterwards."""
    from replay_bench.latency import LatencyModel

    model = LatencyModel(jitter=0.3, seed=11)
    with TelemetryStore(PACK, SimulatedClock.starting_at(PACK.t0, -5)) as store:
        for _ in range(20):
            asked_at = store.clock.now
            rows = store.logs(newest_first=True, limit=50)
            assert all(r["timestamp"] <= asked_at for r in rows)
            model.charge(store.clock, "search_logs", rows=len(rows), span=timedelta(hours=1))
            assert store.clock.now > asked_at

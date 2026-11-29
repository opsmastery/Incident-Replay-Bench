"""Generate synthetic telemetry for packs/example-checkout-latency (IRB-102).

The example pack is fictional. This script writes metrics, logs, traces and events that
tell its story, including the red herrings, so an agent has something real to investigate:

- 15:20  checkout-api DB pool max cut from 50 to 10 (the cause)
- 15:30  pool wait climbs with afternoon traffic; p99 latency follows
- 15:42  CheckoutLatencyP99High pages (t0)
- 16:10  pool max reverted; recovery by about 16:14
- 14:05  search-api deploy: short, harmless error blip (red herring)
- 15:35  new-cart-banner flag: small frontend log noise (red herring)
- orders-db stays healthy throughout (rules the database out)

Output is deterministic for a given --seed: the same seed gives byte-identical files.

    python scripts/make_example_telemetry.py [--seed 7] [--out packs/example-checkout-latency]
"""

from __future__ import annotations

import argparse
import json
import math
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

from replay_bench.telemetry_layout import write_table

T0 = datetime(2025, 7, 14, 15, 42, tzinfo=timezone.utc)
START = T0 - timedelta(minutes=360)
END = T0 + timedelta(minutes=120)
POOL_CUT = datetime(2025, 7, 14, 15, 20, tzinfo=timezone.utc)
POOL_REVERT = datetime(2025, 7, 14, 16, 10, tzinfo=timezone.utc)
SEARCH_DEPLOY = datetime(2025, 7, 14, 14, 5, tzinfo=timezone.utc)
BANNER_FLAG = datetime(2025, 7, 14, 15, 35, tzinfo=timezone.utc)

SERVICES = ("web-frontend", "checkout-api", "search-api", "payments-gateway")
BUCKETS = (0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
STEP = timedelta(minutes=1)


def minutes(start: datetime, end: datetime, step: timedelta = STEP):
    t = start
    while t <= end:
        yield t
        t += step


def traffic(t: datetime) -> float:
    """Requests per second for checkout: a daily curve peaking mid-afternoon UTC."""
    hour = t.hour + t.minute / 60
    return 40 + 35 * math.exp(-((hour - 15.5) ** 2) / 6)


def pool_max(t: datetime) -> int:
    return 10 if POOL_CUT <= t < POOL_REVERT else 50


def pool_pressure(t: datetime) -> float:
    """0 when healthy, rising toward 1 as demand outgrows a 10-connection pool."""
    if pool_max(t) == 50:
        if POOL_REVERT <= t < POOL_REVERT + timedelta(minutes=4):
            return 0.6 * (1 - (t - POOL_REVERT).total_seconds() / 240)
        return 0.0
    ramp = min(1.0, max(0.0, (t - POOL_CUT).total_seconds() / 1800))
    return ramp * min(1.0, traffic(t) / 70)


def checkout_latency(t: datetime, rng: random.Random) -> float:
    base = 0.18 + rng.gauss(0, 0.02)
    return max(0.05, base + 6.0 * pool_pressure(t) ** 2 + rng.gauss(0, 0.05 * pool_pressure(t)))


def service_latency(service: str, t: datetime, rng: random.Random) -> float:
    if service == "checkout-api":
        return checkout_latency(t, rng)
    if service == "web-frontend":
        return 0.08 + 0.9 * checkout_latency(t, rng) * 0.4 + abs(rng.gauss(0, 0.01))
    if service == "search-api":
        blip = 0.15 if SEARCH_DEPLOY <= t < SEARCH_DEPLOY + timedelta(minutes=3) else 0
        return 0.06 + blip + abs(rng.gauss(0, 0.01))
    return 0.12 + abs(rng.gauss(0, 0.015))  # payments-gateway


def error_ratio(service: str, t: datetime) -> float:
    if service == "checkout-api":
        return 0.002 + 0.08 * pool_pressure(t) ** 3
    if service == "search-api" and SEARCH_DEPLOY <= t < SEARCH_DEPLOY + timedelta(minutes=3):
        return 0.03
    return 0.001


def make_metrics(rng: random.Random) -> list[dict]:
    rows: list[dict] = []
    counters: dict[tuple, float] = {}

    def add(t, name, kind, value, service, **labels):
        labels = {"service": service, **labels} if service else labels
        rows.append(
            {
                "timestamp": t,
                "metric": name,
                "type": kind,
                "value": round(value, 6),
                "service": service,
                "labels": labels,
            }
        )

    def bump(t, name, service, inc, **labels):
        key = (name, service, tuple(sorted(labels.items())))
        counters[key] = counters.get(key, 0.0) + inc
        add(t, name, "counter", counters[key], service, **labels)

    for t in minutes(START, END):
        rps = traffic(t)
        for service in SERVICES:
            n = rps * 60 * (0.6 if service == "search-api" else 1.0)
            latency = service_latency(service, t, rng)
            errors = n * error_ratio(service, t)
            bump(t, "http_server_requests_total", service, n - errors, code="2xx")
            bump(t, "http_server_requests_total", service, errors, code="5xx")
            # Histogram: share of requests under each bucket, from a log-normal around latency.
            for le in BUCKETS:
                z = (math.log(le) - math.log(latency)) / 0.5
                share = 0.5 * (1 + math.erf(z / math.sqrt(2)))
                bump(
                    t, "http_server_request_duration_seconds_bucket", service, n * share, le=str(le)
                )
            bump(t, "http_server_request_duration_seconds_bucket", service, n, le="+Inf")
            bump(t, "http_server_request_duration_seconds_sum", service, n * latency)
            bump(t, "http_server_request_duration_seconds_count", service, n)
            add(t, "process_cpu_utilization", "gauge", 0.25 + rng.uniform(-0.04, 0.04), service)

        pressure = pool_pressure(t)
        max_conn = pool_max(t)
        active = min(max_conn, round(max_conn * (0.2 + 0.8 * pressure) + rng.uniform(-1, 1)))
        add(t, "db_pool_max_connections", "gauge", max_conn, "checkout-api", pool="orders")
        add(t, "db_pool_active_connections", "gauge", max(0, active), "checkout-api", pool="orders")
        wait = 0.002 + 4.5 * pressure**2 + abs(rng.gauss(0, 0.001 + 0.1 * pressure))
        add(t, "db_pool_wait_seconds", "gauge", wait, "checkout-api", pool="orders")
        add(
            t,
            "db_pool_pending_threads",
            "gauge",
            round(60 * pressure**1.5),
            "checkout-api",
            pool="orders",
        )

        # orders-db is healthy the whole time: this is what rules the database out.
        add(t, "db_cpu_utilization", "gauge", 0.31 + rng.uniform(-0.05, 0.05), "orders-db")
        add(t, "db_query_duration_seconds", "gauge", 0.004 + abs(rng.gauss(0, 0.0007)), "orders-db")
        add(
            t,
            "db_connections",
            "gauge",
            52 - 40 * (max_conn == 10) + rng.randint(-2, 2),
            "orders-db",
        )
    return rows


def make_logs(rng: random.Random) -> list[dict]:
    rows: list[dict] = []

    def log(t, service, severity, body, trace=None):
        rows.append(
            {
                "timestamp": t,
                "service": service,
                "severity": severity,
                "body": body,
                "labels": {"service": service, "env": "prod", "level": severity.lower()},
                "trace_id": trace,
                "span_id": None,
            }
        )

    for t in minutes(START, END, timedelta(minutes=2)):
        for service in SERVICES:
            log(t + timedelta(seconds=rng.randint(0, 59)), service, "INFO", "health check ok")
        log(t + timedelta(seconds=rng.randint(0, 59)), "web-frontend", "INFO", "GET /cart 200")

    for t in minutes(START, END, timedelta(seconds=20)):
        p = pool_pressure(t)
        if p > 0.15 and rng.random() < p:
            trace = f"{rng.getrandbits(128):032x}"
            waited = int(5000 * min(1.0, p + 0.2))
            log(
                t,
                "checkout-api",
                "WARN" if p < 0.5 else "ERROR",
                f"timed out waiting for connection from pool 'orders' after {waited}ms "
                f"(active=10, idle=0, waiting={round(60 * p**1.5)})",
                trace,
            )
            if p > 0.5 and rng.random() < 0.5:
                log(
                    t + timedelta(seconds=1),
                    "web-frontend",
                    "ERROR",
                    "POST /checkout 504 upstream timeout (checkout-api)",
                    trace,
                )

    log(POOL_CUT, "checkout-api", "INFO", "configuration reloaded: db.pool.max=10 (was 50)")
    log(POOL_REVERT, "checkout-api", "INFO", "configuration reloaded: db.pool.max=50 (was 10)")
    log(SEARCH_DEPLOY, "search-api", "INFO", "starting search-api v2.31.0")
    for i in range(6):
        log(
            SEARCH_DEPLOY + timedelta(seconds=20 * i + 5),
            "search-api",
            "WARN",
            "index warmup in progress; serving from cache",
        )
    log(
        BANNER_FLAG, "web-frontend", "INFO", "feature flag new-cart-banner enabled for 10% of users"
    )
    for i in range(4):
        log(
            BANNER_FLAG + timedelta(minutes=i, seconds=13),
            "web-frontend",
            "WARN",
            "new-cart-banner: image asset served from fallback CDN",
        )
    return [r for r in rows if START <= r["timestamp"] <= END]


def make_traces(rng: random.Random) -> list[dict]:
    rows: list[dict] = []

    def span(trace, span_id, parent, service, name, kind, start, dur_ms, error=False, **attrs):
        end = start + timedelta(milliseconds=dur_ms)
        rows.append(
            {
                "trace_id": trace,
                "span_id": span_id,
                "parent_span_id": parent,
                "service": service,
                "name": name,
                "kind": kind,
                "start_time": start,
                "end_time": end,
                "duration_ms": round(dur_ms, 3),
                "status_code": "error" if error else "ok",
                "status_message": "context deadline exceeded" if error else None,
                "attributes": {k: str(v) for k, v in attrs.items()},
            }
        )

    for t in minutes(START, END):
        for _ in range(3):
            start = t + timedelta(seconds=rng.randint(0, 50))
            trace = f"{rng.getrandbits(128):032x}"
            ids = [f"{rng.getrandbits(64):016x}" for _ in range(5)]
            p = pool_pressure(start)
            acquire = 1 + 4500 * p**2 * rng.uniform(0.6, 1.2)
            query = 3 + abs(rng.gauss(0, 1))
            pay = 110 + abs(rng.gauss(0, 15))
            failed = p > 0.5 and rng.random() < p * 0.3
            checkout = acquire + query + pay + 8
            span(
                trace,
                ids[0],
                None,
                "web-frontend",
                "POST /checkout",
                "server",
                start,
                checkout + 15,
                failed,
                **{"http.status_code": 504 if failed else 200},
            )
            s1 = start + timedelta(milliseconds=5)
            span(
                trace, ids[1], ids[0], "checkout-api", "PlaceOrder", "server", s1, checkout, failed
            )
            s2 = s1 + timedelta(milliseconds=2)
            span(
                trace,
                ids[2],
                ids[1],
                "checkout-api",
                "db.pool.acquire",
                "internal",
                s2,
                acquire,
                failed,
                **{"db.pool.name": "orders"},
            )
            s3 = s2 + timedelta(milliseconds=acquire)
            span(
                trace,
                ids[3],
                ids[1],
                "orders-db",
                "INSERT orders",
                "client",
                s3,
                query,
                **{"db.system": "postgresql"},
            )
            s4 = s3 + timedelta(milliseconds=query + 1)
            span(trace, ids[4], ids[1], "payments-gateway", "Charge", "client", s4, pay)
        if rng.random() < 0.5:
            start = t + timedelta(seconds=rng.randint(0, 50))
            trace = f"{rng.getrandbits(128):032x}"
            root, child = f"{rng.getrandbits(64):016x}", f"{rng.getrandbits(64):016x}"
            dur = service_latency("search-api", start, rng) * 1000
            span(trace, root, None, "search-api", "GET /search", "server", start, dur)
            span(
                trace,
                child,
                root,
                "search-index",
                "Query",
                "client",
                start + timedelta(milliseconds=2),
                dur * 0.7,
            )
    return [r for r in rows if r["end_time"] <= END]


def make_events() -> list[dict]:
    def ev(t, source, message, **extra):
        return {
            "timestamp": t.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "source": source,
            "message": message,
            **extra,
        }

    return [
        ev(
            START + timedelta(minutes=37),
            "kubernetes",
            "Successfully pulled image",
            type="Normal",
            object="pod/web-frontend-6c9d-xk2pq",
            service="web-frontend",
        ),
        ev(
            SEARCH_DEPLOY,
            "kubernetes",
            "Scaled up replica set search-api-7f4b to 3",
            type="Normal",
            object="deployment/search-api",
            service="search-api",
        ),
        ev(
            SEARCH_DEPLOY + timedelta(minutes=1),
            "kubernetes",
            "Readiness probe failed: HTTP 503",
            type="Warning",
            object="pod/search-api-7f4b-9mzl2",
            service="search-api",
        ),
        ev(
            POOL_CUT,
            "kubernetes",
            "ConfigMap checkout-api-config updated",
            type="Normal",
            object="configmap/checkout-api-config",
            service="checkout-api",
        ),
        ev(
            BANNER_FLAG,
            "other",
            "Flag new-cart-banner rollout 10%",
            type="FlagChange",
            object="flag/new-cart-banner",
            service="web-frontend",
        ),
        ev(
            T0,
            "alarm",
            "CheckoutLatencyP99High firing",
            type="Alert",
            severity="page",
            service="checkout-api",
        ),
        ev(
            POOL_REVERT,
            "kubernetes",
            "ConfigMap checkout-api-config updated",
            type="Normal",
            object="configmap/checkout-api-config",
            service="checkout-api",
        ),
        ev(
            POOL_REVERT + timedelta(minutes=6),
            "alarm",
            "CheckoutLatencyP99High resolved",
            type="Alert",
            severity="page",
            service="checkout-api",
        ),
    ]


def generate(out: Path, seed: int = 7) -> None:
    tel = out / "telemetry"
    write_table("metrics", make_metrics(random.Random(seed)), tel / "metrics.parquet")
    write_table("logs", make_logs(random.Random(seed + 1)), tel / "logs.parquet")
    write_table("traces", make_traces(random.Random(seed + 2)), tel / "traces.parquet")
    (tel / "events.json").write_text(json.dumps(make_events(), indent=2) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--out", type=Path, default=Path("packs/example-checkout-latency"))
    args = parser.parse_args()
    generate(args.out, args.seed)
    print(f"wrote telemetry to {args.out / 'telemetry'} (seed {args.seed})")


if __name__ == "__main__":
    main()

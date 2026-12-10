---
date: "2025-03-11T10:05:00Z"
title: "Inventory API timeouts during restock import (synthetic)"
services: [inventory-api, orders-db]
severity: sev3
failure_mode: "database client limit lowered; requests waiting for a free client"
---
Synthetic history entry (fictional company and services).

**Impact:** inventory lookups timed out for 25 minutes; checkout fell back to cached stock.

**What happened:** a deploy lowered the inventory-api database client limit while the
nightly restock import was still running. Requests queued inside the service waiting for
a free database client; orders-db itself stayed healthy (CPU and query latency normal).

**How it was found:** `db_pool_wait_seconds` on inventory-api climbed right after the
deploy; orders-db dashboards were flat.

**Fix:** reverted the deploy. Follow-up: alert on client wait time, not just DB health.

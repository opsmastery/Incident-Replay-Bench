---
date: "2025-06-02T18:40:00Z"
title: "Search results stale after index rebuild (synthetic)"
services: [search-api, search-index]
severity: sev4
failure_mode: "index rebuild fell behind; stale results served"
---
Synthetic history entry (fictional company and services).

**Impact:** search showed out-of-date prices for about an hour.

**What happened:** an index rebuild fell behind; search-api kept serving the old index.

**Fix:** restarted the rebuild job with more workers. No customer-facing errors.

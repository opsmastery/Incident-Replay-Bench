# checkout-api runbook (synthetic)

- High latency: check DB pool wait time (`db_pool_wait_seconds`), then orders-db health.
- Do not restart orders-db during business hours without the DBA on-call.

# checkout-api runbook (synthetic)

_Last reviewed 2023-02, before the orders-db migration to the new cluster._

- High checkout latency: almost always orders-db. Check the orders-db slow-query log and
  replica lag first.
- If orders-db replica lag is above 30 s, fail over orders-db to the standby; checkout
  latency recovers within a few minutes.
- A restart of orders-db clears lock pile-ups when the slow-query log shows many waiting
  updates.

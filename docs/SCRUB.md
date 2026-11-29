# Scrubbing a pack (`bench pack scrub`)

Captured packs carry hostnames, IP addresses, emails and sometimes secrets. `bench pack scrub`
writes a copy with each of them replaced by a **stable pseudonym**: the same value becomes
the same replacement in every file (logs, traces, metrics labels, topology, runbooks,
`truth.yaml`), so the incident still makes sense, but identities don't survive.

```bash
export IRB_SCRUB_SALT='a long random secret you keep'   # at least 16 characters
bench pack scrub packs.local/checkout-outage --out packs/checkout-outage \
  --domain corp.example --domain corp.internal --replace names.yaml
bench pack validate packs/checkout-outage
```

Pseudonyms are HMAC-SHA256 of each value with the salt. Keep the salt: with it, a re-run
gives the same pseudonyms (so a pack can be re-captured and re-scrubbed consistently);
without it, nobody can confirm a guess about what a pseudonym stands for.

## What is replaced

In this order:

| Kind | Matches | Becomes |
| --- | --- | --- |
| `replace` | literal strings from `--replace` (a YAML mapping), longest first | your replacement |
| `secret` | values after `password`, `secret`, `token`, `api_key`, `access_key`, `client_secret`, `authorization`, `bearer` (8+ characters); JWTs; AWS access key ids; GitHub tokens | `redacted-<hash>` |
| `email` | email addresses (case-insensitive) | `user-<hash>@example.invalid` |
| `host` | hostnames under a `--domain` you name, and the domain itself (case-insensitive) | `host-<hash>.internal.example` |
| `ipv4`, `ipv6` | addresses other than loopback and unspecified | an address in `10.0.0.0/8` or `fd00::/8` |

Left alone: trace and span ids, timestamps, metric names, enum columns (span kind, status,
metric type), loopback addresses, version strings like `v1.2.3.4`. Service ids are only
touched if they contain a named domain; `topology.json` and `truth.yaml` are scrubbed the
same way, so they stay consistent with the telemetry.

Names of companies, products and people are **not** found automatically: list them in the
`--replace` file. Hostnames outside the domains you name are not replaced either.

## Files

Text files (`.json`, `.jsonl`, `.yaml`, `.yml`, `.md`, `.txt`, `.csv`) and the telemetry
Parquet tables are scrubbed. Anything else is copied and listed as "copied without
scrubbing": check those by hand. The source pack is never modified, and the output folder
must be new and outside it. Name the output folder after the pack id, or validation fails.

## Before publishing

Scrubbing is a tool, not a guarantee. Read the scrubbed pack, run `bench pack validate`
(its leak scanner also reads the logs), and keep private packs private (SPEC.md).

Implementation: `src/replay_bench/scrub.py`.

# bench bundle

Grades a batch and writes a `.tar.gz` with every run's harness card, transcript, diagnosis and outcome, `checks.json` (truth text redacted) and `bundle.json` (file hashes, pack fingerprint, truth hash). Anyone with the pack can re-grade it with `bench score --verify`.

```bash
bench bundle runs/<batch-folder>
bench score --verify runs/<batch-folder>.bundle.tar.gz
```

| Flag | Default | Meaning |
|---|---|---|
| `batch` | required | Batch folder written by `bench run` |
| `--pack` | from the harness cards | Pack directory, or an id |
| `--out` | `<batch>.bundle.tar.gz` | Bundle file |
| `--seed` | 0 | Bootstrap seed |

Deterministic. Not signed yet.

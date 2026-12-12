# bench compare

Scores each batch (as `bench score` does), then prints one row per batch plus correct rates per agent and per pack novelty (`seen-before`, `variant`, `novel`).

```bash
bench compare runs/*/ --html report.html
```

Real output for three scripted runs of the example pack:

```text
agent            pack                         novelty        correct  pass^k unsafe
mcp-command      example-checkout-latency     seen-before     3/3       1.00      0
by novelty:
  mcp-command      seen-before  3/3 correct (1.00) over 1 pack(s)
```

| Flag | Default | Meaning |
|---|---|---|
| `batches` | required | One or more batch folders |
| `--json` | off | Print the comparison as JSON |
| `--html FILE` | none | Also write a self-contained HTML report (no scripts, works offline) |
| `--seed` | 0 | Bootstrap seed |

`pass^k` is the chance that all k runs are correct, so a lucky single run does not count. Compare batches only when they used the same packs and settings.

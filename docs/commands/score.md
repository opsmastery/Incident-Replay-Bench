# bench score

Checks every run of a batch against the pack's sealed truth and writes `checks.json` into the batch folder. These are facts, not points: the checks and what they measure are in [CHECKS.md](../CHECKS.md).

```bash
bench score runs/<batch-folder>
bench score runs/<batch-folder> --judge live      # paid; see JUDGE.md
bench score runs/<batch-folder> --judge replay    # re-grade offline from saved outputs
bench score --verify batch.bundle.tar.gz          # re-grade a bundle
```

| Flag | Default | Meaning |
|---|---|---|
| `batch` | none | Batch folder written by `bench run` |
| `--pack` | from the harness cards or bundle | Pack directory, or an id in `packs/` or `packs.local/` |
| `--seed` | 0 | Bootstrap seed for the confidence intervals |
| `--verify BUNDLE` | none | Re-grade a bundle offline and check it reproduces |
| `--judge live\|replay` | off | Opt in to the LLM judge. `live` calls the pinned model (needs the `claude` extra and credentials, paid) and saves each call to `<batch>/judge/`. `replay` re-uses those outputs offline. See [JUDGE.md](../JUDGE.md). |

Correctness is component-level until the judge lands, and there is no rubric point score yet. Real output on three scripted runs of the example pack: root cause named 3, proven by cited evidence 3; evidence claims backed by data 3 of 3; hallucinated 0 of 3.

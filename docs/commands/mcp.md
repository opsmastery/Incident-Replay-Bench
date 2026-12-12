# bench mcp

The operator MCP server, over stdio: list, validate and inspect packs, and seed and capture lab incidents. **Never give it to an agent under test.** It is for the person running the bench. Design is in [ADR 0006](../adr/0006-operator-mcp.md) and [OPERATOR-MCP.md](../OPERATOR-MCP.md).

```bash
bench mcp --packs-dir packs --lab-config lab.yaml
```

| Flag | Meaning |
|---|---|
| `--packs-dir`, `--scenarios-dir`, `--runs-dir` | Where packs, scenarios and seeding run records live |
| `--lab-config FILE` | Enables `seed_incident` and `reset_lab`, which plan unless `dry_run=false` |
| `--capture-config FILE` | Enables `capture_pack` |
| `--bench-runs-dir`, `--run-config`, `--registry` | For `start_run` |
| `--show-truth` | Reveals truth-derived details. Raw `truth.yaml` is never returned. |

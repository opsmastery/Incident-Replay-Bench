# Agent registry

`agents/registry.yaml` lists the agents the benchmark runs (IRB-312). `bench run` reads it
to build an agent's adapter and to decide whether a pack applies to the agent at all; the
harness card and `checks.json` record the entry, so every result names exactly what ran.

```yaml
registry_version: 1
agents:
  k8sgpt:                       # illustration only; the id: bench run --agent k8sgpt
    name: K8sGPT
    version: "1.2.3"            # the pinned version a run used (example value)
    license: Apache-2.0
    repo: https://github.com/k8sgpt-ai/k8sgpt
    adapter: mypkg.adapters:K8sGptAdapter   # a built-in name or package.module:Class
    pack_tags: [kubernetes]     # optional: the pack needs one of these tags
    notes: reads Kubernetes state only      # optional, for people; not on the card
```

| Field | Required | Meaning |
| --- | --- | --- |
| `name`, `version`, `license`, `repo` | yes | what the agent is; `version` is the one runs pin |
| `adapter` | yes | what `bench run` builds: a built-in (`claude`, `claude-code`, `openhands`, `holmesgpt`, `aurora`, `opensre`, `k8sgpt`, `mcp-command`) or `package.module:Class` |
| `pack_tags` | no | empty or missing: every pack. Otherwise the agent applies only to packs whose manifest `tags` include at least one of these (case-insensitive) |
| `notes` | no | prose for people |

## Not applicable is not a failure

Some agents can only work some incidents: K8sGPT reads Kubernetes state, so a pack without
the `kubernetes` tag gives it nothing to work with. For such a pack `bench run` prints
`N/A <pack>: not applicable (<agent> supports only packs tagged ...)`, writes nothing and
exits 0. A comparison across agents must show these packs as "not applicable", never as
failed runs (IRB-409).

Pack tags are harness-only (they can hint at the cause): the check runs in `bench run`
before any agent starts and nothing about it reaches the agent.

## Commands

```bash
bench agents                       # list the registry (agents/registry.yaml)
bench run --pack my-pack --agent claude --registry agents/registry.yaml
```

Without `--registry`, `bench run` uses `agents/registry.yaml` when it exists in the current
folder. An agent missing from the registry still runs, with a warning, and its harness card
records `registry: null`.

Implementation: `src/replay_bench/registry.py`.

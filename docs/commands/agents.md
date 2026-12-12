# bench agents

Lists the agents in the registry and the pack tags each one supports.

```bash
bench agents
bench agents --registry agents/registry.yaml
```

The registry is `agents/registry.yaml` by default. Each entry has an id, an adapter, notes and the tags a pack must have for the agent to run (for example K8sGPT needs `kubernetes`). The format is in [AGENT-REGISTRY.md](../AGENT-REGISTRY.md), and adapter details in [ADAPTERS.md](../ADAPTERS.md).

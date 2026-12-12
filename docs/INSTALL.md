# Install

`irb` is the project's short name. The command is `bench`, and the Python package is `incident-replay-bench` (import name `replay_bench`).

## Requirements

- Python 3.10 or later (CI runs 3.10 to 3.13)
- [uv](https://docs.astral.sh/uv/), or pip
- Linux or macOS. CI runs on Linux only.

## From source

There is no PyPI package and no tagged release yet. Install from a clone:

```bash
git clone https://github.com/opsmastery/Incident-Replay-Bench.git
cd Incident-Replay-Bench
uv venv && source .venv/bin/activate
uv pip install -e ".[telemetry,mcp]"
bench --version
```

| Extra | Adds | Needed for |
|---|---|---|
| `telemetry` | DuckDB, PyArrow | Reading and writing pack telemetry. Needed for every run. |
| `mcp` | The MCP SDK (2.x) | `bench serve`, `bench run`, `bench mcp` |
| `claude` | The Anthropic SDK | `--agent claude` and `--judge live`. Calls a paid API. |
| `dev` | pytest, ruff | Contributing |

Check your install with the free scripted agent. No API key, no cost, see the [quickstart](QUICKSTART.md).

## Verifying what you installed

Until releases exist, verify a clone by its commit: `git log -1 --format=%H` and compare with the commit you meant to install. Signed release archives, with checksums and signatures, will be documented here when the first release is tagged. This page will say so when that changes.

## Other agents

Agent adapters need their own tools installed at the pinned versions, for example HolmesGPT, OpenSRE or K8sGPT. The pins are in [ADAPTERS.md](ADAPTERS.md). Run them on a machine and with credentials you are comfortable using, since an agent under test is software you did not write.

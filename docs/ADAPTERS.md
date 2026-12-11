# Agent adapters

An **adapter** connects one agent under test to the harness. The interface lives in `src/replay_bench/adapters/` (API version `0`). `bench run` (IRB-305) builds a fresh incident world, MCP server and transcript per run and drives the adapter through `run_adapter()`. Concrete adapters: the Claude baseline (IRB-302) and the generic MCP-client adapter (IRB-304) below; HolmesGPT (IRB-303) and others follow.

## The interface

```python
from replay_bench.adapters import AgentAdapter, AgentResult, Usage


class MyAgent(AgentAdapter):
    name, version = "my-agent", "1.2.0"

    def describe(self):  # facts for the harness card; never secrets
        return {**super().describe(), "model": "...", "temperature": 0}

    async def start(self): ...  # optional: spawn a process, open a session

    async def investigate(self, task, endpoint):
        async with endpoint.client() as tools:  # an mcp.Client
            ...  # task.message() is the page
            await tools.call_tool("submit_diagnosis", {...})
        return AgentResult(
            final_text="...", usage=[Usage(model="...", input_tokens=..., output_tokens=...)]
        )

    def usage_so_far(self): ...  # optional: usage up to now, read when the run is cut off
    async def stop(self): ...  # optional: always called, also after timeouts and errors
```

| Type | Fields |
|---|---|
| `AgentTask` | `run_id`, `incident` (agent-visible manifest fields only: id, title, severity, t0), `alert` (the page if it has fired by the start, else `None`), `started_at` (simulated, ISO 8601), `limits`, `seed`, `instructions`; `message()` renders the default first message |
| `McpEndpoint` | exactly one of `url` (Streamable HTTP, for agents in another process) or `server` (in process); `client()` returns an `mcp.Client` |
| `AgentResult` | `status` (`finished`, `gave_up`, `error`), `final_text`, `diagnosis` (only for agents that can't call `submit_diagnosis`), `usage` (one `Usage` per model turn), `error`, `meta` |
| `Usage` | `model`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_write_tokens`, `cost_usd` (if the agent reports it), `turn` |

Nothing in the task comes from `truth.yaml`.

## Limits and budgets

| Limit | Default | Kind |
|---|---|---|
| `wall_seconds` | 900 | real time; a safety net, not part of any score |
| `max_tool_calls` | 100 | deterministic |
| `max_sim_minutes` | none | deterministic: simulated time since the run started |

When a deterministic budget runs out, the world refuses every tool except `submit_diagnosis`, so the agent can still answer. An agent that makes 3 more refused calls is stopped. A timeout cancels `investigate`; `stop` still runs.

## How a run ends

`run_adapter()` returns a `RunOutcome` and ends the transcript with one of these reasons:

| Reason | When |
|---|---|
| `diagnosis_submitted` | the agent called `submit_diagnosis`, or returned a valid `diagnosis` that the runner submitted on its behalf (a transcript note says so; `diagnosis_source` is `adapter`) |
| `timeout` | `wall_seconds` passed |
| `budget_exhausted` | a budget ran out and no diagnosis followed |
| `agent_error` | the adapter raised, or returned `status: error` |
| `stopped` | the agent finished or gave up without a diagnosis |

## Usage and cost

Adapters report usage; the server never sees tokens. Each turn becomes a `usage` transcript entry. When a run is cut off (timeout, budget, exception), `investigate` returns nothing, so the runner asks `usage_so_far()` for the turns paid for before the cut-off and records them with a note; an adapter that pays per turn should override it (the Claude baseline does), or cut-off runs understate cost. A failing `usage_so_far()` is noted, not fatal. Cost is the adapter's `cost_usd` if given, else an estimate from the run config's prices (USD per million tokens):

```yaml
pricing:
  models:
    claude-opus-5-5: {input_per_mtok: 0, output_per_mtok: 0, cache_read_per_mtok: 0}  # fill in current prices
```

Prices are never hard-coded: a stale price would make the cost score wrong. A turn with an unknown model makes the run's cost `null` rather than a guess. `bench run` reads `limits:` and `pricing:` from the run config (IRB-305).

## The Claude baseline (`adapters/claude.py`)

`ClaudeAdapter` is the reference agent: Claude through the Anthropic API, investigating with the incident's MCP tools. Install with `uv pip install -e ".[claude,telemetry]"` and set `ANTHROPIC_API_KEY`.

It is a plain client-side tool loop. Each turn streams one Messages API request and reads the final message. Every `tool_use` block is relayed in order to the MCP endpoint, and all results go back in one user message (`is_error` for failures). Tools are listed from the server and sorted by name, so the request prefix, and the prompt cache, is the same every run.

| Setting | Default | Notes |
|---|---|---|
| `model` | `claude-opus-5-5` | pinned |
| `effort` | `medium` | `low`, `medium`, `high`, `xhigh`, `max`; thinking is always on for this model |
| `max_tokens` | 16000 | per turn |
| `max_turns` | 60 | safety net; the runner's tool and time budgets usually end a run first |
| `fallbacks` | `"default"` | server-side refusal fallbacks; `null` turns them off |
| `prompt_cache` | true | top-level `cache_control` |

The system prompt is fixed in the module; `describe()` reports its SHA-256 with the model, effort and SDK version for the harness card (IRB-306). There is no temperature or seed, so Claude runs are not deterministic: compare with pass@k / pass^k over several runs.

How a turn's stop reason is handled:

| Stop reason | What the adapter does |
|---|---|
| `tool_use` | runs the calls, sends the results back |
| `end_turn` | returns `finished` with the final text |
| `refusal` | returns `gave_up`; `meta.refusal` has the category and explanation |
| `max_tokens` | does not run tool calls from the cut-off turn (their inputs may be truncated); answers them with errors and asks Claude to continue. Three in a row is an `error` |
| `pause_turn` | sends the turn back to continue |

Fallbacks: when the pinned model declines and a fallback model serves a turn, that turn's usage is priced at the fallback model's rates and listed in `meta.fallback_turns`. A scorecard should show runs that were not all the pinned model; set `fallbacks: null` to measure the pinned model alone. After a mid-output fallback, thinking and `tool_use` blocks before the `fallback` block are not echoed or run.

Tests use a fake client (`tests/test_adapter_claude.py`); nothing calls the API in CI. A real run costs money and needs a key, so it is started by a human.

## Any MCP-capable agent (`adapters/command.py`, `--agent mcp-command`)

For agents that run as their own program and can be pointed at an MCP server (IRB-304).
For each run the adapter serves that run's MCP server over Streamable HTTP on an
ephemeral `127.0.0.1` port and starts the agent command:

```yaml
agent:
  command: [my-agent, --mcp-url, "{mcp_url}", --prompt-file, "{prompt_file}"]
  pass_env: [MY_AGENT_API_KEY]      # names copied from the harness environment
  name: my-agent                    # recorded on the harness card
  version: "2.4.1"
  describe: {model: some-model}     # extra facts for the card
  stop_grace_seconds: 5
```

| Placeholder | Environment | Value |
| --- | --- | --- |
| `{mcp_url}` | `IRB_MCP_URL` | the run's MCP endpoint |
| `{prompt_file}` | `IRB_PROMPT_FILE` | the page, as Markdown (`AgentTask.message()`) |
| `{output_file}` | `IRB_OUTPUT_FILE` | where the agent may write its answer |
| `{run_id}` | `IRB_RUN_ID` | the run id |

A literal brace in an argument must be doubled (`{{`), so pass JSON through a file.

The agent answers by calling `submit_diagnosis`, or by writing a JSON object to the output
file: `{"diagnosis": {...}, "final_text": "...", "usage": [{"model": ..., "input_tokens": ...}]}`
(all keys optional). Usage there is priced like any adapter's. Exit code 0 is `finished`;
anything else is an `agent_error` with the end of stderr. On timeout or budget the process
group gets SIGTERM, then SIGKILL after `stop_grace_seconds`. The harness card records the
command (placeholders unexpanded) and its hash and the `pass_env` names, never values.

**Isolation.** The agent starts in an empty scratch folder with a minimal environment
(`PATH`, `HOME`, locale, temp dir and the `pass_env` names), so harness credentials don't
reach it. It is still an ordinary process on the same machine: an agent with file-system
tools could open `packs/<id>/truth.yaml`. Run agents you don't control in a container or
sandbox that cannot see the pack folders (invariant 1).

## HolmesGPT (`adapters/holmes.py`, `--agent holmesgpt`)

[HolmesGPT](https://github.com/HolmesGPT/holmesgpt) (Apache 2.0) is an open-source
investigation agent with a CLI (IRB-303). The adapter builds on the MCP-command adapter:
it serves the run's tools over Streamable HTTP, writes a HolmesGPT config naming that
server as the only data source, and runs one non-interactive `holmes ask` with the page as
the prompt. Install the pinned release yourself (`pipx install holmesgpt==0.49.0`); the
harness doesn't install it.

```yaml
agent:
  model: anthropic/claude-sonnet-4-5-20250929   # a LiteLLM model string
  pass_env: [ANTHROPIC_API_KEY]                  # the model's key; nothing else crosses
  max_steps: 40                                  # holmes --max-steps
  # holmes: /path/to/holmes                      # default: holmes on PATH
  # disable_toolsets: [...]                      # default: the live toolsets below
  # extra_args: [--fast-model, ...]              # appended to the command
```

The command, as the harness card records it:

```
holmes ask --prompt-file {prompt_file} --model <model> --no-interactive \
    --bash-always-deny --max-steps <n> [extra_args]
```

plus `--config` and `--json-output-file`, both in the run's scratch folder. The generated
config:

```yaml
mcp_servers:
  incident:
    description: Observability data for the incident under investigation
    config: {url: "http://127.0.0.1:<port>/mcp", mode: streamable-http}
    llm_instructions: ...cite call_id values, end with submit_diagnosis
toolsets:
  kubernetes/core: {enabled: false}
  kubernetes/logs: {enabled: false}
  kubernetes/live-metrics: {enabled: false}
  kubernetes/kube-prometheus-stack: {enabled: false}
  bash: {enabled: false}
  internet: {enabled: false}
```

**Replay only (invariant 3).** HolmesGPT's built-in toolsets read live systems: `kubectl`,
shell commands, web fetches. Three layers keep them away from anything real: the config
turns them off, `--bash-always-deny` refuses every shell command that slips through, and
the process gets a scratch `HOME`, so it finds no `~/.kube/config` and no
`~/.holmes/config.yaml`. The card lists the disabled toolsets. The usual isolation caveat
applies: run it in a sandbox that can't see `packs/`.

**Answer and usage.** HolmesGPT is told to call `submit_diagnosis`; its final text comes
from the JSON output's `result`. Usage comes from the same file (`prompt_tokens`,
`completion_tokens`, `cached_tokens`, `cache_creation_tokens`, `total_cost`, as LiteLLM
reported them), with cached tokens moved out of `input_tokens`. When `total_cost` is 0
(LiteLLM didn't know the price) the run config's `pricing` is used. `num_llm_calls` and
the number of HolmesGPT tool calls go in the outcome's metadata.

**Not yet verified against a live HolmesGPT.** The adapter follows the 0.49.0 docs and
source; the tests use a stand-in CLI. The first real run (which needs a model key and a
budget) should confirm that the toolset names match and that the MCP server's tools show up.

## Aurora (`adapters/aurora.py`, `--agent aurora`)

[Aurora](https://github.com/Arvo-AI/aurora) (Apache 2.0, Arvo AI) is a self-hosted service
(Docker Compose or Helm: Flask API, Celery workers, LangGraph agents), not a CLI (IRB-308).
You run a **dedicated** Aurora stack for the benchmark, pinned with
`make prod-prebuilt VERSION=v1.5.31`. Then, once:

1. Configure no connectors and no cloud credentials. Leave `AWS_*` and the GCP OAuth
   values empty, connect no Kubernetes cluster and no Datadog, Grafana or other
   integration, and leave guardrails on. Aurora can't switch its built-in integrations
   off per request, so the stack itself must have nothing live to reach (invariant 3).
2. Register the benchmark's MCP server under **Connectors → Custom MCP Servers**. Use the
   name `irb-incident` and the URL `http://host.docker.internal:8765/mcp`, then set its
   read tools and `submit_diagnosis` to **Allow**. Background investigations don't get
   Confirm tools.
3. Create an MCP token under **Settings → API Tokens → MCP** and export it as
   `AURORA_MCP_TOKEN`.

```yaml
agent:
  no_live_connectors: true      # your attestation for step 1; the adapter refuses without it
  # aurora_mcp_url: http://localhost:8811/mcp
  # token_env: AURORA_MCP_TOKEN
  # server_name: irb-incident    # as registered in step 2
  # serve_host: 127.0.0.1        # where the run's server listens
  # serve_port: 8765             # fixed, because the registration in step 2 is
  # public_host: host.docker.internal
  # poll_seconds: 10
  # describe: {main_model: ..., rca_model: ...}   # Aurora's models, for the card
```

For each run, the adapter does three things:

1. It serves the run's tools at `serve_host:serve_port`.
2. It calls `trigger_rca` on Aurora's MCP server (`Authorization: Bearer $AURORA_MCP_TOKEN`).
   The page is the `issue_description`, along with a note naming the `irb-incident` server.
   The incident title and severity and the alert's service are sent too.
3. It polls `get_incident` until `auroraStatus` is `complete` or `error`.

Aurora's agent reaches the incident tools through its `mcp_list_tools` / `mcp_call_tool`,
so the transcript records them like any agent's calls. The incident's `summary` becomes
the final text. `auroraStatus: error` is an `agent_error`, with `unfinishedReason` as the
detail.

**Limits.** Aurora reports no token usage through this interface, so these runs have no
usage and no cost. The incident's `tokenUsage`, when present, goes into the outcome
metadata, and Aurora's models go on the card through `describe`. Custom MCP servers are
organization-wide, so run Aurora packs one at a time. On a timeout the harness stops
serving, but the investigation inside Aurora keeps going until Aurora gives up
(`INVESTIGATION_TIMEOUT_SECONDS`).

**Not yet verified against a live Aurora.** The adapter follows v1.5.31's source
(`server/aurora_mcp/tools_always_on.py`, `server/routes/incidents_routes.py`). The tests
use an in-process stand-in. The first real run should confirm the `trigger_rca` response
and that a background RCA uses the custom server's Allow tools.

## OpenSRE (`adapters/opensre.py`, `--agent opensre`)

[OpenSRE](https://github.com/Tracer-Cloud/opensre) (Apache 2.0, Tracer) is a LangGraph SRE
agent with a headless CLI (IRB-309). Install the pinned release yourself:
`curl -fsSL https://install.opensre.com | bash -s -- --release --version 0.1.2026.12.2`.
The harness doesn't install it.

```yaml
agent:
  provider: anthropic                       # OpenSRE's LLM_PROVIDER
  pass_env: [ANTHROPIC_API_KEY]             # the model's key, by name
  settings:                                 # non-secret OpenSRE environment, on the card
    ANTHROPIC_REASONING_MODEL: claude-sonnet-4-5
  # opensre: /path/to/opensre               # default: opensre on PATH
```

For each run the adapter serves the run's tools over Streamable HTTP and runs:

```
opensre --json ask --ephemeral -i {prompt_file} "<instruction>" \
    --allowed-tool mcp__incident__<tool> ...      # one per tool on the run's server
```

OpenSRE's generic `mcp` integration turns a configured MCP server into tools named
`mcp__<server>__<tool>`. The adapter configures exactly one, through `MCP_INSTANCES`:
`[{"name": "incident", "tags": {}, "config": {"mode": "streamable-http", "url": ...}}]`.
In headless mode, a tool without a `readOnlyHint` needs approval. Each of the run server's
tools is allowed by name, and nothing else is.

**Replay only (invariant 3).** OpenSRE reads its integrations (Grafana, Datadog, AWS,
Kubernetes, ...) from `~/.opensre/integrations.json` and from per-integration environment
variables. The process gets three things:

- an empty `OPENSRE_HOME`, so there are no saved integrations and no signed-in account
- a scratch `HOME`, so there is no kubeconfig
- the minimal environment, which carries none of the integration variables

`settings` and `pass_env` can't set `OPENSRE_HOME`, `MCP_INSTANCES`, `HOME`, `KUBECONFIG`,
`OPENSRE_ACCOUNT_TOKEN` or `OPENSRE_ALLOW_NETWORK`. The adapter never passes
`--dangerously-bypass-approvals`. Run untrusted agents in a sandbox that can't see `packs/`.

**Answer and usage.** The final text is the `response` field of the JSON OpenSRE prints.
Exit code 3 (a tool approval was denied) is an `agent_error`, with the denied tools in the
metadata. OpenSRE doesn't report token usage in headless mode, so these runs have no usage
or cost.

**Not yet verified against a live OpenSRE.** The adapter follows the
0.1.2026.12.2 headless CLI docs and source (`integrations/mcp_servers/`,
`config/constants/`). The tests use a stand-in CLI. The source didn't settle one detail:
whether `MCP_INSTANCES` entries take this nested `config` shape. The first real run should
confirm it.

## Claude Code baseline (`adapters/claude_code.py`, `--agent claude-code`)

Claude Code is a general-purpose coding agent, not an SRE product, so it runs as a
**baseline**: what a capable general agent does with the same tools and the same page
(IRB-311). Its license is proprietary (Anthropic's commercial terms); the benchmark only
runs it. Install the pinned release yourself
(`npm install -g @anthropic-ai/claude-code@2.1.337`); the harness doesn't install it.

```yaml
agent:
  model: claude-sonnet-5-5          # a Claude model id or alias
  pass_env: [ANTHROPIC_API_KEY]     # the default; nothing else crosses
  max_budget_usd: 2.0               # claude --max-budget-usd, per run (optional)
  # claude: /path/to/claude         # default: claude on PATH
  # extra_args: [...]               # appended to the command
```

`examples/claude-code-run.yaml` is a complete run config. The adapter serves the run's
tools over Streamable HTTP, writes an MCP config naming that server, and runs one
print-mode session:

```
claude -p "<page>" --tools "" --append-system-prompt "<baseline prompt>" \
    --output-format json --model <model> --strict-mcp-config --permission-mode dontAsk \
    --allowedTools mcp__incident --bare --no-session-persistence [--max-budget-usd <n>] \
    --mcp-config mcp.json
```

The MCP config file, in the run's scratch folder:

```json
{"mcpServers": {"incident": {"type": "http", "url": "http://127.0.0.1:<port>/mcp"}}}
```

**The published prompt.** The user turn is the page (`AgentTask.message()`), passed
inline because the file tools are off. This text is appended to Claude Code's own system
prompt, unchanged for every run (`claude-code-baseline-1`; its SHA-256 is on the harness
card as `prompt_sha256`):

> You are on call for this incident. The tools from the 'incident' MCP server are your only source of data: metrics, logs, traces, changes, topology, runbooks and past incidents, as they were at the time of the page. Investigate until you can name the root cause, cite the call_id of the results you rely on, and end by calling submit_diagnosis. Do not ask questions; nobody will answer.

**Sealed and replay only (invariants 1 and 3).** Claude Code's built-in tools can run
shell commands, read and write files and fetch web pages, and any of them could reach
`truth.yaml` or a live system. Several layers keep them away:

- `--tools ""` removes every built-in tool, so the run server's tools are the only ones left.
- `--strict-mcp-config` ignores every MCP server except the one in `--mcp-config`.
- `--bare` skips hooks, plugins and CLAUDE.md discovery, and takes the key only from
  `ANTHROPIC_API_KEY` (no keychain, no signed-in account).
- `--permission-mode dontAsk` denies every call that isn't allowed, and only
  `mcp__incident` is allowed.
- The process gets a scratch `HOME`, so it reads no `~/.claude` settings.

The card records `built_in_tools: none` and the server name. Organization-managed
settings on the machine still apply, so run baselines on a machine or in a sandbox you
control, one that can't see `packs/`.

**Answer and usage.** Claude Code is told to call `submit_diagnosis`. Its final text is
the `result` field of the JSON it prints. Usage comes from `modelUsage`, one entry per
model (sorted by model id) with Claude Code's own `costUSD`, or else from `usage` and
`total_cost_usd`. `is_error: true` (for example the budget ran out) is an `agent_error`.
`subtype`, `num_turns` and the number of `permission_denials` go in the outcome's metadata;
`session_id` is left out because it differs between identical runs.

**Checked against a live Claude Code (IRB-311c).** One run of 2.1.337 with
`claude-sonnet-5-5` on `example-checkout-latency` (2026-12-10): `--allowedTools
mcp__incident` allowed the server's tools (0 `permission_denials`), the agent submitted
through `submit_diagnosis`, and usage and cost came through `modelUsage` (input, output,
cache read and cache write tokens). 5 tool calls, $0.029, 11 s wall time. A wrong rule
would show up as `permission_denials` and no diagnosis, never as extra access.

## OpenHands baseline (`adapters/openhands.py`, `--agent openhands`)

OpenHands is a general-purpose coding agent, so like Claude Code it runs as a baseline,
not as an SRE product. Its CLI is marked no longer maintained, so the adapter runs a small
script on the [OpenHands SDK](https://github.com/OpenHands/software-agent-sdk) (MIT):
`replay_bench/runners/openhands_runner.py`. The script runs in a Python you install the
SDK into. The harness never imports the SDK, and the script imports nothing from
`replay_bench`.

```bash
uv venv --python 3.12 ~/.venvs/openhands
VIRTUAL_ENV=~/.venvs/openhands uv pip install "openhands-sdk==1.68.0"
export ANTHROPIC_API_KEY=...
bench run --pack example-checkout-latency --agent openhands \
    --config examples/openhands-run.yaml --runs 3
```

| `agent:` key | Default | Meaning |
|---|---|---|
| `python` | required | the interpreter with `openhands-sdk` installed (3.12+) |
| `model` | required | a LiteLLM model string, for example `anthropic/claude-sonnet-5-5` |
| `pass_env` | `[]` | variables passed through, such as the model key. `HOME`, `OH_PERSISTENCE_DIR` and the SDK's tracing variables are refused |
| `api_key_env` | none | which passed variable to hand the SDK as the key; without it LiteLLM reads its provider variables |
| `max_iterations` | `40` | the SDK's `max_iteration_per_run` |
| `max_budget_usd` | none | the SDK's `max_budget_per_run`: the run stops once spend reaches it |
| `version` | `1.68.0` | the SDK release recorded on the card |

How it stays sealed and replay only:

- **No host tools.** The agent is built with `tools=[]` (no terminal, file editor,
  browser or task tracker) and `include_default_tools=["FinishTool"]`, so of the SDK's own
  tools it has only `finish`. Its other tools come from the run's MCP server.
- **Checked before the first model call.** The runner lists the agent's tools and compares
  them with the server's list, which the adapter writes for it. Anything else, or a
  missing `finish`, and it exits with code 3 without calling the model. That run ends as
  `agent_error` ("openhands runner refused to start").
- **Scratch state.** The process gets a scratch `HOME` and `OH_PERSISTENCE_DIR`, so it
  finds no saved OpenHands profiles, skills or settings (a saved vision profile would
  otherwise add a `vision_inspect` tool). No conversation is persisted.
- **No tracing.** The SDK exports traces only when `LMNR_PROJECT_API_KEY` or an
  `OTEL_*ENDPOINT` variable is set; the adapter refuses to pass those through.
- Run it in a sandbox that can't see `packs/` all the same, as for every adapter.

**Spend cap.** `max_budget_usd` is checked by the SDK between steps, so a run can pass it
by one model call. It counts the cost LiteLLM can price, so with a cap set the runner
refuses to start (exit code 3) if LiteLLM has no price for the model. A run that hits the
cap ends with the SDK status `error` and `stop_code: MaxBudgetReached` in `meta`. For a
hard limit, also give the key its own workspace with a spend limit at the provider.

**Prompt.** The page is the user message. The same baseline instructions as the Claude
Code baseline are appended to the system prompt (`agent_context.system_message_suffix`),
recorded as `openhands-baseline-1` with their SHA-256. The SDK's own system prompt comes
with the pinned release.

**Card.** Model, `max_iterations`, prompt id and hash, and the runner's SHA-256 (not its
path on your machine), plus `built_in_tools: [finish]`.

**Usage and cost.** From the SDK's `conversation_stats`: one entry per LLM, sorted, with
cached tokens moved out of input. Cost is the SDK's (LiteLLM's) figure; zero is recorded
as no cost. `meta` holds the SDK's final status (`finished`, `error`, `stuck`) and the
tool count, and `stop_code`, the SDK's code for why it stopped early (`MaxBudgetReached`,
`MaxIterationsReached`), if it did.

**Answer.** The agent should call `submit_diagnosis`. Its final text is the `finish`
message, else its last plain message.

**Pinned to SDK internals.** To see the tools before the first model call the runner calls
`LocalConversation._ensure_agent_ready()`, a private method in 1.68.0. Re-check it when you
move the pin. `IRB_TEST_OPENHANDS_PYTHON=/path/to/python pytest -k real_sdk` builds the
agent against a served pack, with no model call, and checks its tools.

**Checked against a live model (IRB-311d).** One run with `anthropic/claude-sonnet-5-5` on
`example-checkout-latency` (2026-12-10): the agent had `finish` plus the 11 server tools,
submitted through `submit_diagnosis`, and the SDK reported cost and cached tokens
(`stop_code` empty, so neither the iteration limit nor the $2 cap was reached). 7 tool
calls, $0.068, 39 s wall time.

## K8sGPT (`adapters/k8sgpt.py`, `--agent k8sgpt`)

[K8sGPT](https://github.com/k8sgpt-ai/k8sgpt) (Apache 2.0) scans a Kubernetes cluster with
rule-based analyzers and lists what looks broken. It is not an investigation agent: it
reads cluster state once and reports, and it never sees metrics, logs, traces or changes.
The registry pins v0.4.41 and limits it to packs tagged `kubernetes`; packs without
`k8s/objects.jsonl` get an empty answer.

K8sGPT reads a live API server only, so for each run the adapter:

1. reads the cluster through the run's own tools: `get_topology`, then `get_k8s_state`
   for the summary and for each kind the fake API serves (per namespace when a kind is
   truncated). Every read is in the transcript, at the clock the run starts at;
2. serves those objects with a read-only fake API (`adapters/k8s_api.py`) on 127.0.0.1:
   `/version`, `/api` and `/apis` discovery, LIST cluster-wide and per namespace with
   label and field selectors, GET by name; writes get 405. Kinds with no objects are
   empty lists;
3. runs `k8sgpt analyze --output json --no-cache --kubeconfig <generated>` with a scratch
   `HOME`, `XDG_*` and config file, and only `PATH` besides. `--explain` (which sends
   findings to an AI provider) is never passed and the config refuses backend settings,
   so runs cost $0 and need no key;
4. maps the findings to a diagnosis and submits it.

How findings become a diagnosis (mapping `irb-310b-1`, on the harness card). K8sGPT gives
no ranking, confidence or evidence, so the adapter adds as little as it can:

- one root cause per workload: the finding's parent object (a pod's Deployment, for
  example), or the object itself. A workload named like a topology component, or
  starting with `<component>-`, maps to that component;
- causes on topology components come first, then the rest; within each group, K8sGPT's
  analyzer order, then by name;
- every cause gets the same confidence, `1 / number of causes`;
- one evidence claim per cause, the finding text, citing the `get_k8s_state` calls that
  returned the objects it names.

Run config (`examples/k8sgpt-run.yaml`):

```yaml
agent:
  k8sgpt: k8sgpt            # the executable, or its full path
  timeout_seconds: 120
```

Known limits of the replay:

- K8sGPT sees one snapshot, taken when the run starts. A fault that shows up in object
  state later in the window is not seen.
- The ITBench snapshots don't include IngressClasses, Events or Secrets (Secrets are
  dropped on import), so K8sGPT reports "ingress class nginx does not exist" for every
  ingress, and analyzers that read events or secrets see none. These are artifacts of the
  data, not cluster problems.

`tests/test_adapter_k8sgpt.py` checks the fake API with a stand-in binary; set
`IRB_K8SGPT` to a k8sgpt binary to also run the real one against it.

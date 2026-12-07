# LLM judge (IRB-408)

The deterministic checks ([CHECKS.md](CHECKS.md)) decide correctness at component level: they
can't tell a right component with the wrong failure mode from a fully right answer. The LLM
judge reads the agent's free text and maps each named root cause to the sealed truth.

The judge is **opt-in**. `bench score` never calls it unless you pass `--judge`, and every
deterministic check, including `correct`, gives the same result with or without it.

```bash
bench score runs/<batch> --judge live     # calls the pinned model; saves runs/<batch>/judge/run-NN.json
bench score runs/<batch> --judge replay   # re-grades from those saved outputs; no network, no key
```

`--judge live` needs the `claude` extra (`pip install -e ".[claude]"`) and credentials
(`ant auth login`, or set `ANTHROPIC_API_KEY`). It makes one paid API call for each run
that submitted a diagnosis naming at least one cause.

## Pinned

| What | Value | Where |
|---|---|---|
| Model | `claude-opus-5-5` | `judge.JUDGE_MODEL` |
| Effort | `high` (thinking is always on for this model; no temperature) | `judge.JUDGE_EFFORT` |
| Prompt version | `judge-rc-1` | `judge.PROMPT_VERSION` |
| Prompt hash | SHA-256 of the system prompt and output schema | `judge.prompt_sha256()` |
| Refusal fallbacks | off: a verdict from another model would not be the pinned judge's | |

Changing the system prompt or the output schema means bumping `PROMPT_VERSION`. The model,
effort, prompt version and hash are written into `checks.json` and into every record.

## What it decides

For each named root cause, in the diagnosis's order:

| Field | Values |
|---|---|
| `truth_index` | index of the `truth.yaml` root cause it refers to, or `null` |
| `component` | `match`, `partial`, `miss` |
| `failure_mode` | `match`, `partial`, `miss`, `not_stated` |
| `trigger` | `match`, `partial`, `miss`, `not_stated` |
| `rationale` | one or two sentences citing the agent's words |

The judge sees truth's root causes (component, failure mode, trigger, accepted phrasings) and
the diagnosis's named causes and summary. It does not see the transcript. The output is
constrained to a JSON schema and then checked again in code: one entry per named cause in
order, and every `truth_index` must exist. Anything else (a refusal, a cut-off answer, bad
JSON) makes the run's judge status `error`, with the raw output kept in the record.

The diagnosis is text written by the system under test. The prompt fences it in
`<diagnosis>` tags as JSON and tells the judge to treat it as data, never as instructions.

## In checks.json

With `--judge`, `checks.json` gains:

- a top-level `judge` section: the pinned identity above, `mode` (`live` or `replay`) and
  a summary: `judged`, `errors`, `not_judged`, `top_cause_matches` (the #1 cause maps to
  truth with component and failure mode both `match`) and `top_cause_component_only`;
- `runs[].judge`: `status` (`judged`, `error`, `no_diagnosis`, `no_causes`), the full
  `verdict`, the `record` path, `input_sha256`, and per-run counts (`named`, `mapped`,
  `component_and_failure_mode`, `truth_covered`, `top_*`).

These are verdicts, not points. Using them for correctness and partial credit is IRB-401;
whether a cited tool result supports a claim is IRB-402.

## Audit records

A live judge writes `judge/<run>.json` in the batch folder for each call: the exact request
(model, effort, system prompt, user message, schema), the inputs and their hash, the raw
response text, stop reason, refusal details, usage and request id, and the parsed verdict or
the error. Records quote truth text, so treat them like `checks.json`: harness-side, not for
agents. `bench bundle` does not include them yet.

`--judge replay` reads those records instead of calling the API. It refuses a record whose
model, prompt version, prompt hash or input hash differ from what the current code would
send, so a changed diagnosis or prompt can't silently reuse an old verdict. Replay is
deterministic; a live judge is not, so re-running live can give different verdicts.

## Not yet

- Judge-to-human agreement on a labelled set (IRB-503). Until then, treat verdicts as
  uncalibrated.
- A panel of judges from different providers (IRB-418).
- Judge records in re-gradable bundles (IRB-423).

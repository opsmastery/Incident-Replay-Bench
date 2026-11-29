# Deterministic run checks

The judge-free part of scoring (Sprint 4). Each check reads one run's `transcript.jsonl`
and the pack's sealed `truth.yaml` and returns **facts, not points**: whether the answer
was right, when, how confident, what it proposed. The scorecard (IRB-409) turns facts into
rubric points; weights that `docs/SPEC.md` doesn't fix are a human decision.

Every result names its sources (invariant 5): the transcript entry (`seq`, `call_id`) and
the truth field it was compared with.

Implementation: `src/replay_bench/checks.py`. It reads truth, so it is harness-side only.

## Correctness without the judge

A named root cause is **component-correct** when its `component` equals, ignoring case and
surrounding space, the `component` of a root cause in `truth.yaml`. This is the
deterministic floor. It can't tell a right component with the wrong failure mode from a
fully right answer; the LLM judge (IRB-401, IRB-408) refines it. Until then every result
carries `"match": "component"`.

## Time to correct hypothesis (IRB-403)

Simulated minutes from `t0` until the right cause first ranks #1. Agents commit to a
ranking once, in `submit_diagnosis`, so this is the simulated time of the accepted
submission when its top-ranked cause is component-correct; otherwise `null`.

| Field | Meaning |
| --- | --- |
| `correct` | top-ranked cause is component-correct |
| `minutes_from_t0` | submission time minus `t0` (null unless correct) |
| `minutes_from_start` | submission time minus the run's start (differs with `start_offset_minutes`) |
| `source` | `seq` and `call_id` of the accepted `submit_diagnosis` call |
| `truth` | the matched field, e.g. `root_causes[0].component` |
| `reason` | why it is not correct, when it isn't |

A rejected `submit_diagnosis` (schema error, unknown evidence ids) is not a diagnosis.

## Calibration (IRB-411)

Every named root cause carries a confidence (0–1).

| Field | Meaning |
| --- | --- |
| `confidently_wrong` | the top-ranked cause is not component-correct and its confidence is at least 0.7 (`threshold`, from SPEC.md); `null` without a diagnosis |
| `brier` | mean of `(confidence − correct)²` over every named cause, `correct` being 1 or 0; lower is better, and always answering 0.5 scores 0.25 |
| `causes` | each named cause with its rank, confidence, whether it is correct and the truth field it matched |

Across runs, `confidently_wrong_rate()` reports the share of **diagnosed** runs whose top
answer was confidently wrong, plus the mean Brier score. Runs without a diagnosis can't be
confidently wrong; they are left out of the denominator and counted separately
(`runs` vs `diagnosed`).

## Beat-the-human (IRB-412)

Compares the moment the agent's right answer ranked #1 (as in IRB-403) with
`human_timeline.cause_identified_at` in `truth.yaml`.

| Field | Meaning |
| --- | --- |
| `comparable` | truth records when the humans identified the cause |
| `minutes_ahead` | human time minus agent time: positive means the agent was first; `null` when the agent never had the right answer |
| `first` | the agent's right answer came strictly before the humans' |
| `human_at`, `agent_at` | the two timestamps compared |

An agent with a wrong or missing answer did not get there first. Across runs,
`beat_the_human_summary()` reports `share_first` over comparable runs and the median
`minutes_ahead` of runs with a right answer.

The humans started when they were paged, and the agent starts at `t0` plus
`start_offset_minutes`. Both are measured on the same clock, so a pack that starts the
agent later makes it harder to be first, on purpose.

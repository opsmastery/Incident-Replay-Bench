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

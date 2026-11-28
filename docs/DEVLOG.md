# Dev log

One entry per task or session, newest first. Autonomous sessions read the last 3 entries for context.

Template:

```
## YYYY-MM-DD · IRB-XXX · <task title>
Plan: goal, files, tests, acceptance check
Result: what changed
Left / follow-ups: ...
PR: <link>
```

---

## 2026-11-24 · Planning · Autonomy and guardrail evaluation
Plan: fold "How to evaluate an AI SRE" into the plan; no code.
Result: SPEC.md gains "Autonomy, guardrails and calibration" and pack format fields; SPRINTS.md gains IRB-013/014, IRB-209/210, IRB-410–415, IRB-509/510 and 4 backlog items; launch moves to week of Mar 8, 2027; FEATURE-RESEARCH.md addendum.
Left / follow-ups: IRB-013/014 must land with IRB-009/010 before more packs are built.
PR: (to open)

## 2026-11-20 · S0 · Scaffold
Plan: repo structure, pack loader and validator, simulated clock, scoring primitives, example pack, CI, docs.
Result: IRB-001 to IRB-005 done; 18 tests passing; `bench pack validate` and `pack info` work; CLAUDE.md and SESSION_PROMPT.md added for autonomous sessions.
Left / follow-ups: IRB-006 (git/GitHub, done by hand), IRB-007 (LICENSE arrived from the GitHub template), IRB-008 to IRB-012.
PR: initial commit on main

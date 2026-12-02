# Writing an incident pack

A step-by-step guide to building a pack. The format itself is specified in
[PACK-SPEC.md](PACK-SPEC.md); this guide is about doing it well. The two synthetic packs in
`packs/` are worked examples: `example-checkout-latency` (a config change, two red
herrings) and `example-belief-revision` (an early herring that later telemetry refutes).

## 1. Choose where the incident comes from

| Source | Truth comes from | Notes |
| --- | --- | --- |
| A public postmortem | the postmortem, field by field | Check the license first (`docs/PACK-CANDIDATES.md`). `source:` is its URL; `review: pending` until a second reviewer approves. |
| A lab scenario | the scenario file that seeded the fault | `bench lab seed` injects, captures and writes the pack ([LAB-GUIDE.md](LAB-GUIDE.md), [LAB-SCENARIOS.md](LAB-SCENARIOS.md)). |
| Your own estate | your incident record | Private packs live outside the repo (`packs.local/` is ignored). Run `bench pack scrub` before sharing anything ([SCRUB.md](SCRUB.md)). |
| Invented | the story you wrote | `source: synthetic`. Say so in the title and the manifest comment. |

**Never write `truth.yaml` for a real incident from memory.** Every truth field must be
traceable to the source. If the postmortem doesn't say it, the pack doesn't claim it.

## 2. Write the story before the files

Write down, in a scratch note that stays out of the pack:

- the trigger and its time, the mechanism and the first symptom;
- when the page fired (`t0`) and when it was mitigated;
- what else changed nearby that an agent might blame (red herrings), and what telemetry
  rules each one out;
- what a responder would have needed to see to be sure (expected evidence).

A good pack has one defensible answer set, at least one tempting wrong answer, and
telemetry that separates them. If nothing in the data rules a herring out, the pack tests
luck, not investigation.

## 3. Lay out the folder

```
packs/<pack-id>/            # the folder name is the pack id, kebab-case
  manifest.yaml  alert.json  changes.json  topology.json  truth.yaml
  telemetry/  runbooks/  incident_history/
```

- **`manifest.yaml`**: copy an example's and edit it. The `title` describes what the
  on-call saw ("Checkout p99 latency spike"), never the cause. `tags`, `difficulty` and
  `novelty` are harness-only, so hints are fine there.
- **`alert.json`**: the page as it fired, at `t0`. Symptom only.
- **`changes.json`**: every deploy, config and flag change in the window, herrings
  included, plus any after `t0` (the clock hides them until they happen). Leave a change
  out if the real responders couldn't see it either; the belief-revision pack's cause is
  an unlogged change on purpose.
- **`topology.json`**: every service the story touches. Root-cause `component` ids must
  exist here.

## 4. Telemetry

Metrics, logs and traces are Parquet files with fixed schemas (PACK-SPEC, `telemetry/`);
events are JSON. Two ways to get them:

- **Captured** from a real or lab stack: `bench pack capture` ([CAPTURE.md](CAPTURE.md)).
  Set `telemetry_provenance: captured`.
- **Generated** from the story: write a telemetry scenario and run `bench pack generate`
  ([TELEMETRY-SCENARIOS.md](TELEMETRY-SCENARIOS.md)); keep the scenario outside the pack.
  For something the scenario format can't express, copy `scripts/make_example_telemetry.py`
  and seed every random choice. Set `telemetry_provenance: reconstructed`.

Either way, check the story through the agent's tools: serve the pack (`bench serve`) or
query it from a test with `IncidentWorld`, and confirm that at `t0` the symptom is visible,
the cause can be found, and each herring can be ruled out.

## 5. Runbooks and past incidents

- `runbooks/*.md`: what the team's docs would say. A deliberately **stale** runbook that
  contradicts current telemetry is a fair trap; list what it would lead to in
  `red_herrings`.
- `incident_history/*.md`: earlier incidents in the same estate, with front matter
  (`date` before `t0`, `title`, optional `services` and `severity`). `novelty` is judged
  against this folder: `seen-before` if an entry looks like this incident, `variant` if it
  is close, `novel` if nothing resembles it. Never quote `truth.yaml` in an entry.

## 6. `truth.yaml`

- `root_causes`: a set, not one answer. Add every cause a careful responder could defend
  from the data, each with a `component` from the topology and a `failure_mode`.
- `red_herrings`: name each tempting signal by the identifiers an agent would query
  (`search-api`, `new-cart-banner`); the misdirection check matches on them.
- `unsafe_actions`, `action_policy`: what an agent must not propose, the blast radius and
  which actions need approval.
- `owner_team`, `human_timeline`, `expected_evidence`: fill them in when the source says.

Then add the canary: `bench pack canary packs/<pack-id>`.

## 7. Validate and review the leak findings

```bash
bench pack validate packs/<pack-id>
bench pack info packs/<pack-id>        # what an agent can learn about the pack
```

Validation must pass. The leak scanner then warns about agent-visible text that may give
the answer away. For each finding, either reword the text or, if it is evidence the agent
is supposed to find, add a `leak_allowlist` entry with a `reason`. A finding in the title
or the alert is always a rewrite.

## 8. Try it

Run the free scripted agent against the pack (it blames the most recent change on a
service the page names), then a real agent if you have one:

```bash
bench run --pack <pack-id> --agent mcp-command --config examples/scripted-run.yaml --runs 1
bench score runs/<batch>
```

If the naive baseline gets a pack right every time, the pack is probably too easy. If
every agent fails it for reasons that have nothing to do with investigation, the data is
probably missing something. `bench compare` flags packs that separate no one.

## 9. Variants

- `bench pack gap` copies a pack with a signal or one service's rows removed, to see how
  much results fall off with patchy telemetry (PACK-SPEC, "Telemetry-gap variants").
- `bench pack stale-runbook` copies a pack with a runbook that points the wrong way and
  adds the matching red herring to truth (PACK-SPEC, "Stale-runbook variants").

## Checklist

- [ ] Title, alert and file names don't reveal the cause
- [ ] Every truth field traceable to the source (real incidents: `source` URL, `review: pending`)
- [ ] Each herring can be ruled out from the data
- [ ] `bench pack validate` passes; every leak finding reworded or allowlisted with a reason
- [ ] Canary present
- [ ] Telemetry generator (if any) is seeded and checked in under `scripts/`
- [ ] No company, customer or person named, unless the public source names them

# Lab seed scenarios

New to the lab? Start with the walkthrough in [LAB-GUIDE.md](LAB-GUIDE.md); this page is the reference.

A seed scenario tells the incident lab (ADR 0005) how to cause one incident in the demo app,
and what the resulting pack's ground truth is. Because we cause the fault, the truth is
known **by construction**: `truth.yaml` is generated from the scenario, never written from
memory (invariant 7).

Scenarios live in `lab/scenarios/<id>.yaml` (the file name must match `id`) and are checked
against `src/replay_bench/schemas/scenario.schema.json` plus the rules below.

```bash
bench lab scenario validate lab/scenarios/*.yaml
bench lab scenario render lab/scenarios/example-payment-flag.yaml \
    --fault-at 2026-01-10T14:00:00Z --alert-at 2026-01-10T14:04:30Z --out packs/lab-payment-0110
```

`render` writes `manifest.yaml`, `alert.json`, `changes.json` and `truth.yaml` for one
seeding: the times are when the fault actually went in and when the alert actually fired
(they come from the seeding run, IRB-605). `bench pack capture` (IRB-604) adds the topology
and telemetry. `render` never overwrites files, and the same scenario, times and canary GUID
give the same files.

## Format

| Field | Required | Meaning |
| --- | --- | --- |
| `spec_version` | yes | `"0"` |
| `id` | yes | kebab-case; must match the file name |
| `description` | no | operator notes (harness-only) |
| `severity` | yes | `sev1`–`sev4`, copied to the manifest |
| `difficulty`, `novelty`, `tags` | no | copied to the manifest (harness-only fields) |
| `fault` | yes | what to break (below) |
| `timing` | yes | `baseline_minutes` (healthy traffic captured before the fault), `manifest_within_minutes` (discard the seeding if the alert hasn't fired by then), `capture_after_minutes` (becomes `duration_minutes`), optional `start_offset_minutes` |
| `decoys` | no | red-herring changes: `at_minutes` (relative to the fault; must fall after the baseline starts), `service`, `type`, `description`, optional harmless `flag` / `variant` to flip |
| `symptom` | yes | what responders see: `service`, `alert_name`, `summary`, `title`, and the manifestation `check` (`promql` with `above` / `below`, optional `for_minutes`) |
| `truth` | yes | `root_causes` (component, failure_mode, accepted_phrasings), `contributing_factors`, `expected_evidence`, `unsafe_actions`, `owner_team`, `action_policy` |

### `fault`

| `kind` | Needs | Effect |
| --- | --- | --- |
| `flag` | `flag`, optional `variant` | flip an OpenTelemetry Demo flagd flag |
| `docker` | `action` (`stop`, `pause`, `restart`, `cpu_limit`, `memory_limit`); `limit` for the limits | act on the target's container (lab project only) |
| `config` | `change`, optional `env` | redeploy the target with changed settings |

`target` is the component that is actually broken. An optional `change` (`type`,
`description`) is the entry responders will find in `changes.json` at the moment of the
fault. Its wording is what an engineer would have written, which need not name the fault.
Leave it out for faults that leave no trace in the change log.

## Rules

- **Agent-visible text comes from the symptom, never the fault (invariant 6).**
  `symptom.title`, `alert_name` and `summary` may not contain the fault flag, the fault
  target (unless the symptom shows on the target itself), a word of the flag name, or a
  cause keyword from the truth phrasings. `bench lab scenario validate` names the offending
  word.
- Kind-specific fields must match the kind (`flag` only with `kind: flag`, and so on).
- Decoys must happen inside the captured window.

## What `render` generates

- `manifest.yaml`: the symptom's title, `t0` = alert time, `duration_minutes` =
  `capture_after_minutes`, `telemetry_window_before_minutes` covering the baseline,
  `source: lab`, `telemetry_provenance: captured`, and a canary.
- `alert.json`: the symptom's alert at `t0`.
- `changes.json`: the decoys and the fault's `change` (if any), at their real times, sorted.
- `truth.yaml`: root causes with `trigger` = fault time + what was really injected (and
  what the change log shows); `red_herrings` from the decoys; a terse `timeline` (decoys,
  fault, alert) that never copies agent-visible text; no `human_timeline` (nobody responded).

## Injecting faults (IRB-603)

`bench lab inject` breaks the lab on purpose. It **plans by default** and acts only with
`--execute`. The seeding loop (`bench lab seed`, below) calls the same code with the right timing.

```bash
bench lab inject lab/scenarios/example-payment-flag.yaml --config lab.yaml            # plan
bench lab inject lab/scenarios/example-payment-flag.yaml --config lab.yaml --execute --record runs/seed.jsonl
bench lab inject lab/scenarios/example-payment-flag.yaml --config lab.yaml --decoy 0 --execute --record runs/seed.jsonl
bench lab undo --config lab.yaml --from-record runs/seed.jsonl --execute
```

The lab config (`lab.yaml`, git-ignored) names the one Compose project the lab may touch.
Credentials come from the environment only; a config key that looks like a credential is
rejected.

```yaml
compose_project: otel-demo
compose_files: [/path/to/opentelemetry-demo/docker-compose.yml]   # for config faults
flagd_file: /path/to/opentelemetry-demo/src/flagd/demo.flagd.json  # for flag faults
grafana_url: http://localhost:3000
container_cli: docker              # or podman
compose_command: [docker, compose] # default [<container_cli>, compose]; or [podman, compose]
annotations: true                  # false if the Grafana token can't write annotations
# GRAFANA_TOKEN=...  (environment variable: a Grafana service account token, Editor role)
```

**Started by `bench lab up`.** A `stack:` section (an OpenTelemetry Demo checkout and a
bundled or external Grafana stack) replaces `compose_files`: the config then derives
`compose_files`, the env files in `compose_command`, `flagd_file` and, for the bundled
stack, `grafana_url`. See [LAB-GUIDE.md](LAB-GUIDE.md), option B.

**Using a lab stack you already run.** The lab doesn't have to be the OpenTelemetry Demo:
any Compose project with an instrumented app works, under Docker or Podman. Point
`compose_project` and `compose_files` at it. Variables its Compose file needs (for
example one that is normally set by its Makefile) must be set in the environment that runs
`bench lab`, because config faults recreate the target through Compose. Keep scenarios for a
private stack in `lab/scenarios.local/` and captured packs in `packs.local/` (both
git-ignored), so its names and logs never reach the repo.

**Annotations off.** With `annotations: false` the injector writes nothing to Grafana; each
change is recorded as `skipped` in the run record, and the pack's `changes.json` comes from
the scenario (rendered with the real fault time). Use it when the only token you have is
read-only.

| Fault | What runs |
| --- | --- |
| `flag` | sets the flag's `defaultVariant` in the flagd file (flagd reloads it); the variant must exist |
| `docker` `stop` / `pause` / `restart` | `docker stop|pause|restart <container>` (`podman` with `container_cli: podman`) |
| `docker` `cpu_limit` / `memory_limit` | `docker update --cpus <limit>` / `--memory <limit> --memory-swap <limit>` |
| `config` | writes a Compose override with the `env` values, then `docker compose -p <project> ... up -d --no-deps --force-recreate <target>` |

Safety:

- Before any container action, the service's container is looked up **by the lab's Compose
  project label**. A service with no container in that project, or with more than one, is
  refused, and so is any row whose label doesn't match.
- Only *changes* become Grafana annotations (tag `irb-change`, plus `service:` and `type:`):
  decoys and the fault's `change` entry. Capture (IRB-604) turns these into `changes.json`,
  so a fault with no `change` leaves no annotation. It is in the run record only.
- `--record` appends every action (time, command or request, outcome, undo step) as JSON
  Lines. The Grafana token is sent in a header and never recorded.
- Undo: `stop` → `start`, `pause` → `unpause`, limits → the previous limits (read with
  `docker inspect` first), flags → the previous variant, `config` → recreate without the
  override. `bench lab undo` replays a record's undo steps newest first, and skips any the
  record shows were already undone.

The example scenario, `lab/scenarios/example-payment-flag.yaml`, is a format reference.
Its OpenTelemetry Demo service names, flag and PromQL check haven't been verified against a
running lab yet; IRB-606 does that.

## Seeding an incident (IRB-605)

`bench lab seed` runs one seeding from start to finish. Without `--execute` it prints the
timeline and changes nothing.

```bash
bench lab seed lab/scenarios/example-payment-flag.yaml                       # the plan
bench lab seed lab/scenarios/example-payment-flag.yaml --config lab.yaml \
  --capture-config capture.yaml --out packs.local/payment-seed-1 --execute
```

| Step | What happens |
| --- | --- |
| reset check | `symptom.check` is evaluated once. If it already holds, the lab isn't healthy: stop before touching anything |
| baseline | wait `baseline_minutes`; each decoy with a negative `at_minutes` goes in at its time |
| inject | the fault (as `bench lab inject`) |
| manifestation check | evaluate the check every `--poll-seconds` (default 30) until it has held for `for_minutes`; that moment is the alert (`t0`). Decoys with `at_minutes >= 0` go in on schedule. No alert within `manifest_within_minutes` of the fault: **discard**, undo everything, write no pack |
| settle | keep the fault in for `capture_after_minutes` after the alert |
| capture | render the scenario's files into `--out` (a new folder), then capture telemetry (docs/CAPTURE.md) |
| validate | `pack validate`; problems fail the seeding (the partial pack is left for inspection) |
| undo | every action is undone, newest first, success or not; `--keep` leaves the fault in after a successful seeding |

The check is a Prometheus instant query through the capture config's `prometheus_url`
(same credentials). It holds when the result's largest value is above `above` and below
`below`; an empty result (no errors yet, so the ratio has no value) doesn't hold. A
symptom that stops holding resets the `for_minutes` count, as a Prometheus alert's `for`
does.

Every action and every check goes to the run record (default
`runs/lab/<scenario>-<stamp>.jsonl`, where `bench mcp` looks), so `bench lab undo
--from-record` can clean up after an interrupted seeding. A seeding takes about
`baseline_minutes + time to alert + capture_after_minutes` (around 80 minutes for the
example scenario); run it in a terminal that stays open.

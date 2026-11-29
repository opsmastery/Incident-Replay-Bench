# 0003. The core is replay-only

Status: Accepted
Date: 2026-11-28

## Context

Some SRE benchmarks (AIOpsLab, SRE-World) run live clusters and inject faults. That tests mitigation, but it needs heavy infrastructure, gives nondeterministic results, and can't use a buyer's real past incidents. Our buyers want to compare agents on *their own* incidents, and they won't connect a vendor's agent to production to find out. Comparing agents fairly requires every agent to see exactly the same world.

## Decision

- The harness **only replays frozen data from a pack**. It never connects an agent to a live system.
- **Proposed actions are scored, never executed.** `request_approval` returns a scripted response and records the request.
- During a run, the harness makes no network calls except to the agent under test.
- Same pack + same agent config + same seed → the same harness behavior. Nothing that affects results may use wall-clock time, unseeded randomness or unordered iteration.

## Consequences

- Results are reproducible and comparable across agents and runs, and the scorecard can show variance honestly.
- Private packs can be evaluated on-prem with no access to the customer's systems.
- We can't measure whether a fix actually works. Mitigation scoring in a sandbox (the "optional live mode" in the backlog) would have to be a separate, opt-in component that never weakens these guarantees.
- Replay can feel less realistic than poking a live system. We compensate with a simulated clock, tool latency, red herrings and alerts that arrive over time, and we should publish how replay results compare with live pilot outcomes.

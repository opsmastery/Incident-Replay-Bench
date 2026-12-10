# Run transcript

Every run writes a transcript: JSON Lines, one entry per line, flushed as the run happens
so a crash keeps everything up to that point. It is what every score traces back to
(invariant 5). It is a harness artifact: never shown to the agent, and it contains no
truth. Implementation: `src/replay_bench/transcript.py` (`TranscriptRecorder`).

Every entry has `seq` (1, 2, ...) and `type`:

| `type` | Fields |
| --- | --- |
| `run_start` | `transcript_version`, `harness_version`, `pack_id`, `t0`, `start` (simulated), full `latency` config, `approvals` script, `wall_time` |
| `tool_call` | `call_id`, `tool`, `arguments`, `asked_at` (simulated time the call ran), `latency_seconds`, `clock_after`, `result_rows`, `result_bytes`, `error` (null on success; `internal error in <tool> (<ExceptionType>); this is a harness bug` when the harness itself fails, which is recorded like any other call), `result` (exactly the JSON the agent received; null on error), `wall_ms` |
| `usage` | `model`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `cost_usd`, `turn`, `clock`: reported by the agent adapter, since the server never sees tokens |
| `note` | `text`, `clock` |
| `run_end` | `reason` (`diagnosis_submitted`, `timeout`, `budget_exhausted`, `agent_error`, `harness_error`, `stopped`), `detail`, `clock`, `tool_calls`, `diagnosis_submitted`, `wall_time` |

Rules:

- Simulated time is continuous: each call's `asked_at` equals the previous call's
  `clock_after`.
- `wall_ms` and `wall_time` are informational and the only fields allowed to differ
  between identical runs. `deterministic_view()` drops them; two runs with the same pack,
  agent behaviour, run config and seed must give equal views (invariant 4).
- Evidence in a diagnosis cites `call_id`s; `tool_calls(entries)` resolves them to the
  recorded results for scoring.
- A transcript file is never overwritten.

Where transcripts live (`runs/<run-id>/transcript.jsonl`) is IRB-307.

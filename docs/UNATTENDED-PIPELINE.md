# Unattended orchestrator-to-worker pipeline

Owner piece: `o-bee023dba43c-p1s2` (W-20261227-121237-c5fdcc). Code areas: `device-router/dispatcher.py`,
`orchestrator/reviewers.py`, `orchestrator/unattended_pipeline.py`.

## Queue drain (dispatcher)

- Default dispatch is one piece at a time (`batch_launch` false or absent): launch one piece, re-read
  that worker's live RAM, then decide the next launch.
- A worker is eligible only on its real live reading: RAM under the 92% gate (`RAM_GATE_MAX`) and
  free RAM at or above the 1.2 GB reserve (`RAM_RESERVE_GB`). Free RAM comes from `mem_free_gb` in
  the worker report, or is derived from `ram_total_gb * (100 - ram) / 100` when only total RAM is
  reported. No projection, no pending estimate, no avoid lock.
- When no worker has room the piece stays queued; the short bounded wait loop / next tick re-reads
  memory and launches the next piece the moment room opens.

## Review and merge gate (`orchestrator/unattended_pipeline.py`)

Order is fixed and same-SHA:

1. DeepSeek 1214 (`deepseek-v4.1-flash-1214`) reviews the exact head SHA (`reviewers.run_deepseek_review`).
2. Only a DeepSeek PASS lets Sonnet 5.6 (`claude-sonnet-5-6`) review the same head SHA
   (`reviewers.run_sonnet_review`).
3. Both review results must carry a complete signature: `Reviewer`, `Model`, `Time PT`, `SHA`,
   `Verdict`. `verify_signatures` requires exactly two signatures in the order DeepSeek 1214 then
   Sonnet 5.6, both PASS, both with the exact head SHA, the right model for the reviewer, and a PT
   timestamp.
4. `conflict_reason` refuses any PR that is conflicting (`mergeable` false/CONFLICTING, `mergeable_state`
   dirty, `merge_conflict`/`has_conflicts` true) or whose mergeable state is unknown.
5. With both signed PASS reviews, green checks, clean mergeable state and the current head SHA, the
   gate merges with zero human input (no Boss approval field) and reads the PR back to confirm MERGED.
   Any failed gate blocks with a reason and never calls merge.

## Dry run

```
python orchestrator/unattended_pipeline.py --dry-run --out transcript.json
```

The dry run loads the real `device-router/dispatcher.py`, patches only the worker report and brief
push with a scripted memory model (nuc2 12 GB, nuc3 16 GB), drains a 9-piece queue one at a time,
keeps pieces queued while both workers are blocked (reserve or 92% gate) and launches them when room
opens, then runs the PR gate with fake reviewers and merge (clean auto-merge, conflict refusal,
DeepSeek FAIL stop, wrong-SHA signature refusal and signature parser refusals). It never touches
live workers or GitHub.

# OMH 7.0.0 big steals design (staged)

Status: staged design for review. Not live. Nothing in this branch changes a running machine.
Owner piece: PR #3 of 7 (repo SkyLanter/Hermes, branch todo/omh-big-steals).
Source work: finished job `20261225-172650-omh7steals-r4__a1` (round 4 after the third Opus review), run on NUC3.

## What OMH 7.0.0 steals

Four behaviors from the OpenHands/OMH 7.0.0 orchestrator are adopted in the Hermes handoff/orchestrator
and in the code-review-loop skill:

1. Idempotent handoff by stable key. `handoff.py` accepts `--idem-key`. A repeated handoff with the same
   key and the same goal/parts is reported as a duplicate instead of queueing new work, and the reply says
   whether the work is queued, running, done or on file. Reusing a key for a different goal or parts is a
   hard conflict (exit 2) that names the existing work id.
2. One ledger view of work state. `_rows(od)` builds one view across `inbox/`, `processed/` and `plans/`
   files plus a handoff-only `aliases.json`. `find_match(od, fp, key)` decides duplicate vs conflict vs new:
   - key hit with a different fingerprint -> conflict;
   - key hit in a retryable state -> allowed to retry;
   - same fingerprint on a queued or running item -> duplicate;
   - planless processed item (`unknown`) inside the 900 second grace -> duplicate (blocks double queueing);
   - planless processed item past grace -> retryable.
   Retryable states: failed, cancelled, dropped, parked, review-failed, needs-retard, superseded, blocked,
   rejected. Terminal done states block repeats and say "That is already done."
3. No in-place rewriting of work files. Repeats never rewrite an inbox, plan or processed file. A new key
   seen for an existing item is stored only in `aliases.json`. Concurrent handoffs serialize on
   `handoff.lock` (msvcrt lock); a busy lock returns a clean "handoff is busy" error (exit 1). New work ids
   collide-check all three folders, so a retry inside the same second gets `-2`, `-3` suffixes.
4. Real processed time and carried action keys. `orchestrator.py` stamps the processed file time right
   after the move (`os.utime(processed)`) so the 900 second grace is timed from the actual move, not from
   the inbox file mtime that the rename carries over. Both plan paths keep `idem_key` so retries and audit
   can match plan to instruction.

Plus one reviewer rule update in `skills/code-review-loop/SKILL.md` (the third file of the staged diff):
- both reviewers get the same packet for the same full-SHA tip, each in its own fresh context;
- verdict must carry the full 40-char SHA; `not_observed` (empty, unparseable, short or wrong SHA) is
  re-run once on the same tip, then reported to Boss as not reviewed;
- one severity vocabulary P0 to P3 with only P0/P1 blocking; only confirmed P0/P1 items go back to the
  writer; P2/P3 nits are reported and never block;
- re-review ratchet from round 2 (scope to what changed since the last reviewed SHA), loop bound of two
  fix-and-re-run rounds per finding, and a re-read of the tip SHA before checks.

## Files in this branch

- `design/omh7-steals-r4.diff`: the reviewed staged diff (original artifact 11984 bytes with CRLF, 3 files,
  sha256 `fccf3010a3b3aca4696ad56919f8b036101940381f31a1367f70dcc2fdd44367`; committed here LF-normalized
  to 11819 bytes per `.gitattributes`, same patch content), kept with its original live-machine paths
  (`AI/orchestrator/handoff.py`, `AI/orchestrator/orchestrator.py`,
  `hermes/home/skills/code-review-loop/SKILL.md`). This is the patch to apply on the live machines when
  Boss allows it.
- `skills/code-review-loop/SKILL.md`: the updated reviewer skill from that diff, placed here because the
  repo did not carry skills yet.
- `tests/test_omh7_steals.py`: repo-side tests for the handoff behavior and the skill rules. They run
  against the files in this repo and need no live machine.

## The .todo placeholder

The placeholder `.todo/omh-big-steals.md` existed only on the first PR #3 branch head (3c10874), which was
built on the older main 6901323. Current `main` (4b86d5c, clean import) never had a `.todo` path, so this
branch is rebuilt on current main and its tree contains no `.todo` file at all. The diff against `main`
therefore shows no deletion: there is nothing to delete on main. `tests/test_omh7_steals.py` T0b reads the
git index (`git ls-files`) of the branch tree and fails if any tracked path contains `.todo`.

## Already in main

`orchestrator/handoff.py` on `main` is byte-identical (line endings normalized) to the r4-patched snapshot
base, and `orchestrator/orchestrator.py` on `main` contains the r4 hunks (`idem_key` in both plan paths,
`os.utime(processed)` after the move) plus later unrelated changes (reviewer slot import, worker regex,
SOUL guard). So the code half of the steals is already on `main`; what this branch carries is the design
record, the staged patch artifact, the reviewer skill file, and the tests. `skills/code-review-loop/SKILL.md`
is not on `main` yet.

## Review history of the staged diff

- Round 1 and round 2 Opus reviews: alias file race, inbox rewrite, unknown state retry, not_observed next
  step, severity vocabulary. All fixed by round 3/4.
- Round 3 Opus review (`opus-omh-review3.txt`, Dec 25): FAIL with 2 points.
  1. Grace timed from the processed file `st_mtime`, which a rename keeps from the inbox file, so an item
     that waited over 15 minutes looked expired at once. Fixed in r4 with `os.utime` after the move.
  2. Fingerprint fallback matched only queued and running, missing a planless processed item inside grace.
     Fixed in r4: fallback also matches `unknown` inside `PLAN_GRACE_S`.
- Round 4 staged diff fixed both points and ran 29 of 29 checks (job r4, 17:44 PT Dec 25).

## Open notes

- `RETRY_STATES` was not re-audited against every state string the live orchestrator writes (noted by
  Opus and by round 4). It is unchanged since round 3.
- This item stays staged. PR #3 stays open as a draft until Boss decides. Do not merge or put live without
  Boss's OK.
- Never touch `SOUL.md`; the locked head rules file is out of scope for this design.

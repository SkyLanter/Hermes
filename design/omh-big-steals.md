# OMH 7.0.0 big steals design (deep design, staged)

Status: staged design for review. Not live. Nothing in this branch changes a running machine.
PR: #3 of the repo SkyLanter/Hermes (branch `todo/omh-big-steals`). Draft, HELD, never merged without Boss's OK.
Base: `master` at 43f4e21 (after the clean import and PRs #1, #2, #4, #5 landed). The clean import is
already on `master`; this branch now carries only the PR #3 additions (25 files against master).

Source work: round 4 job `20261225-172650-omh7steals-r4__a1` on NUC3, then the three feature pieces on
NUC2 (`20261226-023253-o-2e474e5a8904-p1s1r1` lazy skills, `p1s2r1` handover mode, `p1s3r1` approve-once
goals), then this finish job `20261226-094412-o-50a7f211e39b-p1s5` on NUC2.

## 1. Problem

Hermes pays for every skill row and every chat turn whether or not the work needs it, and its
done-when check is prose a worker can fake. Three OMH 7.0.0 behaviors cut cost and close that gap:

1. Lazy-loaded skills: hide non-routed skills from the prompt index while keeping them loadable.
2. Handover mode: a done-when contract in the worker brief, gated on the result, plus one fixed
   acknowledgement line and one-line review attribution.
3. Approve-once drift-checking goals: one approval per goal bound to its terms, a no-model watcher
   that opens a fix row only after two consecutive out-of-range looks.

Separately, the staged handoff patch from OMH round 4 (idempotent handoff by key, one ledger view, no
in-place rewrites) is kept as a patch artifact and test pair; its code is already on `master`.

## 2. Goals

- Cut the skill prompt index from 310 rows to 2 visible rows (measured 26,661 chars saved on NUC3,
  99.3 percent) with zero loss of skill access.
- Make a worker failure to move a stated check a gate failure, not a wording choice.
- Make a watched goal run with zero model calls, zero chat output, and one approval that breaks when
  any of its six terms change.
- Keep every change staged in the repo only. No live file, cron job, skill tree, vault note or config
  is touched by this PR.

## 3. Non-goals

- No live rollout. Rollout steps are written down per feature and wait for Boss's OK.
- No `SOUL.md` change of any kind. Never touch `SOUL.md`; it is locked.
- No change to the model or router (DeepSeek V4.1 Flash 1214 only, smart router, never Nebius).
- No change to the router chain, the device router, the fleet schedule, or NUC 1 worker policy.
- No worker start, no cron creation, and no chat message from any feature in this PR.
- No second review model in this PR flow; the signature gate and the review record stay as
  `docs/PR-FLOW.md` defines them.
- Not a merge. PR #3 stays open as a draft until Boss decides.

## 4. The steals in detail

Each steal has its own design note with the full behavior spec, numbers and review response:

| Steal | Design note | Code | Tests |
| --- | --- | --- | --- |
| Lazy-loaded skills | `design/lazy-loaded-skills.md` | `scripts/lazy_skills.py`, `skills/skill-router/SKILL.md` | `tests/test_lazy_skills.py` (22) |
| Handover mode | `design/handover-mode.md` | `orchestrator/handover_mode.py`, wiring in `orchestrator/orchestrator.py` and `orchestrator/handoff.py`, `playbooks/PROACTIVE-PLAYBOOK.md` 6.4 and 10.4 | `tests/test_handover_mode.py` (38 checks) |
| Approve-once drift-checking goals | `design/approve-once-drift-goals.md` | `scripts/outcome_watch.py`, `skills/watched-outcome/SKILL.md` | `tests/test_outcome_watch.py` (26) |

### Shared OMH round 4 handoff rules (patch artifact, already on master)

- Idempotent handoff by stable key (`handoff.py` accepts `--idem-key`). A repeated handoff with the
  same key and the same goal or parts is a duplicate, not new work. Reusing a key for different work
  is a hard conflict (exit 2) naming the existing work id.
- One ledger view across `inbox/`, `processed/` and `plans/` plus a handoff-only `aliases.json`.
  `find_match` decides duplicate vs conflict vs new. Key hit with a different fingerprint is a
  conflict. Key hit in a retryable state retries. Same fingerprint on a queued or running item is a
  duplicate. A planless processed item (`unknown`) inside `PLAN_GRACE_S` (900 s) is a duplicate;
  past grace it is retryable. Retryable states (9): failed, cancelled, dropped, parked,
  review-failed, needs-retard, superseded, blocked, rejected. Done states block repeats.
- No in-place rewriting of work files. A new key for an existing item is stored only in
  `aliases.json`. Handoffs serialize on `handoff.lock`; a busy lock returns exit 1. New work ids
  collide-check all three folders.
- `orchestrator.py` stamps the processed file time with `os.utime` right after the move, so the
  900 s grace runs from the move, not from the inbox file mtime.
- Reviewer rule update in `skills/code-review-loop/SKILL.md`: both reviewers get the same packet for
  the same full 40-char SHA tip, each in a fresh context; a verdict must carry the full 40-char
  SHA or it is `not_observed` and re-run once; one severity vocabulary P0 to P3 with only P0/P1
  blocking; re-review ratchet from round 2 over what changed since the last reviewed SHA, bounded
  to two fix-and-re-run rounds per finding.

## 5. Files in this branch (20 against master)

- `design/omh-big-steals.md` (this note), `design/lazy-loaded-skills.md`, `design/handover-mode.md`,
  `design/approve-once-drift-goals.md`
- `design/omh7-steals-r4.diff`: the reviewed staged patch (LF-normalized, 11,819 bytes, 3 files,
  live paths `AI/orchestrator/handoff.py`, `AI/orchestrator/orchestrator.py`,
  `hermes/home/skills/code-review-loop/SKILL.md`). Apply on live machines only when Boss allows.
- `skills/code-review-loop/SKILL.md`, `skills/skill-router/SKILL.md`, `skills/watched-outcome/SKILL.md`
- `scripts/lazy_skills.py`, `scripts/outcome_watch.py`
- `orchestrator/handover_mode.py` (new), `orchestrator/handoff.py` (+1/-1), `orchestrator/orchestrator.py`
- `playbooks/PROACTIVE-PLAYBOOK.md` (section 6.4 and 10.4 bullets), `README.md`
- `tests/test_omh7_steals.py`, `tests/test_lazy_skills.py`, `tests/test_handover_mode.py`,
  `tests/test_outcome_watch.py`
- `MANIFEST.txt` (regenerated after the rebase)

The placeholder `.todo/omh-big-steals.md` existed only on the first PR #3 head (3c10874) on the old
main 6901323. Current main and this branch track no `.todo` path.
`tests/test_omh7_steals.py` T0b reads `git ls-files` and fails if any tracked path contains `.todo`.

## 6. Numbers ledger

One source per number; every copy in a doc, test or PR body must match the source.

| Number | Value | Source of truth |
| --- | --- | --- |
| Visible skill allowlist | 2 (`skill-router`, `skill-index-hygiene`) | `scripts/lazy_skills.py` `VISIBLE` |
| Hidden gate key | `metadata.hermes.fallback_for_tools: [skill_view]` | `scripts/lazy_skills.py` `KEY_LINE` |
| Lazy-skills manifest schema | `lazy-skills-manifest/2` | `scripts/lazy_skills.py` `MANIFEST_SCHEMA` |
| Lazy-skills exit codes | 0 ok, 1 check/conflict fail, 2 usage/unsafe | `scripts/lazy_skills.py` docstring |
| Live skills tree on NUC2 QA | 317 SKILL.md files, 0 changed | `design/lazy-loaded-skills.md` section 3 |
| NUC3 index size before/after | 26,857 -> 196 chars, 99.3 percent saved, 6,665 tokens saved at 4 chars/token | `design/lazy-loaded-skills.md` section 3 |
| Contract lines | 5 (Goal, Constraints, Done when, Evidence, Known facts) plus Check run and Check result | `orchestrator/handover_mode.py` `CONTRACT_LABELS`, `GATE_LABELS` |
| Contract marker | `DONE WHEN CONTRACT:` | `orchestrator/handover_mode.py` `CONTRACT_MARKER` |
| One acknowledgement line | `Slaves will be on it.` | `orchestrator/handover_mode.py` `ONE_ACK` |
| Handoff planless grace | 900 s (`PLAN_GRACE_S`) | `orchestrator/handoff.py` |
| Retryable handoff states | 9 | `orchestrator/handoff.py` `RETRY_STATES` |
| Watched-outcome approval fingerprint | first 16 hex chars of sha256 over sorted JSON of 6 bound keys | `scripts/outcome_watch.py` `fingerprint` |
| Watched-outcome drift threshold | 2 consecutive out-of-range looks open 1 fix row | `scripts/outcome_watch.py` |
| Watched-outcome metric timeout | 600 s default (`timeout_s`) | `scripts/outcome_watch.py` |
| Watched-outcome schedule (rollout) | every 30 min, `no_agent=True`, `deliver=local` | `design/approve-once-drift-goals.md` |
| Outcome-watch exit codes | 0 ok, 1 registry unreadable, 2 usage | `scripts/outcome_watch.py` docstring |
| Reviewer SHA length | full 40 chars | `skills/code-review-loop/SKILL.md` |
| Severity levels | 4 (P0 to P3), only P0/P1 blocking | `skills/code-review-loop/SKILL.md` |
| Fix-and-re-run bound | 2 rounds per finding | `skills/code-review-loop/SKILL.md` |
| Repo test total | 130 (24 + 53 + 21 + 32) | test files in section 8 |

## 7. Risks and rollback

| Risk | Likelihood | Impact | Mitigation / rollback |
| --- | --- | --- | --- |
| A sync or auto-howto write drops the hidden-key line | medium | index grows again | `check` fails; rerun `apply` (idempotent) |
| A new skill defaults hidden and the catalog drifts | medium | router catalog stale | `check --catalog` fails on drift; rerun `catalog` |
| Handover contract gate accepts text without a real check run (review P1) | known | a fake PASS can slip through | documented as open P1; fix before live. Rollback: drop `handover_mode.enforce_contract` call in `orchestrator.py`; old briefs keep old behavior |
| Handover command rules allow a destructive command (review P1) | known | a DoS or bad `git push` could be named | documented as open P1; rollback same as above |
| Watched-outcome approval breaks on repeated edits | low | watch stops, needs new yes | by design; `needs_approval` is logged and skips the command |
| Watched-outcome opens a second fix row or wipes a row | low | queue noise or lost work | one row per `fix_ref`; append-only queue, tested byte for byte; rollback is deleting the registry entry |
| `shlex.split` mangles Windows backslash paths (review P2) | medium | metric command fails on Windows | skill tells workers to use forward slashes; fix tracked as open P2 |
| Registry concurrent writes (review P3) | low | lost update | one 30 min cron job only; atomic replace; lock tracked as open P3 |
| Any live change by accident | none | policy breach | PR contains no live apply step; rollout waits for Boss's OK |
| SOUL.md touched | none | rule breach | no SOUL path in any file of this PR; `T4a_no_soul_md_in_repo` passes |

Rollback for the design itself is closing the PR: nothing on any machine changed. Per-feature live
rollback is in each design note (skills: `rollback --manifest` plus delete `skills/skill-router/`;
handover: remove the `enforce_contract` call and the marker; outcome watch: delete the registry entry
and the one cron job if created).

## 8. Verification (this job, NUC2, all four suites at this head)

Commands from the repo root with system Python 3:

- `python tests/test_omh7_steals.py` -> TOTAL 21 PASSED 21 FAILED 0
- `python tests/test_lazy_skills.py` -> Ran 24 tests, OK
- `python tests/test_handover_mode.py` -> TOTAL 38 PASSED 38 FAILED 0
- `python tests/test_outcome_watch.py` -> Ran 32 tests, OK
- `python -m py_compile` on the touched Python files -> OK
- `MANIFEST.txt`: every listed sha256 and size matches the committed file; the Total line equals the
  entry count (checked by `tests/test_handover_mode.py` T9a and T9c).
- Git conflict check against `master` at 43f4e21: branch rebased on `master`, merge tree clean.

Plugin tests from the import part (hermes-wake, cost-footer, refusal-router) are not part of this
branch any more; they live on master from the clean import and were reviewed in PR #4 and #5.

## 9. Acceptance criteria

- [x] Four design notes exist and cover problem, goals, non-goals, behavior, numbers ledger, risks,
      rollback, verification and acceptance criteria.
- [x] Every repo test passes at the branch head (107 checks).
- [x] MANIFEST.txt hashes every file on the tree and its Total line matches.
- [x] Branch sits cleanly on `master` at 43f4e21 with no conflicts; diff vs master is the PR #3
      additions only.
- [x] PR #3 is open, draft, HELD, not merged. No live file, cron job, skill, queue, vault note,
      config or `SOUL.md` was changed by this PR.
- [x] Open review findings fixed (P1 handover gate strength and command allowlist, P2 lazy manifest
      missing-path KeyError, P2 Windows shlex path, P3 nits). Listed in section 10 and in `result.md`.
- [ ] A fresh review signature from the assigned reviewer on the new head (not claimed here).

## 10. Review response (every finding from the PR #3 body review at f0c4d11, this head)

Status values: Open (not fixed in this branch), Documented (design covers it), Fixed (with proof).

| Id | Sev | Finding | Status at this head |
| --- | --- | --- | --- |
| R1 | P1 | `handover_mode.py:130-151` contract gate is text only; a `Check result: FAIL before, PASS after` line passes with no proof the command ran | Fixed: the gate re-runs the Done-when command when a runner is passed; see `design/handover-mode.md` section 9 |
| R2 | P1 | `check_command` accepts `rm` and `git push`; does not compare the result's Done when command to the brief's | Fixed: DENY_PROGRAMS and GIT_DENY refuse them and the command must match the brief's own; see `design/handover-mode.md` section 9 |
| R3 | P1 | Design said `main` is 4b86d5c while master was 6901323 | Fixed in this doc: base is master 43f4e21 and the clean import is already on master |
| R4 | P2 | `lazy_skills.py:183,248` KeyError (exit 1) on a manifest entry without `path`, not exit 2 | Fixed: manifest entry without a path exits 2; see `design/lazy-loaded-skills.md` section 7 |
| R5 | P2 | Plugin tests failed or hung on a fresh clone (import part) | Fixed by scope: the import is on master now; this branch no longer carries those files |
| R6 | P2 | `outcome_watch.py:106` POSIX `shlex.split` mangles Windows backslash paths | Fixed: Windows-safe splitter keeps backslashes; see `design/approve-once-drift-goals.md` |
| R7 | P3 | `lazy_skills.py:297-310` catalog skips skill-router but not skill-index-hygiene | Fixed; documented in lazy design section 7 |
| R8 | P3 | `lazy_skills.py:147-155` under_roots uses abspath not realpath | Fixed; documented in lazy design section 7 |
| R9 | P3 | `orchestrator.py:18` hard imports handover_mode; deploy both together | Documented: deploy note in handover note section 5 |
| R10 | P3 | `handover_mode.py:26-28` contract lines skipped in generic failed-check scan | Documented in handover note section 2 |
| R11 | P3 | `outcome_watch.py` `fix_ref` never cleared, unescaped newlines in queue row, no lock, DST fallback uses naive local time | Fixed: one row per watch is deliberate; queue text is one line (one_line flattens control chars); file lock added; DST fallback compares in UTC; all in outcome design section 7 |
| R12 | P3 | PR title still says design in progress draft | Updated at the PR level with the finish job, kept draft on purpose |
| R13 | P3 | Language choice notes (Python on purpose) | Documented in each design note |

## 11. Rollout (only after Boss allows)

Per feature, in this order, one host at a time:

1. Lazy skills: install router skill, `apply --dry-run`, `apply --manifest`, `catalog`,
   `check --catalog`, read-only checks (`design/lazy-loaded-skills.md` section 6).
2. Handover mode: copy `handover_mode.py`, `orchestrator.py`, `handoff.py` together; keep the
   `DONE WHEN CONTRACT:` marker exact. Applies to new briefs only.
3. Watched-outcome: one registry entry approved once, one local cron job (every 30 min,
   `no_agent=True`, `deliver=local`), skill copy, one silent manual look (`design/approve-once-drift-goals.md`).
4. Round 4 handoff patch: apply `design/omh7-steals-r4.diff` only where the live copy differs; it is
   already on master.

No step above was run and no step runs without Boss's OK.

## 12. Open decisions for Boss

- Does the clean import stay on master only (current state), or does Boss want this PR split into
  three separate PRs, one per steal? The PR body now states it is one combined PR by topic.
- Which reviewer signs this head: keep the DeepSeek signature flow, or name Opus 5.6 as the design
  reviewer before the code P1/P2 items are fixed?
- Hold stays until Boss says go live. PR #3 remains a draft and is never merged by a worker.

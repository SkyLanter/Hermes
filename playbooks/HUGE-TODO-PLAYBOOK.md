---
note: IMPORTANT. Running any huge multi-item to-do list to verified completion
updated: 2026-12-25
owner: hermes
priority: 1
tags: [rules, important, todo, board, continuation, routines, orchestrator, checkpoint, boss-queue]
---
# IMPORTANT: HUGE-TODO-PLAYBOOK (finish any big list without a nudge)

Boss, Dec 25, 2026, about 12:30 AM PT: "How can Hermes handle huge todo tasks... teach hermes to do it" and "Im asking in general".

**SOUL.md wins** over anything here. SOUL.md is locked and never edited. [[01-RULES/PROACTIVE-PLAYBOOK|PROACTIVE-PLAYBOOK]] still applies in full. The big picture is [[01-RULES/WORKFLOW-MAP|WORKFLOW-MAP]].

Use this for any list that can't finish in one handoff: coding backlog, research board, multi-file audit or migration, business launch, tuning queue, cleanup. A list of 1 to 3 items that fits one handoff needs no board.

1. Capture the request in the Boss Queue.
2. Put the whole list on a board.
3. Arm the silent continuation routine, reply in one short line and stop. No handoff in that turn.
4. One minute later the first silent tick hands off wave 1. A tick then runs every 15 minutes.
5. Checkpoint after every item or wave, with proof.
6. Stop and clean up when nothing is runnable, running or waiting on a reset time.

## 1. Three files, three jobs

| File | Role | One row per |
|---|---|---|
| [[Hermes/BOSS-QUEUE\|Hermes/BOSS-QUEUE]] (IMPORTANT) | Capture log: what Boss asked, the moment it arrived | A Boss job or request |
| [[Hermes/JOBS\|Hermes/JOBS]] | The orchestrator job board SOUL requires: owner, status, proof | A handoff |
| `02-PROJECTS/boards/<board-name>.md` | Execution checklist for one big list | A to-do item |

- There is one job board, JOBS.md. The other two never replace it or skip its HARD GATE.
- Job state (running, PASS, failed, proof): JOBS.md and the finished result are the truth. List progress: the board is the truth. If they disagree, fix the board from the proof.
- One handoff is one JOBS.md row, even when it carries several board items.

## 2. Board

Path: `C:\Users\skyla\Documents\HermesVault\02-PROJECTS\boards\<board-name>.md`, one per list, hyphens in the name. The vault's project truth lives in `02-PROJECTS`, which already uses subfolders. When you create a board, add its line to `02-PROJECTS/_INDEX.md`. Never put secrets or Boss's private life on a board.

```markdown
---
type: huge-todo-board
board: <board-name>
created: 2026-12-25 00:30 PT
updated: 2026-12-25 00:30 PT
status: active            # active | waiting-on-boss | ended-with-blockers | paused | cancelled | complete
continuation-job: none    # job ID of todo-cont-<board-name> (every 15m)
first-tick-job: none      # job ID of todo-first-<board-name> (one-shot, in 1 minute)
resume-jobs: none         # job IDs of any todo-resume one-shots (5.5)
cleanup: none             # none | pending | done (section 8)
last-tick: none           # advance | reconcile | recover
end-date: 2027-01-24      # hard stop, 30 days unless Boss gave one
---
# <Board name>
Goal (Boss's words): "<quote>"
Done means: <what verified completion looks like: tested, PRs opened or prepared, approved changes live and synced>
Out of scope: <never do, e.g. merge, spend, publish>

## Items
| ID | Prio | Item | Status | Depends on | Owner / lock | Retries | Releases | Needs Boss | Job row | Ref | Next concrete step | Proof | Checkpoint PT |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | P0 | <item> | queued | - | none | 0 | 0 | no | - | - | <exact next action> | - | 12-25 00:30 |

## To tell Boss (not sent yet)
- none

## Waves and notes (newest first)
- 12-25 00:30 PT: <what happened, one line>
```

Field rules:
- **ID**: never renumbered. **Prio**: Boss's order first (P0). No order given: blockers of other items first.
- **Status**: `queued`, `in-progress`, `blocked`, `done`. A blocked row gives the exact reason: `error after 2 retries: <error line>`, `needs Boss ok (approvals row N)` or `needs Boss decision: <question>`.
- **Owner / lock**: `<claim token> <YYYY-MM-DD HH:MM PT>`, or `none`. Token: `tick-<YYYYMMDD-HHMMSS>-<4 random characters>` (or `chat-...`). Always the full date.
- **Next concrete step**: one sentence a fresh session can carry out. An item waiting for a Claude reset is `queued` and this starts `not before <YYYY-MM-DD HH:MM PT>;` (5.5).
- **Retries**: failed attempts so far. The item goes out again at 1 or 2 (max 2 retries). The third failure blocks it.
- **Releases**: times a claim was released without anything running (section 7). Only ever goes up. The third blocks the item.
- **Job row / Ref**: the JOBS.md row and the Ref of the latest wave that carried the item.
- **Proof**: evidence, never "should work". `PR #41, checks green`, a commit hash, `sha256sum` of an artifact, `19 passed 0 failed`, a page read-back, or a source URL with the date read.

## 3. Checkpoints

After every item or wave, in the same turn that learned the outcome (unless that turn has already handed off):
1. Update the rows, `updated:` and the checkpoint time (PT).
2. Add one line under Waves. Add one to today's daily note only if the wave mattered.
3. Verify sync: read the board back on another device, or see the vault reported up to date. If you can't, write `saved here, sync not verified` and never claim all devices. The Scar receives syncs like every device. It never runs jobs.

A handoff turn does steps 1 and 2 in the claim write (section 4), before `handoff.py`.

After context compression, or at the start of any later turn on this work: reread the board, then its JOBS.md rows, then `Hermes\Memory\lessons.md`. Never work from chat memory.

## 4. Handing off a wave

A wave is every ready, independent item that won't touch the same files, up to about 8, sent in **one** handoff. SOUL allows no tool call after a successful handoff, so a turn can hand off only once, and **everything you need to record is written before `handoff.py`**.

1. Read the board and JOBS.md. Skip an item only if it has an open handoff that is **still running for this item** (it shows `in-progress`). An open JOBS.md row alone doesn't block a failed or released item: a retry reuses that row and gets a new wave Ref.
2. Claim on the board: status `in-progress`, your claim token and time in the lock, the JOBS.md row ID you're about to use (the item's old row on a retry), and a new Ref `HT-<board-name>-W<n>` (n is never reused). Set `last-tick: advance` and `updated:`, add the Waves line. Read the board back. If any claimed item doesn't show **your** token, drop that item from the wave. This is the last board write of the turn.
3. Run the HARD GATE exactly as SOUL says, with only the JOBS.md tools and `handoff.py`: add the row (on a retry, reuse the item's row), write in it every Ref it covers and your claim token, reread all of JOBS.md, then `handoff.py`. In that reread, your row must still show your token, and no row above it may carry the same items or queue Ref under another live claim. Otherwise **don't run `handoff.py`**: mark your own row `duplicate, not handed off` and stop (a tick replies `[SILENT]`; a chat turn says in one line that another run has it).
4. `--goal` starts with `Ref HT-<board-name>-W<n>.`, then `Ref <queue ID>.` for **every** Boss Queue row the wave covers, one each. Then the items, each labeled `Item <ID>:` with a request that every piece name the item IDs it covers, one open-job warning per other open row of the same project, the word swarm, and split into non-overlapping pieces with an independent check, and ask the checker to give one PASS or FAIL line per item ID. `--done-means`: finish every part, verify end to end, retry or route around failures, no partial results.
5. ok true: reply exactly `Slaves will be on it.` and stop. No board write, no check, no line about anything else.
6. Not ok true: release the claim, add 1 to retries (the third failure blocks the item), record the exact error, stop.

The claim is a plain note in a file, not a true lock. The token and the two read-backs catch overlapping runs, but a very small window remains.

The Ref is how a later turn proves a handoff happened. Search for it, with its closing period, in `C:\AI\orchestrator-home\orchestrator\` (`inbox`, `processed`, `plans`), read only, before any HARD GATE starts and never after it begins or in a what-finished turn. Found in `plans`: record the work ID (the file name, `W-...`). Step B in 5.3 says what each place means.

## 5. The continuation job

The orchestrator doesn't message or wake Hermes yet. Without this routine, the list stops until Boss writes or a finished report arrives.

**It is** a silent internal routine that moves a whole list forward. **It is not** a watcher started to wait for one job, a chat poster, or an answer to "what finished".

### 5.1 The board-setup turn (Retard's decision, Dec 25, 2026)

When Boss gives a huge multi-item list, the setup turn does this and **does not call `handoff.py`**:

1. Save the Boss Queue row.
2. Write the board file and its index line.
3. Create the two jobs in 5.2 (the recurring one first, the one-shot last) and check them.
4. Write both job IDs into the board header by editing only those lines, and set the queue row's next step to `board: <board-name>` so the board owns the rest.
5. Reply in **one** short plain line (for example `Got the whole list, starting it in about a minute.`) and stop.

The first tick fires one minute later and hands off wave 1. This keeps SOUL's handoff-turn rule intact: the setup turn hands nothing off, and the turn that hands off creates nothing.

If the same message also asks for a separate single job, put it on the board as a P0 item so wave 1 carries it.

If neither job passes its check: remove what was created by ID, leave the queue row `not yet` without `board:`, and say in that one line that the list is saved but won't continue by itself. The next turn that allows a handoff takes it from there. If only one passes, keep it and fix the other on a later turn that isn't a handoff.

Never create the routine after a handoff, or in a handoff, what-finished, status, capped, no-tool, private-account or fixed-wording turn.

### 5.2 Create and check

First `hermes cron list` (and the routines list SOUL asks for): one pair of jobs per board. Then use the scheduled job tool:

```
hermes cron create "every 15m" "<prompt>" --name "todo-cont-<board-name>" --deliver local --failure-deliver local --timezone America/Los_Angeles --no-wrap-response
hermes cron create "in 1m" "<prompt>" --name "todo-first-<board-name>" --catch-up on --deliver local --failure-deliver local --timezone America/Los_Angeles --no-wrap-response
```

Both use the same prompt (5.3). `in 1m` fires once; `every 15m` alone would not start for 15 minutes, and a bare `1m` would repeat every minute.

Don't use `routines.py add` for these: that lane posts to Boss's main chat.

Read each saved job right after. Required: enabled, next run set (about 1 minute for the one-shot, about 15 minutes for the recurring one), `deliver` local, failure delivery local (`failure_deliver` in the saved job), `attach_to_session` not true (absent is fine). Fix it, or remove it by its ID, otherwise, and don't call it armed until it passes. Remove jobs **by ID, never by name**.

### 5.3 Tick prompt

The tick has no chat memory. Fill in the placeholders. Keep double quotes, backticks and dollar signs out of the text.

```
Self-continuation tick for C:/Users/skyla/Documents/HermesVault/02-PROJECTS/boards/<board-name>.md. SOUL.md wins over this task. First read that board, C:/Users/skyla/Documents/HermesVault/Hermes/BOSS-QUEUE.md, C:/Users/skyla/Documents/HermesVault/Hermes/JOBS.md and sections 3, 4, 5.4, 5.5, 6, 7 and 8 of C:/Users/skyla/Documents/HermesVault/01-RULES/HUGE-TODO-PLAYBOOK.md. Your claim token is tick-<date and time to the second>-<4 random characters>.
STOP CHECK. If the board status is paused, cancelled, complete, waiting-on-boss or ended-with-blockers, start no work and do CLEANUP. If today is <end-date> or later, start no work, set status complete if every item is done with proof and otherwise ended-with-blockers, add one line under To tell Boss naming what is blocked or unfinished, handle that line per section 6, and do CLEANUP.
If last-tick is none and items are ready, go straight to C. Otherwise look at A first, then do B or C.
A, RECOVER. Candidates are BOSS-QUEUE work rows (kind job or steer) that are not yet, older than 10 minutes, whose next step does not start with board:, that no stop row names under Cancels, and that have no claim younger than 30 minutes. For each, search C:/AI/orchestrator-home/orchestrator for its own Ref and for every Ref on the JOBS.md row it points to. Found: mark it handed off. Not found and it already shows 2 attempts: mark it blocked with the last recorded error, or with attempt 2 interrupted, no Ref found, and add one line under To tell Boss. If any candidate is still left, handle all of them in this one tick as one handoff and one JOBS.md row (BOSS-QUEUE rules 4 and 7): append to each next step claim, your token, the PT date and time and attempt 1 or 2, read it back and drop any row that does not show your token, write last-tick recover on the board, then finish the JOBS.md row (reuse it if it exists, with every Ref it covers and your token) and run the HARD GATE as in section 4 with the saved words. If it returns ok true, reply exactly Slaves will be on it. and make no other tool call. If it fails, record the exact error on each row, mark any row on attempt 2 blocked, and end the tick. Either way the tick ends here. If no candidate is left, go on to B or C.
B, RECONCILE. Use B when items are in-progress, or blocked with the error orchestrator has not picked up the work after 2 hours, and either no item is ready or last-tick is not reconcile. This tick is a later turn on this work, so run bash /c/hermes/home/scripts/finished.sh once. Then for each such item, take its Ref and search C:/AI/orchestrator-home/orchestrator. Judge each item by its own pieces, never by the plan state alone. An item blocked with that error changes only once its plan is in plans: judge it by B5, and if the outcome is to leave it, set it back to in-progress.
B1. A processed file ending .rejected and no plan: failure with the error instruction rejected.
B2. In processed with no plan and the lock over 60 minutes old: failure with the error processed with no plan after 60 minutes.
B3. Only in inbox with no plan: leave it. Once the lock is over 2 hours old, set the item blocked with the error orchestrator has not picked up the work after 2 hours and add a line under To tell Boss. Do not send it again.
B4. Not found anywhere and the lock over 30 minutes old: follow the section 7 stale-lock rule.
B5. In plans: the file is plans/<work id>.json. Read its state, briefs, results, failed_results and the result.md files listed. A piece covers an item if its text names the item ID. Each brief has a stem and a queued flag, and its job folder is the one in C:/AI/shared/jobs/ ending in -<stem>, with status.json holding state. A piece is ended if that state is ready-for-qa, done, failed, cancelled, dropped, parked, review-failed, needs-retard or superseded. A queued piece with no job folder yet is not ended. A check piece only checks or merges the work of other pieces in the same plan and may be shared by several items. Every other piece covering an item is its own work. Wait for the check, before applying any rule below: if the own work of an item passed, do not mark it done or failed while a check piece covering it can still report. A check piece can still report if it is queued and not ended, or if it is not queued yet and the plan state is running. Leave the item in-progress. If you cannot tell which items a check piece covers, treat it as covering all of them. If you cannot verify the artifact directly, a PASS line for that item from an independent check piece that ran, with its evidence, counts as the artifact checking out. A check piece that ended without a result (dropped or cancelled) counts as never run. If you cannot tell which pieces cover an item, check its artifact first: if it checks out and no check piece names the item as failed, it is done; otherwise treat every piece in the plan as its own work.
Proven means every piece doing the own work of the item shows verdict PASS, the artifact itself checks out, and no check piece names the item as failed. A check piece that ran and failed counts only against the items its result names as failed; if it names none, check the artifact of each item directly. Proven: done, whatever the plan state. Not proven and plan state running: leave it. Plan state done: failure. Plan state already-done: check the artifact; proven is done, otherwise failure, and the next concrete step says exactly what is still missing. Plan state blocked with no pieces at all: failure, using the note of the plan as the error. Any other blocked plan, in this order: if any own-work piece is queued and not ended, leave it in-progress. Else if its own work passed and its check piece never ran because the plan is blocked, that is not a failure: if you can verify the artifact directly, it is done when it checks out and a failure when it is wrong; if you cannot verify it directly, set it queued, lock none, add 1 to Releases and no retry, with the next concrete step run only the independent check of that artifact (name it), do not redo the work, and block it on the third release. Else if any own-work piece was queued, failure. Else none was ever queued, so set it queued, lock none, add 1 to Releases and no retry, and block it on the third release.
A failure adds 1 to Retries and the item returns to queued, or to blocked on the third failure, with a line under To tell Boss. A Claude limit stop (a result, status or plan note that says the Claude 5-hour or usage limit was hit) follows section 5.5 and is not a failure, so check for it before counting one.
Before writing each item, read its row again and skip it if its lock or Ref changed. Then update each touched JOBS.md row (done, or partly done with the remaining items named), write last-tick reconcile, checkpoint as in section 3. Do NOT run handoff.py in this tick.
C, ADVANCE. Otherwise, if items are ready (status queued, dependencies done, no Boss approval needed, not locked, any not before time has passed, no handoff still running for the item): claim them on the board with your token, job row ID and a new Ref, write last-tick advance, then run the HARD GATE as in section 4, including both read-backs. Do NOT run finished.sh in this tick. If handoff.py returns ok true, reply exactly Slaves will be on it. and make no other tool call. If it fails, release the claim, add 1 to retries (third failure blocks), record the exact error.
LIMITS. Workers only on NUC 2 and NUC 3 through the orchestrator. No jobs on Scar or Acer, no subagents on NUC 1. Never merge, spend, delete data, publish, message other people, change accounts or restart anything. Items waiting for Boss do not stop other items.
ENDING. Skip this if you ran handoff.py. An item is still pending if it is in-progress, or it is queued, needs no Boss approval, and each dependency is done or still pending. A not before time still counts as pending. If something is pending, handle any unsent line under To tell Boss per section 6. If nothing is pending: set status complete only if every item is done with proof; waiting-on-boss if everything left waits on Boss; otherwise ended-with-blockers. Add one line under To tell Boss naming what was finished or is blocked, handle it per section 6, and do CLEANUP.
CLEANUP. Set cleanup pending. As your last actions run hermes cron list, then hermes cron remove for each job ID in continuation-job, first-tick-job and resume-jobs that is still listed, by ID and never by name. Run hermes cron list again. If none of those IDs is listed, set cleanup done. Otherwise leave it pending.
OUTPUT. Unless you handed off, reply exactly [SILENT].
```

### 5.4 Reading results

- **SOUL's line** (Build your own routines): "Never use one to wait for or check handed off work." SOUL also says finished results are read "when Boss next asks what finished or in a later turn on this work, never in the same turn as a handoff, always with the finished.sh command below".
- **Retard's approval (Dec 25, 2026):** the silent `deliver=local` huge-board continuation tick may reconcile per-item progress from each item's own pieces and their job `status.json` and artifacts, until event-driven orchestrator wakes (`tell_hermes`) go live. It never starts `resultwatch.py`, never polls a single ad-hoc handoff, and never shows raw output to Boss. This approval covers only this silent huge-board continuation tick. It is not a general results watcher.
- A tick that reads results never hands off, and a tick that hands off never reads results. `last-tick` alternates them so a long job doesn't starve other items.
- `finished.sh` lists today's work and doesn't tie a verdict to a Ref. Join them by Ref, then `plans/<work id>.json`, then its pieces, for today's and older waves. Still check the artifact itself (PR checks, file hash, test): worker text is only a claim. If that can't prove a finished item, it counts as a failure, except when only its shared check never ran (next bullet).
- **Judge each item by its own pieces** (tick step B5). The orchestrator marks a whole plan `blocked` as soon as one piece has a problem while other pieces keep running. Keep an item's own work pieces apart from shared check or merge pieces:
  - **Wait for the check** (before any rule below): if the own work of an item passed, don't mark it `done` or failed while a check piece covering it can still report. A check piece can still report if it is queued and not ended, or if it is not queued yet and the plan state is `running`. Leave the item `in-progress`. If you can't tell which items a check piece covers, treat it as covering all of them.
  - **A real check counts as evidence:** if you can't verify the artifact directly, a PASS line for that item from an independent check piece that ran, with its evidence, counts as the artifact checking out.
  - **A check that ended without a result** (dropped or cancelled) counts as never run.
  - **Proven:** every piece doing that item's own work shows PASS, the artifact checks out, and no check piece names that item as failed.
  - **A shared check that ran and failed** counts only against the items its result names as failed. If it names none, check each item's artifact directly.
  - **A shared check that never ran** because the plan is blocked is not a failure. If the artifact can be verified directly and checks out, the item is `done`. If it can't be verified directly, set it `queued`, lock `none`, add 1 to Releases and no retry, with the next step "run only the independent check of <artifact>, don't redo the work".
  - **Can't tell which pieces cover an item:** check its artifact first; never turn a passed item into a failure.
  - **Otherwise, in a blocked plan:** a queued, unended own-work piece keeps its item `in-progress`; all queued own-work pieces ended and not proven is a failure; no own-work piece ever queued returns the item to `queued` without a retry. A blocked plan with no pieces at all is a failure, with the plan's own note as the error.
- `already-done` is proven by the artifact or counts as a failure. A `.rejected` instruction with no plan is a failure, `instruction rejected`.
- A finished report that reaches Hermes is used immediately: checkpoint the board and tell Boss once in one plain line (SOUL). That turn hands nothing off; the next tick hands off the next wave.

### 5.5 Claude 5-hour limit

When a Claude CLI run (`C:\Users\skyla\.local\bin\claude.exe` on NUC 1) stops on the 5-hour limit:
1. Take the reset time from the limit message. If it isn't clear, run `python C:/hermes/home/scripts/claude_limit.py` once and use its 5-hour reset (PT). **Never guess.** No reset time: mark the item blocked and say why.
2. Release the claim: status `queued`, lock `none`, Next concrete step `not before <YYYY-MM-DD HH:MM PT>; <action>`. In a turn that isn't a handoff, create one silent one-shot for exactly that PT time, and add its job ID to `resume-jobs`:

```
hermes cron create "<min> <hour> <day> <month> *" "<resume prompt>" --name "todo-resume-<board-name>-<id>" --repeat 1 --catch-up on --deliver local --failure-deliver local --timezone America/Los_Angeles --no-wrap-response
```

3. The resume prompt: read the board and redo only that item's unfinished part through section 4, unless it is done or already has a handoff still running, or the board isn't `active`.
4. Check it as in 5.2, with next run equal to the reset time. The main tick skips the item until that time, and it counts as still pending, so the board isn't ended or cleaned up. A limit stop isn't a retry.

## 6. Telling Boss

The tick is silent, so it writes each message under **To tell Boss** on the board. Only these belong there:
- a real milestone verified,
- an opened PR: `#<number> <quick title>: <quick 1-line details>`, saying whether checks passed,
- a blocker or approval that needs his call,
- full board completion, or a board ending with blockers (say what's blocked).

One or two plain lines. No paths, job IDs, costs, raw results or cron headers.

**Delivery:** **no Boss line in any turn that runs `handoff.py`**, because that reply is exactly "Slaves will be on it." Send it on the next turn that is allowed to speak, then mark it sent. Never add it to a what-finished, capped or fixed-wording reply.

**Only if it can't wait** (PR opened, blocker needing his call, board ended): a tick that isn't handing off may make **one** one-shot with `python C:/hermes/home/scripts/routines.py add "in 2 minutes" --what "Reply with only this: <line>" --name "boss-note-<board-name>-<n>"`, checked (printed SET, main chat only, attach_to_session not true), then mark the line `one-shot set` so it isn't sent again. Run `routines.py list` first. One per milestone, none for "nothing changed". In quiet hours (10 PM to 7 AM PT) schedule it for 7 AM unless something is broken or due. If it fails, the line stays on the board.

## 7. Retries, locks, dedupe

- Max 2 retries per item. Retry 1 fixes the cause. Retry 2 changes approach (smaller piece, different method, read-only version). Then `blocked: error after 2 retries: <exact error>` and move to the next independent item. Tell Boss once only if it blocks the board or is due.
- **Stale lock:** a lock older than 30 minutes is stale only if its Ref can't be found in `inbox`, `processed` or `plans` (section 4). Then release it: status `queued`, lock `none`, add 1 to **Releases**, and mark its JOBS.md row `not handed off, reusable` (if the row still covers running items, mark only this item). This is **not** a retry, since nothing ran. A third release blocks the item: `error: handoff interrupted 3 times`. A confirmed handoff is never re-run just because it's slow.
- **Never stuck in-progress:** processed with no plan for 60 minutes is a failure; rejected is a failure; still waiting in `inbox` after 2 hours blocks the item without sending it again (5.3, B1 to B3). If its plan appears later, that is new evidence: reconcile it.
- Before any handoff: check for a handoff still running for the item and for a fresh lock. A live claim with another token means skip the item (section 4, steps 2 and 3).
- Never re-queue a `done` item. Never un-block one without new evidence or Boss's answer.
- An item needing Boss's ok (spend, delete data, publish or merge, message outside people, accounts or passwords): prepare up to the line, add an `Hermes\APPROVALS.md` row, add the one-line ask, keep the other items moving.

## 8. Cleanup

The board ends when nothing is pending (runnable, running or waiting on a reset time), at the end date, or when Boss says stop or pause.

| Ending | Status |
|---|---|
| Every item `done` with proof | `complete` |
| Everything left waits on Boss | `waiting-on-boss` |
| Anything else left, including at the end date | `ended-with-blockers` |
| Boss says stop or pause | `cancelled` or `paused` |

Every ending except Boss's own stop or pause adds one line under To tell Boss, saying what finished or what's blocked.

**One cleanup path, `none` then `pending` then `done`,** the same in the tick (5.3 CLEANUP) and in a chat turn:
1. Set `cleanup: pending`.
2. `hermes cron list`, then `hermes cron remove <job id>` for every ID in `continuation-job`, `first-tick-job` and `resume-jobs` still listed. By ID, never by name. A one-shot that already ran may be gone.
3. `hermes cron list` again. None listed: `cleanup: done`.

A job removing itself from inside its own run is untested (PROACTIVE 14.9). If it fails, the job is still there, so its next tick runs STOP CHECK and tries again. If the removal worked but `done` wasn't written, or a tick couldn't run the command, the next turn that allows tools and isn't a handoff runs these three steps.

- When Boss says stop or pause, do this in that turn. Never resume a paused board on your own.
- When Boss answers a waiting or blocked item, set the board `active`, `cleanup: none`, `last-tick: none` and arm again under 5.1.
- Close JOBS.md rows only on their own proof.

## 9. Examples

**Coding backlog.** Boss sends 12 slime mold fixes. Setup turn: queue row, board `slime-mold-backlog-dec25` with 12 items, each with its files and acceptance test, both jobs armed, "Got all 12, starting them in about a minute." No handoff yet. A minute later the first tick sees items 1, 2 and 4 don't share files, claims them, adds one JOBS.md row, runs one `handoff.py`. A later tick runs `finished.sh`: the own work of 1 and 4 shows PASS, their artifacts check out and the shared check names only 2 as failed, so 1 and 4 are done (4 has PR #52) and 2 failed (retries 1). It checkpoints and stops. The next tick hands off 2, 5 and 6. Item 7 fails three times (two retries) and is blocked with the error while the rest continue. PRs only, nothing merged.

**Research board.** Boss wants 8 vendors compared and a pick. Board with one item per vendor (two dated sources per claim) plus item 9, the pick, depending on 1 to 8. The first tick sends vendors 1 to 8 in one handoff with separate output files. After reconciling, item 9 goes as its own wave. Boss hears one line when the pick is verified.

## 10. Checklist

- [ ] Boss Queue row saved first
- [ ] Board and index line; every item has status, deps, lock, retries, releases, next step, proof, PT time
- [ ] Setup turn: both jobs armed and checked (local, local failures, attach_to_session not true), both IDs on the board, one short line, **no `handoff.py`**
- [ ] Claim token written and read back before `handoff.py`; nothing after ok true
- [ ] Never `finished.sh` and `handoff.py` in one turn; no Boss line in a handoff turn
- [ ] Each item judged by its own pieces
- [ ] Checkpoint and sync verified
- [ ] Silent unless milestone, PR, blocker or done
- [ ] `complete` only with every item done; every job ID removed and `cleanup: done`

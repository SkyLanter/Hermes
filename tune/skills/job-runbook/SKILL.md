---
name: job-runbook
description: Use at the start and end of every dispatched job. Start, checkpoint, report.
---

# Job runbook (headless jobs on the NUC)

Follow the order. Do not skip "Start" or "Finish". Cost rules: skill `hermes-cost-saving`.
Slack wording (only for jobs that allow Slack): skill `retard-slack-comm`.

## 1. Start (first few minutes)

1. Read your own `brief.md` in the job root; it is the only authority for scope.
2. Read the rules card `C:\AI\shared\hermes-tuning\b\config\GAME-RULES.md` (~12 KB, ~3k tokens).
   Game jobs: open the archive `C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md` (58 KB,
   append-only) ONLY when a rule needs the full story. Never edit or delete old lines there.
3. If `progress.md` exists in the job root, read it FIRST: it is the checkpoint — resume from
   its "next step" instead of re-reading old history, old tool output or re-running commands
   that already passed. After ANY compression/compaction notice reread `progress.md` + the
   rules card BEFORE continuing.
4. Check the job folder layout once (job root, `work\`, existing `build\`, `upload\`, `qa\`).
   Note what already exists so you extend instead of redoing.
5. Write `progress.md` v1: plan steps, current state, next action.

## 2. Folders

- Job root `C:\AI\shared\jobs-tune\jobs-local\<jobkey>\` holds `brief.md`, `progress.md`,
  `result.md`, `done.json`, and the delivered `build\`, `upload\`, `qa\` folders.
- `work\` is scratch: sources, bots, captures, JSON results. Keep scripts there.
- Deliverables go into the job ROOT, copied in the same pass that creates them (never only in
  a temp or `jobs-local\work` path). Never edit `brief.md`.
- Write only where the brief allows. Never touch live Hermes, the dispatcher/worker, other
  job folders, other vault folders, or processes you did not start. Never print secrets
  (key names are fine). Never deploy, push, upload to a portal or schedule anything unless
  the brief explicitly says so; portal uploads always need Boss's OK.

## 3. progress.md cadence

Append/refresh after every step that changes state, at least every few minutes of work or
every ~15 tool calls: one line what ran, one line the measured result, one line next step.
Keep it under ~40 lines, newest at the bottom, with real numbers (counts, exit codes, QA
results, file paths). Copy each playable/ship-ready artifact into the job root as soon as a
loop passes so a crash or timeout loses nothing.

## 4. Call budget awareness

Each tool call re-sends the whole conversation, so every call costs money.
- Budget: 150 model calls for easy jobs (writing, research, review, design, packaging) and
  400 for hard jobs (game-build, game-polish, coding). Your brief or job type may give a
  lower number; the lower one wins. One assistant turn with tool calls = 1 call.
- At 80% of the budget (120 easy / 320 hard) stop starting new work and wrap up: refresh
  `progress.md`, make sure the best passing artifact is in the job root, write `result.md`
  and `done.json` with the honest state, stop your processes, reply. If a system notice says
  the iteration or run-time budget is nearly exhausted, treat it as that 80% signal at once.
- The hard cap can cut the last call, so checkpoint before you need to, not after.
- Batch independent reads/commands into one turn; keep output short (head/tail, grep, line
  limits); never dump big files or logs.
- Put logic in a script file and run it once instead of issuing many one-liners.
- Append results to JSON/CSV files and aggregate them in code; dedupe/sort/count in Python.
- Use the existing harnesses (skills `playwright-game-qa`, `game-self-review`) instead of
  hand-driving a browser for every check.
- Do not re-list folders you just listed; after a compaction recover from `progress.md`.

## 5. Finish (mandatory, in this order)

1. Run the brief's verify commands one last time on the final files and record exact output.
2. Stop every process you started (node, python, browser, server) BEFORE the final reply.
   Never kill anything you did not start; report anything you could not stop. A finished job
   must not be woken by late notices from a process it left running.
3. Copy `build\`, `upload\`, `qa\` (and `evidence\` with `upload\`) into the job root.
4. Write `result.md` in the job root: what changed, every commit (hash + message or "no git"),
   exact verify commands with results, open problems, loop table, then exactly these last two
   lines: `Self-score: X/10` and `Completed N loops`.
5. Write `done.json` in the job root per the brief/contract: schema, status (`complete` only
   when verified, else the honest state), kind, self_score, loops, output paths, QA fields.
6. Reply with a one-paragraph summary of the result, not the process.

## 6. Self-review

Run the loops described in skill `self-check-before-submit` (5+ loops, real tests, honest
score). If the score is below the bar, say so in `result.md` and list what is missing.

## Curated rules (auto)

- If done.json is missing from the job root while result.md existed, write done.json next to result.md and keep the self-score line in result.md equal to the self-score field in done.json.
- Reviewer cannot open anything under jobs-local, so every deliverable (build, upload, qa) must be copied to the shared job folder by the same step that creates it.

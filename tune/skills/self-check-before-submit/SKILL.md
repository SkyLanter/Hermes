---
name: self-check-before-submit
description: Use before submitting any job or game. Prove it, then score it honestly.
---

# Self-check before submit (Boss's rule)

Never submit on "looks done". Test the real artifact, fix what fails, then score it.

## 1. Numbers ledger

Before the final report, build a one-table ledger of every number the job states (counts,
totals, sizes, scores, timings, prices, thresholds). For each: where it comes from (file,
command output, JSON path) and where it is stated. Recompute totals in code, compare to every
place the number appears (code, UI, docs, result.md, done.json/status.json) and fix any that
disagree. Never retype figures from memory or from an earlier draft — regenerate from files.

## 2. Fresh full re-read

Read the finished deliverable end to end one more time, fresh (result.md, GAME-RULES card,
SKILL.md files, docs, UI strings, test names):
- contradictions between sections, between brief requirements and delivery, between claims
  and earlier numbers;
- arithmetic that does not add up; counts that do not match the actual files;
- requirements named in the brief that are missing or only half-done;
- placeholders, TODOs, stale paths or stale version notes.
Fix what you find, then re-check the fix.

## 3. Test the real thing

- Run every verify command the brief names, unpiped or capturing the true exit code (a piped
  command can hide a failing child), and read the output.
- Games: playtest the REAL build, not a summary — skill `playwright-game-qa` (5 viewports
  360x640, 390x844, 1024x768, 1280x720, 1920x1080), working ads, failing ads and no-SDK runs,
  console/page/request error capture, FPS/frame-diff check, and a claim-vs-reality pass: each
  feature the docs/report promise must be observed in the build (levels, meta, daily, debug
  overlay, audio, one-more-try, level 1 cannot be lost).
- Look at screenshots with the vision tool; fix layout, text size and overlap problems.
- Tools/config: run them on the deployed destination path too, not only on the source copy.
- If something cannot be tested, say so explicitly in result.md instead of implying it passed.

## 4. Fix what you find

Every failed check becomes a fix, then a re-run. Do not lower the bar to pass; if a claim
cannot be made true, remove the claim and list it as an open problem.

## 5. Loops and honest score

Do at least 5 loops. Each loop: test the real thing -> score /10 -> fix the single weakest
point -> commit or record the change. Target 10, pass at 9 or higher. The score must reflect
the final files, not the intent. Self-approve only with a real score >= 9 after >= 5 loops.
If you cannot reach 9, say so plainly and list what is missing.

## 6. Agreement of the paperwork

- `result.md`, `status.json`, `done.json` (and `progress.md` final line) agree: same
  self-score, same loop count, same QA fields, same open problems, same file paths.
- `result.md` ends with exactly `Self-score: X/10` then `Completed N loops` on the last two
  lines.
- Every path named in the report exists on disk; every commit hash exists in git log.
- Stop every process you started before reporting.

## Anti-patterns

- "All tests pass" without the command output in this turn.
- A loop table copied from a template with invented numbers.
- Fixing the doc to match a bug instead of fixing the bug.
- Claiming done while a step failed; report the failure first.

## Curated rules (auto)

- Sim numbers copied from pruned console output had to be recomputed twice: write every number to a JSON or txt file in work, then generate the doc numbers from those files, never retype stdout.
- Ship the working ?debug=1 overlay, clamp captions to the wide-screen floor (11px fails), and keep the achievement toast off the game-over title.

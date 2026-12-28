# Hermes improvement backlog (prioritized)

Date: 2026-12-26 (PT). Scope: smartness, speed, workflow and token saving for Hermes itself.
This is a planning doc only. It changes no code and no live behavior.

Every item below was grounded in the repo code, the live wake note, recent job results or the
vault lessons on 2026-12-26 02:30 to 02:45 PT. Items already in flight are listed at the end
so nobody repeats them.

How to read: P0 = do next, small and proven. P1 = high value. P2 = medium value, needs a small
design. Effort: XS under 1 h, S 1 to 3 h, M 1 day, L 2+ days. Savings are estimates and say so.

## Ranking

| # | Item | Area | Effort | Expected saving |
|---|---|---|---|---|
| B1 | Wake note: stop wiping hand written notes | workflow / trust | S | stops silent loss of Boss todos 3x per night |
| B2 | No extra hidden wake for a Boss message already being answered | token saving / speed | S | about 1 hidden model call and 2k to 4k tokens per Boss message |
| B3 | Delta wake prompt (send only what changed) | token saving | S | about 1.5k to 3k tokens per timer wake |
| B4 | Load GAME-RULES.md only for game jobs | token saving | XS | about 3k tokens per non game job |
| B5 | Earlier results in briefs: summary instead of 6k raw chars | token saving | S | 1k to 3k tokens per later phase brief |
| B6 | Wake session notes: log only wakes that acted | token saving / memory | XS | keeps the 3 note slots useful, small token save |
| B7 | File nudge poll: one cached read instead of two full reads every 2 s | speed / disk | XS | about 43k full file reads per day down to a handful |
| B8 | Wake decision journal and silent rate | smart wake | S | no direct tokens, makes wake tuning measurable |
| B9 | Per job token cost in result.md | workflow / ROI | M | ranks future backlog by real cost |

---

## P0

### B1. Wake note: stop wiping hand written notes

- What: `wake_note.parse_note` is strict (frontmatter `updated_by` must be `wake-plugin` or
  `session-end`; every todo line must be a checkbox with `id=... title=...`). When a main chat
  turn writes the note in normal markdown, `wake_engine` treats it as corrupt, saves a `.bak`
  and replaces the note with an empty one. Fix: accept a hand written note (coerce unknown
  `updated_by`, parse `- P1: text` lines as todos instead of raising), and never overwrite a
  readable note on a parse warning; quarantine or merge instead.
- Why: three rebuilds tonight, each one wiped every Priority Todo and Task Detail:
  `HERMES-WAKE-NOTE.md.corrupt-20261225-235215.bak` (`bad updated_by: 'hermes'`),
  `...20261226-011138.bak` and `...20261226-020417.bak` (`bad todo line: '- P1 ...'`).
  The plugin then wakes with an empty note and has to rediscover everything.
- Effort: S (`plugins/hermes-wake/wake_note.py`, `wake_engine.py`, tests).
- Expected saving: prevents silent loss of Boss priorities; avoids the recovery turn each
  rebuild causes.
- Overlap: PR #1 is change detection, not note parsing. Not covered.

### B2. No extra hidden wake for a Boss message already being answered

- What: `pre_llm_call` calls `engine.nudge(...)` for every Boss message. The visible turn
  answers that message, then the queued nudge fires a second, hidden wake prompt for the same
  message. Fix: do not nudge when the message is already the live chat turn (the turn itself
  will handle it), or drop a direct nudge whose event id was seen in the visible turn.
- Why: the live note on 2026-12-26 PT shows one `(wake)` block per Boss message, for example
  `wake nudge:boss_message:197e3bb9f78b` at 02:43 PT with `open: nudge:boss message` and no
  state change. Each fired wake injects the full prompt (`_build_prompt`) and appends a note.
- Effort: S (`plugins/hermes-wake/__init__.py`, `wake_engine.py`).
- Expected saving: one hidden model call per Boss message, about 2k to 4k input tokens each
  (the prompt carries note + snapshot + results). At 50 messages a day that is about 100k to
  200k tokens a day, plus the latency it adds.
- Overlap: PR #1 changes what counts as a change; this is about not firing at all for a turn
  that is already running.

### B3. Delta wake prompt

- What: `_build_prompt` sends the full note (up to `max_note_chars` 6000), the full snapshot
  JSON (cut at 6000 chars), the change list and results (up to 3000 chars) on every wake.
  For a timer wake where one key changed, send only the changed keys with old and new values
  plus the change list; keep the full snapshot for the first wake or when many keys changed.
- Why: `wake_engine._build_prompt` lines with `snap_text = json.dumps(snapshot)[:6000]` and the
  6000 + 3000 char note and results caps. Most timer wakes are one or two changed keys.
- Effort: S (`wake_engine.py` prompt builder and tests).
- Expected saving: about 1.5k to 3k tokens per timer wake. At 50 to 100 timer wakes a day that
  is 75k to 300k tokens a day. Estimate, not measured.
- Overlap: `SmartFilter.diff` already returns the changed keys, so this is small. PR #1 is
  detection, this is payload size.

### B4. Load GAME-RULES.md only for game jobs

- What: the job runbook tells every dispatched job, of every kind, to read
  `C:\AI\shared\hermes-tuning\b\config\GAME-RULES.md` (about 12 KB, about 3k tokens). Scope it
  to `game-*` kinds and briefs that mention a game, QA or a portal.
- Why: research, writing, coding and review jobs do not use game rules. About 3k tokens are
  paid at the top of each such job, before any work.
- Effort: XS (runbook skill text, not repo code).
- Expected saving: about 3k tokens per non game job. At 10 to 20 jobs a day that is 30k to
  60k tokens a day. Estimate.
- Overlap: none in PRs #1 to #7.

## P1

### B5. Earlier results in briefs: summary instead of 6k raw chars

- What: `orchestrator.inline_results` copies up to `RESULT_CAP = 6000` chars of each earlier
  `result.md` into a later phase brief. Loop tables, QA tables and code blocks ride along.
  Send a short extractor view (verdict, result lines, files, open items, and loop scores only)
  or cut the cap to about 2500 chars.
- Why: `orchestrator/orchestrator.py` line 22 and lines 641 to 668. Multi phase chains with
  2 or 3 earlier results can add 12k to 18k chars, about 3k to 5k tokens, to one brief.
- Effort: S (`inline_results` plus a test).
- Expected saving: about 1k to 3k tokens per later phase brief. Estimate.
- Overlap: PR #6 is orchestrator parallel speed, not prompt size. Not covered.

### B6. Wake session notes: log only wakes that acted

- What: every fired wake and every suppressed timer calls `record_wake`, so `Last Session
  Notes` fills with `open: nudge:boss message` lines. `MAX_SESSION_NOTES` is 3, so useful
  history is pushed out within minutes. Log one block per wake that actually did work (spoke
  or injected), and fold the rest into a counter.
- Why: live note session blocks at 02:31, 02:33 and 02:43 PT are all `nudge:boss message`.
- Effort: XS (`wake_engine.py`, `wake_note.py`).
- Expected saving: small tokens, keeps the 3 retained session blocks meaningful.
- Overlap: related to B2, can ship with it.

### B7. File nudge poll: one cached read

- What: `FileNudgeSource.poll` calls `_headings()` twice per poll and each call reads the
  whole `RESULTS-FOR-HERMES.md`. The loop polls every `nudge_poll_seconds` (2 s). Cache on
  mtime and size, read the file once, and scan only the tail for `## ` headings.
- Why: `wake_engine.py` `FileNudgeSource.poll`. That is about 43,200 full file reads a day
  inside the main chat process.
- Effort: XS.
- Expected saving: less disk work and a slightly lighter main chat loop. No token saving.
- Overlap: PR #1 covers detection of content changes; this is read cost only.

## P2

### B8. Wake decision journal and silent rate

- What: keep a rolling count (per day) of wakes fired by reason, wakes that replied
  `[SILENT]`, and suppressed wakes by reason. Put a 3 line summary in the weekly review.
- Why: Boss wants smart wakes and saved tokens; today nobody can say how many wakes were worth
  it. Data first, then raise or lower `interval_seconds`, quiet hours and nudge rules.
- Effort: S (state counters plus a small summary in the wake note or a vault note).
- Expected saving: no direct tokens. Makes every later wake tuning decision evidence based.

### B9. Per job token cost in result.md

- What: have the orchestrator or worker record the model tokens used by a job (from the
  provider usage if the runtime exposes it) in `result.md` and `done.json`.
- Why: lets the backlog be ranked by real cost saved and shows which jobs burn tokens on
  trivia. Needs a usage source from the Hermes runtime; do not fake numbers if none exists.
- Effort: M (runtime usage hook plus result template).
- Expected saving: no direct tokens. Better ROI ranking.

## Already covered or in flight (do not duplicate)

- PR #1: wake plugin catches any change (change detection).
- PR #2: reviewer slot, many slots.
- PR #3: OMH big steals design.
- PR #4: review signature system.
- PR #5: carry tonight changes into PRs (repo catch up).
- PR #6: orchestrator parallel speed up.
- PR #7: wake playbook (smart wake decisions) plus rules line.
- Recent staged work: lazy loaded skills, approve once drift checking goals, proactive
  sentinel.

## Rejected for now

- More router/provider tuning: the smart router already runs DeepSeek 1214 with limit and
  concurrency handling; no measured burn there.
- Bigger wake snapshot interval changes: wait for B8 data before touching defaults.
- Rewriting the collector in another language or adding a daemon: it is already a small Rust
  binary and not hot.

---
name: skill-save-rules
description: Use before saving or patching any Hermes skill. When a skill may be saved, staging, guards.
---

# Skill save rules (when a skill gets saved)

A skill is long-term memory only if it changes future work. Saving junk costs every later
session (index tokens) and hides real rules. Save or patch a skill ONLY in the three cases
below. The nightly curator (`C:\AI\shared\hermes-tuning\tools-B\skill_curator\curator.py`)
merges staged skills into the owning skill, promotes them, or rejects them.

## 1. When a skill may be saved or patched

Save or patch a skill ONLY:

- **(a) After a verified job success with 10+ calls (tool calls).** The job ran, the result was
  checked with real output (verify-guard), and there is a reusable procedure or pitfall.
- **(b) After a failure that was then fixed (most valuable).** Record the bug, the fix and
  the check that proves the fix. A failure without a fix is not a skill yet.
- **(c) After a Boss correction.** Patch the owning skill (the one that should have
  prevented the mistake); do not make a new skill for a single correction.

## 2. When NEVER to save

- Never for chat, questions, tests, guard tests, rehearsals or any run under 10 calls.
  A 1-call guard test once saved a junk skill; that is what staging rejects (`calls < 10`).
- Never for a one-off fact (put it in the vault or memory notes, not a skill).
- Never duplicate an existing skill: patch the owner instead.
- Never create a skill for something the skill index already covers: search first.

## 3. Where new skills go: _staging

New skills are written to `_staging\<name>\` inside the skills pack root passed to the
curator (`--skills-root`, the tuning pack folder - in the test profile
`C:\hermes\home\profiles\hermes-tune\skills\tuning\_staging\<name>\`), never straight
into the pack itself. The curator also scans the sibling folder `skills\_staging\<name>\`
(same level as the pack root), so either placement is picked up.

- `SKILL.md` in the standard format (YAML frontmatter, name = folder name, <= 8,000 bytes).
- `meta.json` with exactly these keys:

      {"source": "job|review|boss|task", "job_id": "<job>", "calls": 24, "verified": true,
       "owner_skill": ""}

Rules the curator enforces on staging:

- missing or invalid `meta.json` -> rejected, folder moved to the curator backups (never deleted);
- `calls` under 10, `verified` not true, empty `job_id`, unknown `owner_skill` -> rejected;
- `owner_skill` set or the name already exists -> merged into that skill as a patch through the
  same guards (size cap, backup, self-test, rollback);
- new valid skill that passes lint, the size caps and the self-test -> promoted to the pack.

## 4. Self-run guards (no outside reviewer)

Nothing is applied on trust. Every patch is checked in code:

1. **Size cap:** `SKILL.md` <= 8,000 bytes and the whole tuning pack <= the configured total
   (`config.json`: `max_pack_bytes`). An oversize patch is rejected and logged.
2. **Backup:** before any write the previous version is copied to
   `C:\AI\shared\hermes-tuning\b\curator\backups\<time>\<skill>\` with a sha256 manifest;
   the last 14 runs are kept.
3. **Self-test:** `selftest.py` scores the skill BEFORE and AFTER (skill_lint hard checks,
   required facts in `cases\<skill>.json`, forbidden phrases, the repeated lesson the patch
   must cover). Any hard failure is 0.
4. **Auto-rollback:** if a hard check fails or the after score is lower than the before
   score, the backup is restored and its sha256 is proven to match the manifest.

## 5. Recording the lesson

- Append the lesson to the inbox instead of writing words directly into a skill:
  `python C:\AI\shared\hermes-tuning\tools-B\add_lesson.py --job-id <job> --kind <kind> --source job|review|boss --lesson "<text>" --skill-hint <skill>`.
- One to three lines per call, <= 300 chars each.
- The nightly curator turns a lesson that repeats (2+ times) into a patch on the owning
  skill; singles wait. Never edit a skill by hand mid-job.
- Report a patch only after the curator log shows APPLIED with the backup path; a ROLLBACK
  line means the patch was rejected and the skill is unchanged.

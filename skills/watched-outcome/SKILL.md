---
name: watched-outcome
description: "Use when a measurable goal must stay true over time."
version: 2.0.0
license: MIT
platforms: [windows]
metadata:
  hermes:
    tags: [goals, watch, routine, quiet, drift]
    category: devops
    related_skills: [hermes-proactivity, boss-routines, hermes-orchestrator-handoff, product-price-monitor]
---

# Watched Outcome

## When to Use

Boss states a measurable goal that should stay true, such as "keep the tests green" or "keep open issues under 10". Not for reminders, one-off checks, or price watches.

SOUL.md and the proactive playbook win over this skill.

**Who does this:** only the head chat on NUC 1 sets up a watch. A worker on NUC 2 or NUC 3 never edits the registry, the queue or a schedule; it writes the proposed goal in its result.md.

**Never load or act on this** during a handoff, status, capped, no-tool or private-account turn.

## How it works

A watch is one entry in `C:\Users\skyla\Documents\HermesVault\06-SYSTEM\watched-outcomes.json`, added only after Boss approves it once. The runner is `C:\hermes\home\scripts\outcome_watch.py`, called by a local Hermes cron job with `no_agent=True` and `deliver=local`. It uses no model and sends no chat message.

- The approval is bound to the metric, target, direction (`most`), keep flag, folder, budget and metric timeout (`timeout_s`). If any of those change, the watch stops opening work until Boss approves the new version. The runner marks `needs_approval` true and skips the check until it matches again.
- The check must be one read-only command that prints the bare number on its last line. If it needs a script, keep it small and commit it in the project, then use its path as the metric. Write file paths with forward slashes.
- Two consecutive out-of-range looks open one fix row `outcome-watch-<id>` in `Hermes\BOSS-QUEUE.md` and append one line to today's daily note. One out-of-range look alone opens nothing, and a failed or non-numeric check resets the streak to zero. No second fix opens while `fix_ref` is set.
- The runner never starts a NUC 1 worker. The orchestrator picks up the queue row through the normal handoff path.
- The runner logs only to `C:\hermes\home\cache\scratch\outcome-watch.log`. It never prints to chat.

## Setup steps

1. Write the goal as one checkable sentence and name the exact read-only command, folder, target and direction (`most: true` means at most the target; otherwise at least).
2. Run the check once to get the baseline. If it fails, fix or replace the check before creating the watch.
3. Add the entry to the registry with `approved` false. Ask Boss one plain question for the approval. If he says yes, run `python C:\hermes\home\scripts\outcome_watch.py fingerprint C:\Users\skyla\Documents\HermesVault\06-SYSTEM\watched-outcomes.json`, copy the `<id>` line into `approval`, and set `approved` true.
4. Ensure the local cron job exists: script `outcome_watch.py`, schedule `every 30m`, `no_agent=True`, `deliver=local`. Do not create a second job.
5. Run the script once and confirm it writes only to the local log and does not open a fix while the value is in range.
6. Tell Boss one short line: what is watched, the good range, and that it is silent unless it opens fix work. Append one line to today's daily note.

## When the value drifts

- The script opens the queue row by itself after two confirmed drift looks.
- The head does not message Boss about routine drift. The fix proceeds through the orchestrator like any other queued job.
- Never fix inline, never create a second fix row for the same watch, and never change the metric to make the value pass.
- Whenever a live change is applied, update the matching Obsidian note and confirm sync 5/5.

## Stop is final

When Boss says stop, set the entry to approved false or remove it only on his word, remove its cron job if no watch remains, append one short line to today's daily note, and mark its queue row. Never restart that goal without a new approval.

## Limits

- DeepSeek V4.1 Flash only.
- Check is read only.
- No model calls in the checker. No chat delivery from the checker.
- SOUL.md is never modified.
- Never use a watch to poll a worker handoff.

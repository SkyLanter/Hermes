---
name: vault-morning-brief
description: Write a morning brief from the Hermes vault
version: 1.0.0
author: Hermes Agent
license: MIT
platforms: [windows]
metadata:
  hermes:
    tags: [Obsidian, Briefing, Vault]
    related_skills: [obsidian]
---

# Vault Morning Brief

## When to Use

Use when Boss asks for a morning brief, a daily briefing, or "what matters
today" from the vault, or when a Boss-approved morning schedule fires.

Write one short, concrete brief from Boss's local Obsidian vault.
Vault: `C:\Users\skyla\Documents\HermesVault` (also `OBSIDIAN_VAULT_PATH`).

## Steps

1. Read `06-SYSTEM\HERMES.md` first. Follow its rules: never delete or
   overwrite notes, write only inside `05-HERMES-OUTPUTS\`, no secrets.
2. Read today's daily note `01-DAILY\YYYY-MM-DD.md` (yesterday's if today's
   is missing). Note explicitly when it is missing.
3. Read the project overviews in `02-PROJECTS\` (top-level `*.md` only).
4. Write `05-HERMES-OUTPUTS\briefings\YYYY-MM-DD-morning-brief.md` with:
   - YAML frontmatter: `date`, `generated_by: vault-morning-brief`, `sources`.
   - A `## Sources` line listing the exact paths read (and any missing ones).
   - `## The one thing that matters today` — one item, or "none stated".
   - `## Project pulse` — one line per active project (status + next action).
   - `## Open loops` — unresolved asks, unanswered questions, waiting-ons.
   - `## Decisions waiting on Boss` — explicit list, or "none".
5. Keep it under 40 lines. No generic advice, no filler, no invented facts.
   Empty sections say "none found" rather than guessing.
6. If today's brief file already exists (a second run the same day), do NOT
   overwrite it: append a `## HH:MM PT re-run` section with the same sections and
   say what changed since the earlier run.
7. Append a one-line `- HH:MM — morning brief written to <path>` under the
   daily note's brief/capture section; never rewrite earlier daily sections.

## Rules

- Never edit or move vault notes other than the brief file you create.
- If a file is missing, record the path as missing; do not create it.
- This skill is run manually or by the Boss-approved cron job
  `vault-morning-brief` (job `ca75ad712bac`, daily 06:00 PT). Don't create
  further jobs; the schedule is already in place.

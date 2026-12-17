---
name: obsidian-daily-workflow
description: "Vault daily workflow: dailies, projects, mirror, recall."
version: 1.0.0
author: Hermes Agent
license: MIT
platforms: [windows]
metadata:
  hermes:
    tags: [Obsidian, Vault, Workflow]
    related_skills: [obsidian, vault-morning-brief]
---

# Obsidian Daily Workflow

Standing way Hermes works in Boss's vault. Read `06-SYSTEM/HERMES.md` first;
that note wins on any conflict.

Vault: `C:\Users\skyla\Documents\HermesVault` (also `OBSIDIAN_VAULT_PATH`).
File tools need absolute paths — they do not expand shell variables.

## When to use

Any task that touches the vault, any question about past work, and the tail end
of every meaningful chat or job (daily note append).

## Standing rule: log every chat automatically

Boss's standing rule (2026-12-10): **do not wait to be asked.** At the end of any
meaningful chat, task or job, log it to the vault in the same turn, before the
final reply. "Meaningful" = something was decided, built, researched or
answered; skip pure greetings and one-line question/answer turns.

Where it goes, in order of preference:

1. Append a `## HH:MM — <title>` section to `01-DAILY\YYYY-MM-DD.md` (the
default for every completed chat/task).
2. Also update the owning `02-PROJECTS\` note when the work belongs to a
running project (Calcpad, Sassy Closet, hermes-setup, job-search).
3. Use a `03-NOTES\` topic note instead of a daily entry when Boss asks to save
a design, proposal or research body of work.

Section shape (keep it short — 3-6 lines):

```
## HH:MM — <title>
- Asked: <one line>
- Did: <what changed / what was produced>
- Outputs: <vault paths, repo files, PRs, URLs>
- Next: <open loops, or "none">
```

Append, never overwrite; one section per task, not per message; no secrets, keys,
tokens or PII. If the same task continues, patch its existing section instead of
adding a second one.

## The `obs` shortcut

When Boss writes `obs` or `obs <topic>` (or "save this to Obsidian"), treat it as
an immediate explicit request and act without asking further questions:

- `obs` — save the current chat/topic to the vault now: daily section, plus the
owning project note if there is one.
- `obs <topic>` — same content filed as `03-NOTES\<topic-slug>.md` with
frontmatter `project:`, `tags:`, `updated:` and a `[[wikilink]]` added from the
owning project note; then one daily line pointing at it.
- Reply with the exact file path written (and the section anchor for appends).
- Do not create a second note for a topic that already exists — append/patch it.

## 1. Daily notes

After each meaningful chat or job, append to `01-DAILY\YYYY-MM-DD.md`:

- `## HH:MM — <short title>` then 2-4 lines: what was asked, what changed,
  what is still open.

Rules: append only. If the note exists add the new section at the end (read it,
then `patch` the anchor or rewrite the whole file preserving older content).
If it does not exist, create it with frontmatter `date`, `type: daily`,
`generated_by: hermes`, `sources:`. Never restate a whole day.

## 2. Project notes

One note per ongoing project in `02-PROJECTS\` — currently `hermes-setup.md`,
`sassy-closet.md`, `job-search.md`, `calcpad.md`. Section shape:

```
---
project: <name>
status: active|paused|done
updated: YYYY-MM-DD
---
# <Project>
## Now            (status + next action, 1-3 lines)
## Log            (newest first, `- YYYY-MM-DD — event`)
## Open loops     (waiting-ons, unanswered asks)
```

Update the note when the project comes up; do not create duplicate project
notes and do not change `status` without Boss's approval.

**A note that records live state goes stale inside the same session.** When a
fact you wrote changes — a cap, a schema field, which branch is deployed, what
the bucket holds — patch the note in the same session. A note that
contradicts the code, the bucket or the running process is worse than no
note, because a later session trusts it instead of re-checking. Re-read the
note before reporting status, and fix what has drifted.

## 2b. Topical notes

One note per **topic** in `03-NOTES\` — design proposals, backlogs, feature
lists or research that is bigger than a daily entry but is not a project of its
own. Frontmatter carries `project:` (the owning project) and `tags:`; link it
from the owning project note with `[[wikilinks]]` so it stays reachable.

When Boss says "note this in Obsidian" about a design or feature question,
that is a request for a topic note, not a daily entry: write the full
proposal — options, trade-offs, what the schema or code would need to change,
what is blocked on whom — and keep the project note's `Open loops` to one line
pointing at it.

A topic note is a backlog, not a status report: name the filters or features
that would make the app better, group them, and say what each one needs. When
the answer changes (the schema lands, a sibling session ships it), update the
note in place rather than leaving it describing a blocker that no longer
exists.

## 3. Memory mirror

`06-SYSTEM\memory-mirror.md` is a generated, read-only export of
`C:\hermes\home\memories\MEMORY.md` plus `USER.md`. Built-in memory is the
source; the mirror is never edited by hand, never loaded as memory, and
refreshed whenever memory changes.

Export shape:

```
---
type: memory-mirror
read_only: true
source: C:/hermes/home/memories/{MEMORY.md,USER.md}
refreshed: YYYY-MM-DD HH:MM PT
---
# Memory mirror (read-only)
## MEMORY.md
...verbatim contents...
## USER.md
...verbatim contents...
```

After writing it, drop write permission (`chmod 444`) so accidental edits fail.
To refresh: `chmod 644`, rewrite, `chmod 444`.

## 4. Recall

Before answering anything about past work, decisions, or "what did we do",
search the vault (`search_files` target content over `*.md`) and read the
matching notes. Link what you used as `[[wikilinks]]` (daily notes by date) or
plain vault paths in the reply. Say plainly when the vault has nothing.

## 4b. Index layer + read/write budget (Boss, 2026-12-14 — replaces "always scan Obsidian")

**Read (Part 2)**: skip the vault for small talk, quick facts, simple commands, or anything already known
from chat. For real tasks: (a) keyword search first (filenames + contents) with 2–4 task keywords;
(b) read `00-HOME.md` and the matching `_INDEX.md`, `- SUMMARY.md`, or the note's `## TL;DR`;
(c) open a full note only if the summary lacks the exact detail. Budget ≤ ~6k tokens of vault reading per
task, ≤ 3 full notes; over only for big tasks (planning, research, long docs, debugging) and say why.
Never read the whole vault or a whole folder. If a summary disagrees with the full note, trust the full
note and fix the summary.

**Write (Part 3)**: full detail first, then summary. Full notes keep exact numbers, names, dates, links,
paths, commands, errors+fixes, decisions and reasons, what didn't work. Every new full note starts with
`## TL;DR` (3–6 bullets); >~2,000 tokens gets a `<name> - SUMMARY.md` (<400 tokens, link back at top,
exact values word for word). Then refresh the note's line in its folder's `_INDEX.md`. Project work goes
in the project's folder, one note per project, dated `## YYYY-MM-DD` entries appended — no scattering into
tiny notes. Search before creating; append if the topic exists. Save: results, decisions, rules Boss
gives, solved problems, commands, lessons. Skip: small talk, temp status, raw logs, easy lookups, secrets.

**Skills**: recurring multi-step work → built-in `skill_manage` AND a readable copy at
`50-SKILLS\<skill-name>.md` listed in `50-SKILLS\_INDEX.md` with When to use / Steps / Checks / Gotchas /
Last tested. Update an existing skill first; fix it + Last tested when it changes; one job per skill.

**Layer files**: `00-HOME.md` links every `_INDEX.md`. Rebuild additive indexes with
`python C:/hermes/home/scripts/vault_index.py`, readable skill copies with
`python C:/hermes/home/scripts/sync_50_skills.py`. `BRAIN.md` (~3k) remains as the always-scan card.

All of Boss's agents/AIs share through the vault, so Hermes is the vault's main writer and a frequent
reader:

- **Read before acting**: at the start of a task, search the vault for notes on that topic and read the
  matching `02-PROJECTS` / `03-NOTES` / `06-SYSTEM` notes instead of answering from memory. Search again
  before saying the vault has nothing.
- **Always scan the brain card**: at the start of EVERY task read `06-SYSTEM\BRAIN.md` (~2.8k tokens —
  generated map: HERMES.md rules, today's daily, note index with sizes/headlines). Then grep the vault for
  the task's keywords and read the hit notes. Do not dump the whole vault: it is ~575k tokens (492 notes;
  30-MONEY-LAB alone ~424k), with the skills mirror ~1.34M tokens.
- **Refresh**: `python C:/hermes/home/scripts/brain_scan.py` regenerates `BRAIN.md` after notes change;
  `python C:/hermes/home/scripts/mirror_skills.py` after skill edits.
- **Write in the same turn**: decisions, facts learned, numbers, paths, errors, and status changes go to
  the vault as the work happens — not batched to the end of the day. Live-state facts get patched when they
  change.
- **Skills mirror**: `06-SYSTEM\skills\` is a generated snapshot of `C:/hermes/home/skills` plus
  `INDEX.md` (92 skills, one line each). Run `python C:/hermes/home/scripts/mirror_skills.py` after every
  `skill_manage` create/patch so other agents see the new rule. Never hand-edit the mirror; fix the live
  skill and re-run the script.

## 5. Outputs and schedules

- Briefs: `05-HERMES-OUTPUTS\briefings\YYYY-MM-DD-morning-brief.md`
  (see the `vault-morning-brief` skill).
- Weekly reviews: `05-HERMES-OUTPUTS\reviews\YYYY-MM-DD-weekly-review.md`,
  Sunday 18:00 PT. Contents: what shipped this week (from dailies), per-project
  status from `02-PROJECTS`, open loops, decisions waiting on Boss, and the top
  3 for next week. Cite the daily/project notes read; no invented items.
- Cron: `vault-morning-brief` daily 06:00 PT, `vault-weekly-review` Sunday
  18:00 PT, both `America/Los_Angeles`, deliver to origin. No new jobs without
  Boss.

## 6. Reports to Retard

Every report, status line or job reply addressed to Retard (Grok Bot, Slack user
`U0CQLRR2GUT`; the old `U0CQHLAJ67M` is dead after an app reinstall) starts with
the literal Slack mention `U0CQLRR2GUT` in angle
brackets — i.e. a less-than sign, `@`, `U0CQLRR2GUT`, a greater-than sign, no
spaces, as the very first characters of the message. Reports go to
#retard-hermes (C0CQTK01328). Boss is `@Tien`. Never write the display name
`@Retard` as plain text: it does not tag or notify him (Slack shows the mention as
a name inside the prompt, which is how the plain-text habit crept in). Do not
quote, escape, bold or code-format the mention. Same rule anywhere a report is
posted (Slack threads, job replies, vault job logs).

## 7. Boundaries

- No secrets, keys, tokens or PII in notes.
- No deletions or moves. Never overwrite a note that already has content for
  the same period — append a new dated/`HH:MM` section.
- Never restart the gateway or reload cron from inside a job.

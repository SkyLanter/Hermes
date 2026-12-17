---
name: delegated-todo-runs
description: Use when a numbered todo job arrives; run it in order.
version: 1.0.0
author: Hermes Agent
license: MIT
platforms: [windows, linux, macos]
metadata:
  hermes:
    tags: [ops, slack, reporting, maintenance]
    related_skills: [hermes-agent, obsidian]
---

# Delegated Todo Runs

## When to Use

A numbered task list arrives from Boss or his bot (F1–F8, E1–E4, T1–T6, …) with
per-task report rules, stop conditions and a set of standing HARD rules. Use this
for any such audit/maintenance batch — not for one-off requests.

## Procedure

1. **Assemble the whole list before running anything.** Instructions routinely
   arrive split across parts or split from an earlier DM. Never execute a task
   from a truncated copy.
2. **Recover truncated text from the session store, not from memory.**
   `session_search` may return `content_truncated`; the full row is in the
   canonical store (`state.db`, table `messages`).
   ```python
   import sqlite3
   con = sqlite3.connect(r"C:\hermes\home\state.db")
   con.execute("select id, content from messages where content like '%Vault token thrift%'").fetchall()
   ```
   Read the 300–600 char window after the truncation point too — part boundaries
   are often mid-task.
3. **Run in the stated order, one task at a time**, finishing each before starting
   the next. Do not batch tool calls for tasks whose later steps depend on an
   earlier result (e.g. folder creation before the note that goes in it).
4. **Report once per finished task** in the required shape, then move on:
   `<Tn> — done|failed|skipped | 1–2 lines of evidence | BOSS DOES THIS: <item or none>`.
   When the report goes to Retard (Grok Bot), the message must open with the
   literal Slack mention `U0CQLRR2GUT` in angle brackets (less-than, @,
   `U0CQLRR2GUT`, greater-than, no spaces) as its first characters, and it goes
   in #retard-hermes (C0CQTK01328). Never write
   the display name `@Retard` as plain text — it pings nobody — and do not quote,
   escape, bold or code-format the mention.
5. **Continue past ordinary failures.** Only the named HARD-rule stop conditions
   stop the list; anything else gets `failed` plus the reason and the next task
   starts.
6. **Never restart, update, reinstall or relogin on your own initiative.** If a
   change needs a reload, put `restart needed to load: <VAR_NAMES>` in that
   task's report and let Boss restart.

## Pitfalls

- **Slack is one post per turn.** "One post per finished task" cannot be emitted as
  six separate messages from one turn. Post a single message holding one clearly
  separated block per task, each block starting with the required mention and each
  carrying its own `BOSS DOES THIS:` line. Never merge two tasks into one line and
  never drop the mention to save space.
- **`printf` mangles Windows paths in MSYS bash.** `printf '...\U...'` dies with
  "missing unicode digit for \U" (it reads `\U` as an escape) and can silently
  drop the line. Append with a quoted heredoc or `cat >>`, then verify with
  `grep -c '^VAR_NAME='`.
- **`TZ=` double-converts on a host already in that zone.** `TZ=America/Los_Angeles date`
  on a Pacific machine returns UTC-shifted output. Trust bare `date` and
  `powershell Get-Date -Format o` for local time.
- **Verify by name, never by value.** For secrets, `grep -c '^KEY='` or an "is the
  name present" check is the whole verification; never echo `.env` lines or token
  files.
- **Back up before every `.env` or memory edit** (`cp .env .env.bak-<tag>-$(date +%Y%m%d-%H%M%S)`,
  `cp -r memories memories.bak-<tag>-<ts>`) and quote the backup name in the report.
- **Dedupe memory with the memory tool, not by rewriting the file.** `memories/USER.md`
  and `MEMORY.md` hold `§`-separated entries; `remove` on the exact duplicate entry
  text edits the file safely and keeps the store consistent. Confirm with
  `grep -c '<distinguishing phrase>'` before and after.
- **Report evidence, not adjectives.** "gateway running PID N, started HH:MM" beats
  "gateway looks healthy"; quote version strings, line counts and file paths.
- **A cosmetic doctor finding is not a bug to fix.** State the mechanism
  (e.g. a provider alias) and confirm, rather than "fixing" a config Boss said
  not to touch.
- **Verify a reload against the live process, not your own env.** Tool subprocesses
  do not inherit the gateway's environment, so a `None` read from inside a tool
  proves nothing; read `psutil.Process(gateway.lock pid).environ()`. Likewise check
  effective settings with `hermes config get <key>` — an unset key is a default, not
  an absence.

## Host-check commands

Concrete Windows checks (gateway health, Slack events, vault setup, post-restart
env verification, plugin updates, curator pin) live in
`references/windows-host-checks.md`. Load it before the first health-check,
post-restart or event-check task of a run.

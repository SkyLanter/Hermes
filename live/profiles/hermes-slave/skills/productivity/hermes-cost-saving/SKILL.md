---
name: hermes-cost-saving
description: "Load before any web/browser task, any long multi-step job, or when a tool is blocked by [budget-guard]. How to click websites cheaply with Playwright, keep context small, write the daily note once, and what the budget messages mean."
version: 1.0.0
author: Retard
license: MIT
metadata:
  hermes:
    tags: [budget, cost, browser, playwright, efficiency, boss]
---

# Hermes cost saving (Boss rules, 2026-12-14)

Why: one marketing job on 2026-12-14 cost about $8.50. It ran 257 model calls in one session that grew to
171k tokens per call, mostly clicking a Reddit sign-up by pixel coordinates (cdp.mjs + computer_use, 40-85 s
per step). Every extra tool call re-sends the whole conversation, so fewer, bigger steps = less money.

## 1. Websites: use the Playwright MCP tools, not pixels
- Tools come from the `playwright` MCP server (names start with `mcp__playwright__`, e.g. mcp__playwright__browser_click; if they are not in your
  list, they are deferred: call them via tool_call with the exact name, e.g. tool_call name=mcp__playwright__browser_navigate). Prefer them over browser_exec; use browser_exec only if Playwright fails.
- Flow: `browser_navigate` (url) -> `browser_snapshot` (accessibility tree with refs like `[ref=e12]`) ->
  act by ref: `browser_click`, `browser_type`, `browser_fill_form` (fill several fields in ONE call),
  `browser_select_option`, `browser_press_key`, `browser_wait_for`, `browser_tabs`.
- Each action already returns the changed page state; do not take a new snapshot after every click unless
  the page changed a lot. Use `browser_find` to locate an element by text instead of reading a huge snapshot.
- Screenshots (`browser_take_screenshot`, vision, computer_use) only when the snapshot cannot show what you
  need (captcha image, canvas, visual check). Never as the default way to look at a page.
- Do NOT use `C:\hermes\home\cache\scratch\cdp\cdp.mjs` or computer_use coordinate clicks for websites.
  computer_use stays for real desktop apps (non-browser windows, Windows dialogs).
- The Playwright browser is Chrome with its own saved profile (`C:\hermes\home\browser-profiles\playwright`),
  so logins made there persist. If a site needs Boss's password, 2FA, captcha, or payment, stop and ask.
- Close the browser (`browser_close`) when the web part of the task is done.

## 1b. Desktop (non-browser) apps: computer_use by element number
- Never click by pixel coordinates. Flow: computer_use list_windows -> capture mode="som" with app=<process name
  from list_windows> -> every element has a number -> click/type with element=<number> (background mode).
- Store/UWP apps (Calculator, Settings) appear as ApplicationFrameHost.exe in list_windows; use that as app.
- Numbers change after the screen changes: re-capture (mode="ax" is cheaper, text only) before clicking if the
  window changed. Put capture_after on the last click to read the result instead of a separate capture.
- Verified 2026-12-14 on this laptop: Calculator 7 + 8 = 15 done with 9 calls, all by element index.
- Websites still use Playwright (section 1), not computer_use.
## 2. Keep the context small
- New unrelated task = new session. If Boss starts a new task in an old long chat, tell him once: "send /new
  first to save tokens" (cron and automation jobs should always start fresh).
- Keep tool output short: `head`/`tail`, `grep`, `Select-Object -First N`, `--quiet`, `wc -l`. Never cat big
  files or dump long logs; read only the lines you need (read_file with offset/limit).
- Batch: put several steps in one terminal command or one fill_form; do not re-read a file you already read.
- Hermes compresses automatically at about 60k tokens. Before a long job reaches that, write exact numbers,
  paths and decisions to the vault so the summary does not lose them.

## 3. Daily note (vault memory) - keep it, make it cheap
- Real task (did work, decided something, learned a durable fact): ONE short append at the END to
  `C:\Users\skyla\Documents\HermesVault\01-DAILY\YYYY-MM-DD.md` - 2-4 bullets, in ONE terminal command.
  Your terminal is Git Bash, which writes UTF-8. Use a quoted heredoc so apostrophes and quotes in the text cannot
  break the command (the empty first line adds a newline so the first bullet never glues onto the last line):
  cat >> "/c/Users/skyla/Documents/HermesVault/01-DAILY/$(date +%F).md" <<'EOF'

  - HH:MM what ran / result (apostrophes are fine here)
  - open: item
  EOF
  Run it with EOF alone at the start of its own line.
  Never use PowerShell `>>`/`Out-File`/`Add-Content` without `-Encoding utf8` on vault notes (they write
  UTF-16/ANSI and corrupt the note). Do not list the folder or read the note first, and never rewrite the
  whole file. Update a 02-PROJECTS note in the same step only
  when project status changed.
- Quick questions, chat, one-line answers: no vault write and no "Saved:" line.
- Very long job (30+ tool calls): at most one extra interim append before compression.

## 4. Budget messages (budget-guard plugin)
- Footer line "Budget: X of Y USD used today (80%+)": you are near the daily cap (default 3 USD). Finish the
  current task efficiently; avoid optional extra work.
- Tool result "[budget-guard] RUNAWAY STOP": this task passed 60 model calls or 0.75 USD. Stop calling tools.
  Reply in a few lines: what is done, what is left, the exact next step, and that Boss can reply "continue".
- Tool result "[budget-guard] DAILY BUDGET STOP" or reply "Daily budget reached": today's cap is used up.
  Stop and report the same way. It resets at midnight.
- Boss overrides: "#nolimit" in his message lets that one task ignore the per-task limit; "#overbudget" lets
  it run past the daily cap. Settings: `C:\hermes\home\plugins\budget-guard\budget.yaml`. Never edit that
  file or add these tags yourself.

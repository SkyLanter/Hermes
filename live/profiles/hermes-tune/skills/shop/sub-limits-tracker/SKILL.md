---
name: sub-limits-tracker
description: Read and pace Gemini, Claude, Nebius limits.
version: 1.0.0
metadata:
  hermes:
    tags: [shop, limits, quota, pacing]
    category: shop
---

# Subscription limits tracker (v1.1.0)

Boss's standing rule: track the limits on every subscription the shop loop spends, and pace the
loop by them. Run this skill before every shop round, and whenever a reviewer has to be called.
Everything here is **read-only**: no billing change, no top-up, no key ever read, printed or pasted.

Companion script: `scripts/check_limits.py` (runs `agy usage`, reads the Claude Code usage cache,
computes pace, prints one `Limits:` line and ready-made `limits.md` rows).

## When to Use

- At the start of every shop round (the `sassy-shop-loop` cron job runs this as STEP 0).
- Before calling a reviewer, to check the 5-hour floor.
- When Retard or Boss asks "how much is left" on Gemini, Claude or Nebius.

## 0. The three subscriptions

| Sub | Plan / use | Official read-only view |
|---|---|---|
| Gemini | Google AI Pro, used by `agy` (reviewer Neon) | `agy usage` |
| Claude | Boss's Claude plan, used by `claude` Opus runs | Claude Code `/usage` (or claude.ai Settings → Usage) |
| Nebius Token Factory | Hermes's own DeepSeek model | Token Factory billing page in Edge |

## 1. One command for all of it

```bash
python "C:/hermes/home/skills/shop/sub-limits-tracker/scripts/check_limits.py"            # Limits: line
python "C:/hermes/home/skills/shop/sub-limits-tracker/scripts/check_limits.py" --md-row   # rows for limits.md
python "C:/hermes/home/skills/shop/sub-limits-tracker/scripts/check_limits.py" --json     # machine readable
```

It handles Gemini and Claude. Nebius is not machine-readable — pass it in with
`--nebius-balance 12.34` once you have read it from the billing page (step 4).

## 2. Gemini / Antigravity (`agy usage`)

```bash
export PATH="$LOCALAPPDATA/agy/bin:$PATH"   # agy is not on PATH on Windows
agy usage
```

Output is tab-separated, four columns — group, metric, `% LEFT`, reset (UTC ISO or empty):

```
Gemini Models	Weekly Limit Remaining	93%	2026-12-16T08:54:54Z
Gemini Models	Five Hour Limit Remaining	100%	2026-12-09T19:58:38Z
Claude and GPT models	Weekly Limit Remaining	100%	
Claude and GPT models	Five Hour Limit Remaining	100%	
```

- The number is **% left**, not used. `used = 100 - left` everywhere else in this skill.
- Record all four lines: Gemini week, Gemini 5h, Claude+GPT inside agy week, Claude+GPT 5h.
- The Claude+GPT rows inside agy often have **no reset time** (empty column) — log `-` for the reset.
- `agy usage` is free and does not consume model quota; it is safe to call before and after every
  agy run, which the shop skill already requires.
- **HARD rules still apply**: any agy warning or verification prompt → stop all agy use and report it
  at the top of the reply. Never read the antigravity-oauth-token file. One agy run at a time.

## 3. Claude (Claude Code `/usage` or claude.ai Settings → Usage)

Two official views, same numbers. **claude.ai → Settings → Usage in Edge is the easiest**: launch
`https://claude.ai/settings/usage` from the shell, and the Settings dialog opens signed in
("Tien - Pro") showing Current session % used + reset, This week % used + reset, a plain-word
verdict ("On track. You should reach Sunday's reset with room to spare."), `Limit resets` and
whether usage credits are on. A stale connector tab can show a Google consent error — that is not
the account session; open the settings URL directly before concluding anything.

For a scriptable read, Claude Code's `/usage`:

```bash
# 1. start an interactive session in a scratch dir, plain-text UI
cd "C:/hermes/home/cache/scratch" && claude --ax-screen-reader --model opus --effort medium
   # -> terminal(background=true, pty=true); note the session id
# 2. from the process manager
process_manage(action="submit", session_id=<id>, data="/usage")   # param is `data`, not `text`
# 3. read the panel
process_manage(action="poll", session_id=<id>)
```

Reads like:

```
Current session
13% used
Resets 11:50am (America/Los_Angeles)
Current week (all models)
22% used
Resets Dec 13, 4am (America/Los_Angeles)
```

`/usage` costs no tokens. Leave with `data="\u001b"` then `data="/exit"`.

Then read the authoritative numbers (precise %, ISO resets) without parsing the TUI:

```bash
python -c "import json,os;d=json.load(open(os.path.expanduser('~/.claude.json')))['cachedUsageUtilization'];print(d['five_hour'],d['seven_day'],d['fetchedAtMs'])"
```

- Always check `fetchedAtMs` first. If it is older than the run you just did, the panel did not
  render and the numbers are stale — open `/usage` again rather than reporting old numbers.
- **A long `claude -p` writer run does NOT refresh this cache, and one coding job can empty the
  whole 5-hour window.** The cache is only rewritten when the `/usage` panel renders, so it can read
  75% used while the window is actually at 100%. Render `/usage` (pty recipe above) immediately
  before assigning a code-writing run, and again after it, before promising the next job to Opus.
  Budget one big writer job per 5-hour window; when it is spent, say so and hand the work to
  DeepSeek rather than queueing a second Opus job that will fail on quota.
- `utilization_precise` is used%; convert to left. `resets_at` is ISO with offset.
- Fallback (Boss's other suggestion): Edge → claude.ai → Settings → Usage, with `computer_use`.
  It needs a live Google session; when it is expired the page shows
  "For your security, granting this access requires a recent sign-in. Sign in again to continue."
  Boss has authorised clicking `Sign in again` through the existing Google session. Stop and
  report with a `QUESTION:` line only if it asks for a password, 2FA code or passkey.

## 4. Nebius Token Factory (billing page in Edge)

Balance and spend are only on the web console; Token Factory publishes no balance API
(requested upstream, not shipped). Do not call the API with the key — never read the key at all.
One exception, and only when Boss explicitly asks for a **key swap**: rotation has its own
procedure (stage the key in a scratch file, probe old and new, back up, update `.env`, restart
needs consent) in the `hermes-agent` skill's "Rotating an API key in `.env`" section
(its providers-and-models reference). Reading quota is never a reason to touch the key.

1. Open the page **from the shell**, not by typing in the address bar:
   ```bash
   terminal(background=true, command='"C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe" "https://tokenfactory.nebius.com/organization/billing-details"')
   ```
   This reuses the running Edge profile (already signed in) and adds a tab. Background `type` into
   a Chromium window is refused (`background_unavailable` on `Chrome_WidgetWin_1`) and
   `brought_to_front` can fail when another window holds the foreground, so do not plan on
   typing a URL.
2. **Sign-in** (only when the page shows "Log in to continue"): click the header's `Log in`
   button, then `Get started with GitHub` on the auth card (`auth.tokenfactory.nebius.com`).
   GitHub is already signed in in Edge, so the account page appears with no typing. If the auth
   page asks for a password, 2FA code or passkey: stop and report it — never type a credential.
   Use `organization/billing-details`, not `console.nebius.com/billing` (that one is the Nebius
   AI Cloud console and dead-ends at its own login).
3. Read the **Account balance** card at the top right of Billing details. For spend open
   `Billing -> Usage` (date range, `Total $` at the right); `Billing -> Payments` lists paid
   invoices. The `+` next to the balance is a top-up button and the page shows a saved bank
   card — touch neither, and never record the card number.
4. **Auto top-up must stay OFF.** Report its state; never toggle it, never touch payment methods.
5. Log the balance in `limits.md`. If the balance is under **$5**, stop the shop loop and tell
   Retard immediately with a `QUESTION:` line.

Blocked signature: the tab lands on `auth.tokenfactory.nebius.com/ui/login` with the card
"Welcome to Nebius Token Factory" / `Get started with SSO | Google | GitHub`. That is the login
wall, not a failure — sign in with GitHub as in step 2 when Boss has said the session is his.
Only treat it as blocked (report `Nebius BLOCKED` + a `QUESTION:` line) when the credentials
prompt appears or the GitHub click does not return a signed-in console.

## 5. Pace rule (Boss, standing)

Every 7-day limit is meant to be used **evenly** each day and to finish near **0% left** at its
reset, with real shop work.

- `expected used%` = share of the 7-day window already gone since the last reset
  (`(now - (reset - 7d)) / 7d`).
- `delta = used% - expected used%`.
- **5-hour windows:** the floors are hard — never under **20% left** general, **40% left for agy**.
  The 5h windows are not paced against the week; if one is close, skip that reviewer for the round.
- Express status as `BEHIND N`, `AHEAD N`, or `ON` where N is the rounded delta.
- **Cadence from pace:** more than 5 points behind on **any** sub → rounds every **60 minutes**;
on pace → every **90 minutes**; more than 10 points ahead on **all** subs → every **3 hours**, or
skip the round.
- **Mixed signals take the tighter cadence:** one sub behind and another ahead (e.g. Claude BEHIND,
Gemini AHEAD) → run every **60 minutes** and lean on the under-used sub: Claude Opus takes the scans
and reviews, Neon/agy is used less.
- The 5-hour floors are hard and unchanged: **20% left** general, **40% left for agy**; Nebius under
**$5** stops the loop. This cadence rule wins over any "fixed interval" note.
- **Pacing never pauses the loop** (Boss standing rule, 2026-12-09). Quota pressure is handled by
  **skipping the round** or slowing the cadence to **3 h**, never by pausing `sassy-shop-loop`. The
  cron stays enabled so it resumes by itself when the 5-hour window resets or the next day's pace
  catches up. Only hard safety stops pause it: `STOP shop loop` from Boss/Retard, any agy
  warning/verification/suspension, a red `main`, Nebius balance under $5. Record the reason in
  `06-SYSTEM/shop-loop-state.md` (`pause_class`, `resume_safe`), which the 07:00 PT daily start reads.

## 6. Log: `06-SYSTEM/limits.md`

Append one dated row per subscription per check. Never rewrite earlier rows.

```
| Checked (PT) | Sub | Window | Left | Reset | Pace |
| 2026-12-09 07:08 | Gemini/agy | week | 85% | 2026-12-16T08:54:54Z | AHEAD 11 |
| 2026-12-09 07:08 | Claude | week | 78% | 2026-12-13T11:59:59Z | BEHIND 23 |
| 2026-12-09 07:08 | Nebius | balance | BLOCKED | - | login expired |
```

The note lives at `C:\Users\skyla\Documents\HermesVault\06-SYSTEM\limits.md` and is linked from
`07-WIKI/log.md`. It holds no keys, cards or tokens. Generate the rows with
`check_limits.py --md-row`. Keep the pace status in the `Limits:` line of every loop report.

## 7. Loop wiring

Every round of the shop loop (`sassy-shop-loop` cron job) does, in order:

1. run this skill (Gemini + Claude by script, Nebius by Edge);
2. pick run/skip and the interval from the pace rule — BEHIND >5 on any sub → 60 min; on pace →
   90 min; AHEAD >10 on all subs → 3 h or skip; mixed (Claude behind, Gemini ahead) → 60 min and
   lean on the under-used sub (Claude Opus scans and reviews, Neon less); any 5h window under 20%
   left (40% for agy) → skip that reviewer; Nebius under $5 → stop. **Skip, never pause, for
   quota/pacing** — the cron must stay enabled to auto-resume;
3. write the rows to `limits.md`;
4. put exactly one line in the report:
   `Limits: Gemini wk 85% (AHEAD 11) / 5h 69% · Claude wk 78% (BEHIND 23) / 5h 87% · Nebius $X`

Daily auto-start: `sassy-shop-daily-start` fires `0 7 * * *` PT and re-enables `sassy-shop-loop` only
when `06-SYSTEM/shop-loop-state.md` shows a benign pause (`pacing`, `empty_rounds`, `day_target`, all
`resume_safe: yes`). It never resumes a hard stop (`STOP`, `agy`, `red_main`, `nebius_low`); it
reports the pause instead and asks Retard.

Wiring is an **edit of the existing cron job's prompt** (`hermes cron` edit), never a second job.
Use `HERMES_HOME="C:/hermes/home"` with **forward slashes**: with `C:\hermes\home` the
gateway's CLI can silently report "No scheduled jobs" and act on a different home. If a job you
know exists does not show up, read `C:/hermes/home/cron/jobs.json` directly (`id`, `name`,
`prompt`, `skills`, `schedule`) and pass the real job id to `hermes cron edit <id>`.
Then re-read the JSON to verify the prompt and skills really changed.

## 8. Always

- Any agy warning, verification prompt or suspension: stop **all** agy use, report it first.
- An expired login (Nebius `auth.nebius.com`, claude.ai Google re-auth) or any limit under
  **10% left**: tell Retard right away with a `QUESTION:` line. Boss does passwords and sign-ins;
  never type a credential.
- Nebius balance under $5: stop and tell Retard.
- Never print or log a key, and never record `NEBIUS_API_KEY` / `.env` values anywhere. A key
  Boss pastes into chat is already exposed: after any swap, say so and have him rotate it and
  delete the message — masked output only (length + prefix), never a truncated value.

## 9. Windows notes that cost time

- `agy` needs `export PATH="$LOCALAPPDATA/agy/bin:$PATH"` in every shell; the script falls back to
  `%LOCALAPPDATA%\agy\bin\agy.exe` by itself.
- `process_manage` takes `data`, not `text`; a wrong param is silently ignored and the TUI gets
  nothing.
- Foregrounding Edge for typing can be refused ("foreground activation failed") when Hermes's own
  window holds focus — launch URLs from the shell instead.
- `computer_use` clicks on Chromium elements report `effect: unverifiable`; always re-capture to
  confirm before the next click.
- `hermes cron list` is only reliable with `HERMES_HOME="C:/hermes/home"` (forward slashes). The
authoritative job list is `C:/hermes/home/cron/jobs.json`.
- The loop job is `sassy-shop-loop`, created by the nonstop-loop job at the start of that job, not
at the end — check `jobs.json` before waiting on anything.

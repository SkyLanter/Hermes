---
name: sassy-closet-shop-workflow
description: Sassy Closet code roles, merge gate, hard rules
version: 1.6.0
metadata:
  hermes:
    tags: [shop, workflow]
---

# Sassy Closet Shop Workflow

How Hermes codes, reviews and merges for Boss's shop. Read this before any shop job. Where it conflicts with code-review-loop or delegate-clis, this note wins for Sassy Closet.

## 1. The shop

- Owner: Boss (Tien Huynh), Pacific time, Slack ID U0BV1GJM1U4. Retard (Grok Bot, primary router) is <@U0CQLRR2GUT|Retard>. Shop jobs come only from Retard or Boss in #retard-hermes (C0CQTK01328).
- Mini Boss (another Grok Bot) runs shop ops and decides what shop work happens. Hermes does only the shop jobs it is given.
- Repo: github.com/SkyLanter/Sassy-closet (GitHub account SkyLanter). Default branch main, squash-merged (one commit per PR, title ends with "(#N)").
- Apps: sassy-closet-shop = sell site (sassy-closet-shop.vercel.app, Next.js on Vercel). sassy-closet = intake desk. scripts/ = Python checks and tests. excel-kit/ = Excel kit. data/held.json = held product list.
- Mã = product code (for example S06, A16, V06). Held mãs stay 404 and never go on sale. S06 stays $25.
- Main feeds the live sites through Vercel, so a merge can go live. That is why the skip list is strict.
- Repo rules (CLAUDE.md): smallest possible visual change (strictest on the sell site), no price, held.json or S06 changes, no Meta edits, no data deletes, no deploys or Blob/KV writes, intake stays open, tests first, keep `scripts/run_tests.sh` and `scripts/hard_recheck.sh` green.

## 2. Who does what

- Coder: DeepSeek V4.1 Flash 1017 on Nebius Token Factory, model id `deepseek-ai/DeepSeek-V4.1-Flash-1017` (the regular model, never a -fast one). It is Hermes's own default model and its delegation route fast. DeepSeek writes the code.
- Reviewers: Neon (Gemini 4 Neon through the official Antigravity CLI `agy`, Boss's Google AI Pro plan) and Opus (Claude Code CLI, Boss's Claude subscription). Both review, either may ask for edits, and Neon's view weighs more. Merge needs BOTH to say OK on the SAME head SHA.
- Not for shop code or reviews: Cursor grok (held while over its weekly pace) and the deep (grok-4.7) and gemini (gemini-flash) routes. Their output never counts as a review.
- Merger: whoever runs the gate (Hermes, on a Retard or Boss job). Every "done" gets an independent recheck.
- Merge authority (Boss, 2026-12-08, replaces the old no-merge rule): Hermes may merge a DeepSeek PR itself once BOTH reviewers say OK on the same head SHA, the tests or recheck pass, and CI is green. Only VISUAL changes (look, layout, CSS, markup, copy) still need Boss. The standing exceptions still go to Boss: price / price formula / tiers / S06, `data/held.json` or `sassy-closet/lib/store.ts`, Meta, data deletes, and anything marked "Needs Boss".

## 3. How to call each model

Run from Git Bash (Hermes's terminal) inside the PR's worktree. Run long commands (npm ci, hard_recheck, agy, claude) as background processes and wait on them, because foreground commands stop at 180 s.

- DeepSeek (code): Hermes edits the worktree itself while its main model is DeepSeek. If it is on another model, delegate the coding to the route fast. Commit messages end with "[DeepSeek Flash]".
- Opus (review, read-only): `claude -p --model opus --effort medium --permission-mode plan "$(cat ../review-N.txt)"`. Always opus at effort medium. Never Haiku or Sonnet, never high/xhigh/max, never bypassPermissions.
- Neon (review, read-only): `agy -p "$(cat ../review-N.txt)" --model "Gemini 4 Neon (High)" --mode plan`. Run `agy usage` before and after. Never --dangerously-skip-permissions.
- Review prompt (same for both): repo, PR number, exact head SHA, the diff (`git diff origin/main...HEAD`), the PR body, the CLAUDE.md rules and the skip list. Ask for correctness, tests, safety and rule breaks, ending with exactly one line: "VERDICT: OK <full sha>" or "VERDICT: CHANGES <short reasons>".
- Never put keys, .env values, tokens, passwords or customer details in any prompt.
- If `gh` or `agy` is missing or not signed in, mark that step BLOCKED and say so. Never substitute another model or route for a missing reviewer; a verdict from anything but Opus or Neon does not count.
- A PR branch that is behind main must be updated from main before its head SHA is trusted. Hermes may push a merge-from-main commit to a DeepSeek PR branch; never force-push. The new tip needs both reviews again.

## 4. Hard rules

- Antigravity (HARD): official, unmodified agy only. Never read, print or copy the antigravity-oauth-token file under .gemini\antigravity-cli. No token reuse, proxying or raw API calls. Telemetry stays off. Gemini 4 Neon only, never Hydrogen, Carbon or other models. Stay inside the quota, no bursts or parallel agy runs. On ANY warning, verification prompt or suspension: stop all agy use and tell Retard at the top of the reply. "You are not logged into Antigravity" followed by "silent auth succeeded" is normal.
- Model choice (HARD, Boss 2026-12-09): never use `deepseek-ai/DeepSeek-V4.1-Flash-1017-fast` on Nebius — it costs double. Use only `deepseek-ai/DeepSeek-V4.1-Flash-1017` (main default, delegation route fast, and any direct call).
- `gh` scopes (HARD, Boss 2026-12-09): the token keeps `gist, read:org, repo` WITHOUT `workflow`, on purpose. Never suggest, ask for or run `gh auth refresh -s workflow`. Autonomous shop PRs must never modify `.github/workflows/*.yml` — rely on `scripts/run_tests.sh` and the existing CI checks instead. Only flag a workflow file when CI is genuinely broken and the fix truly requires Boss.
- Secrets: never print, log, commit or paste keys or .env values. Nebius auto top-up stays OFF. Never touch billing.
- PRs stay drafts until the moment of merge. No live, Meta or price changes without Boss. Never delete or repost a mã. No deploys. External messages are drafts only.
- No force-push, no history rewrite, no branch deletes, no --admin, no auto-merge.
- Set HERMES_HOME=C:\hermes\home before any hermes CLI command. Update only through the Microsoft Store, never `hermes update`. Don't restart the gateway.
- Boss only does passwords, 2FA, UAC and sign-ins. If an approval card times out, that step is not done.

## 5. Skip list (needs Boss, never merge)

Skip the PR and list it (BLOCKED, not merged) if any is true:

- It changes prices, the price formula or tiers, or S06 (for example lib/pricing.ts, shop-desk-price.ts, price-calculator.tsx, product-price.tsx, price bump scripts).
- It changes data/held.json or sassy-closet/lib/store.ts.
- It touches Meta (Facebook/Instagram posts or captions, meta_* scripts that write).
- It deletes data, products, mãs or user-facing files.
- It changes look, layout or copy: CSS, tailwind config, page or component markup, or user-facing wording. Visual changes are the one class Boss still decides by hand; bugs and features behind an unchanged look are not.
- It touches `.github/workflows/*.yml` (no `workflow` scope by design). Flag it only if CI is actually broken and needs Boss.
- Its title or body says Needs Boss: yes, parked, or do not merge.

## 6. Merge gate checklist (all on ONE head SHA)

- [ ] Open PR written by DeepSeek (title has [DeepSeek Flash]; a PR DeepSeek only rechecked is not one), not on the skip list.
- [ ] Head SHA noted: `gh pr view N --json headRefOid,isDraft,mergeable`.
- [ ] Worktree at exactly that SHA (`git rev-parse HEAD` matches).
- [ ] Opus: VERDICT: OK on that SHA.
- [ ] Neon: VERDICT: OK on that SHA.
- [ ] `scripts/hard_recheck.sh --base origin/main` prints HARD RECHECK: PASS on that SHA, after `git fetch origin main`. If it can't run on Windows, the PR's hard-recheck CI check green on that same SHA may stand in. Say which one you used.
- [ ] CI green on that SHA: every check in `gh pr checks N` passes or is skipped, none failing or pending.
- [ ] mergeable is MERGEABLE (no conflicts).
- [ ] Head SHA re-read just before merging is unchanged. If the tip changed at any point, redo the whole gate.

Merge: `gh pr ready N` then `gh pr merge N --squash --match-head-commit <sha>`. Keep the branch.
After: `gh pr view N --json state,mergeCommit` shows MERGED. Note the merge SHA and that main's push checks started. If any box fails, don't merge. Write a short note in the vault (05-HERMES-OUTPUTS/reviews/) and move on. If reviewers disagree, DeepSeek reworks and the new tip gets both reviews again. After 2 rounds without agreement, ask Retard.

## 7. Windows setup facts

- Clone at C:\shop\Sassy-closet (outside OneDrive) with core.autocrlf=false and core.longpaths=true, so .sh files keep LF endings.
- One worktree per PR: `git fetch origin pull/N/head:pr-N` then `git worktree add ../wt-N pr-N`.
- Python venv at C:\shop\venv with requirements.txt installed. `requirements.txt` has no `tzdata`, so a fresh Windows venv cannot import `freshness_check`; install tzdata into the venv only, never change the repo for it.
- **Always start a shop shell with `source /c/hermes/home/bin/shop-env.sh`.** It fixes three host bugs (2026-12-09): (1) PATH resolved `git`/`bash` from the Hermes **WindowsApps** payload dir, where `CreateProcess` is denied to child processes — that was the real `[WinError 5] Access is denied` in `privacy_scan` and in every `subprocess.run(["bash"…])` test, not a read-only `.git`/rmtree problem; (2) Hermes exports `MSYS_NO_PATHCONV=1` and `MSYS2_ARG_CONV_EXCL=*`, so MSYS stops translating `/c/...` args for native exes and bash scripts pass `C:\c\shop\...` paths to `python3` (the fix is to unset both before running repo scripts); (3) bash scripts call `python3`, which Git for Windows does not ship — shims `C:\hermes\home\bin\python3` (venv) and `…\git-2.56.1+1-win32-x64\usr\bin\python3` cover both normal PATH and tests that pin `PATH=/usr/bin:/bin`. The bundled `npm` is a shell script with a `#!/usr/bin/env bash` shebang that cannot run (rc=126), so `C:\hermes\home\bin\npm`/`npx` call `npm-cli.js` with the node.exe copy. The user PATH (HKCU) also has the writable `C:\hermes\home\tools\git-2.56.1+1-win32-x64\{ucrt64\bin,usr\bin,cmd}` prepended, which fixes plain cmd/Git Bash shells.
- With that env, `scripts/hard_recheck.sh` gets `privacy PASS`, `intake-npm-test PASS`, `intake-tsc PASS`, `shop-tsc PASS` locally. It still prints FAIL for two Windows-only reasons: ~45 pytest cases that assert POSIX-only behaviour (`/` separators, `//host` paths, exec bits, `PATH=/usr/bin:/bin`) and 6 shop `npm test` cases that need the Windows **symlink privilege** (`EPERM`/`WinError 1314`, i.e. Developer Mode or an admin shell). Both need a test-portability PR or Boss enabling Developer Mode; they are not env bugs.
- Do not install Python 3.11 or Node 22 to chase the recheck; the CI check covers it.
- `shop-env.sh` **prepends** to PATH (never replaces it): replacing it hides `claude` in `~/.local/bin` and makes every review step fail with "no claude". After sourcing it, `which claude` must print a path.
- `gh` lives at `C:\hermes\home\tools\gh\bin\gh.exe` (portable zip from the cli/cli release; reinstalled 2026-12-09 after it vanished from disk). `shop-env.sh` puts it on PATH and sets `GH_CONFIG_DIR="C:\Users\skyla\AppData\Roaming\GitHub CLI"` — without that, gh sees `HOME=/c/Users/skyla` and reports "not logged in" even though the keyring token is there. After sourcing, `gh auth status` must show SkyLanter (scopes gist, read:org, repo — no `workflow`, on purpose; see section 4).
- The GitHub MCP connection is read-only (PR body PATCH returns 403), so PR edits and merges go through `gh`, not the MCP tools; use MCP only for reads when gh is unavailable.
- If git is not on PATH, the bundled git is at C:\hermes\home\tools\git-2.56.1+1-win32-x64\cmd.

## 8. Reporting and asking

- Reply only inside the thread that gave the job: one reply per job, starting with <@U0CQLRR2GUT|Retard>. Retard reads it by a poll within about 10 minutes, so after posting it immediately fire `ping_retard.py` (section 11).
- Put any agy warning at the very top.
- Per PR: "#N <sha8>: MERGED <merge sha8> | SKIPPED (why) | BLOCKED (step: why)", plus the Opus, Neon, hard_recheck and CI results.
- Then list setup gaps and "BOSS DOES THIS:" items.
- Ask Retard in that same reply, as QUESTION: lines, then stop, when: setup is missing, a PR is unclear against the skip list, reviewers disagree twice, CI fails for a reason you can't see, a merge conflicts, or quota runs low. Never guess.
- Don't use delegate_task for gate steps, because background delegations post extra messages. One shop job at a time. Note: `gh` sign-in and the agy Google sign-in are Boss-only steps when a password, 2FA or sudo prompt appears; if they are missing the gate is BLOCKED, not guessed.
- Nobody can click Slack approval cards on a late-night run, and a card that times out means the step is not done. Prefer plain terminal commands (`gh` with output redirected to a file, background processes) over `powershell -Command` / `-c` / `-e` wrappers and `Start-Process`, so no approval card is raised.

## 9. Full loop: scan → code → review → merge

Do the whole job without Boss: scan with both reviewers, pick 3, code as DeepSeek, gate and merge. Proven end to end on a 3-PR run. Run every long command as a background process and wait on it. Prompt skeletons: `templates/scan-prompt.md` and `templates/review-prompt.md` — copy them, fill the SHA in, do not re-invent the wording.

### 9.1 Setup (once per session)

- `agy` is NOT on PATH. `export PATH="$LOCALAPPDATA/agy/bin:$PATH"` (v1.5.27 at `%LOCALAPPDATA%\agy\bin\agy.exe`). `agy --version` and `agy usage` before the first run; stop agy if any quota is under 20%.
- `claude` is at `~/.local/bin/claude` (already on PATH). `gh` is signed in as SkyLanter.
- The clone has no git identity. Copy it from history, never invent one: `git log -3 --format='%an <%ae>'`, then `git config user.name "SkyLanter"` and `git config user.email "huynhthangt164@gmail.com"`.
- Push hangs on a credential GUI prompt. Fix once with `gh auth setup-git`, then push as `GIT_TERMINAL_PROMPT=0 git push -u origin <branch>` in the background.
- Install intake deps once in the main clone (`cd sassy-closet && npm ci`, ~2 min); `node_modules` is gitignored so it survives every branch switch. Python tests (scripts/, excel-kit/) need no install.
- `gh pr create --body-file` needs a NATIVE path (`C:/shop/pr1-body.md`); `/c/shop/...` fails with "cannot find the file".

### 9.2 Scan (1 Opus run + 1 Neon run)

```bash
cd /c/shop/Sassy-closet && git fetch origin && git checkout -q origin/main && git rev-parse HEAD
# /c/shop/scan-prompt.txt: repo + exact SHA + "read-only", the 5-fix question, the excluded list, IDEA n / FILES / PROBLEM / FIX / TEST shape
claude -p --model opus --effort medium --permission-mode plan "$(cat /c/shop/scan-prompt.txt)" > /c/shop/scan-opus.txt 2>/c/shop/scan-opus.err
```

Neon headless needs an allow-list, otherwise it exits with `jetski: no output produced — a tool required the "command" permission that headless mode cannot prompt for`:

```bash
export PATH="$LOCALAPPDATA/agy/bin:$PATH"
agy -p "$(cat /c/shop/scan-prompt.txt)" --model "Gemini 4 Neon (High)" --mode plan --print-timeout 20m \
  --settings '{"permissions":{"allow":["read(*)","grep(*)","list(*)","glob(*)","command(*)","read_file(*)"]}}' \
  > /c/shop/scan-neon.txt 2>/c/shop/scan-neon.err
```

`--settings` is session-only and never written to disk; this is NOT `--dangerously-skip-permissions` and is allowed. If a run still dies on a permission, do not add permissions one by one — quote the code or diff in the prompt and say "Do not use any tool", which always works. A partial output file that only holds the agent's narration lines means the run is still thinking, not finished; a real failure writes the reason to the `.err` file.

### 9.3 Agree, then pick 3

Write the other model's list into a second prompt and ask for one line per idea: `IDEA n: AGREE | DISAGREE — why`. Do it from quoted code when possible (fewer agy permission failures). Keep ideas both flag, or one flags and the other agrees; drop anything already open in `gh pr list --state open` or on the skip list. Prefer the highest-value safe three: a false outage alarm or a guard that silently passes beats a refactor.

### 9.4 Code (DeepSeek, one branch per idea)

```bash
cd /c/shop/Sassy-closet && git checkout -q -b deepseek/<slug> <origin/main sha>
# smallest fix + a test that fails on the old code (git stash the source file, run the test, expect RED, stash pop)
/c/shop/venv/Scripts/python.exe -m pytest <changed test file> -q             # scripts/ and excel-kit/ tests
cd sassy-closet && node --import tsx --test --test-concurrency=1 tests/<file>.test.ts   # intake tests
```

Commit message ends with `[DeepSeek Flash]`. Then `GIT_TERMINAL_PROMPT=0 git push -u origin <branch>` and `gh pr create --draft --base main --head <branch> --title "... [DeepSeek Flash]" --body-file "C:/shop/prN-body.md"`. The body has Problem, Fix, Test, the local-verification note, and "Suggested by: X (scan). Y agreed in the cross-check."

### 9.5 Review and merge, one PR at a time

Build the review prompt from parts: "do not use any tool", repo, PR number, exact head SHA, PR body, `git diff origin/main...<sha>`, the CLAUDE.md rules and skip list, the five questions, and the exact closing line `VERDICT: OK <full sha>` / `VERDICT: CHANGES <reasons>`. Send the same file to both:

```bash
claude -p --model opus --effort medium --permission-mode plan "$(cat /c/shop/review-N.txt)" > /c/shop/rev-opus-N.txt
agy -p "$(cat /c/shop/review-N.txt)" --model "Gemini 4 Neon (High)" --mode plan --print-timeout 15m > /c/shop/rev-neon-N.txt
```

These two can run at the same time (different quotas); never two agy runs at once. Then:

```bash
gh pr view N --json headRefOid,isDraft,mergeable --jq '"sha=... mergeable=..."'
gh pr checks N          # recheck takes ~3.5 min after a push; wait for zero pending
gh pr ready N && gh pr merge N --squash --match-head-commit <sha>
gh pr view N --json state,mergeCommit
```

- Merging #1 moves main, so #2 and #3 are now behind it. Rather than re-gate a stale SHA, update each remaining branch BEFORE its single review: `git fetch origin && git checkout <branch> && git merge --no-edit origin/main && GIT_TERMINAL_PROMPT=0 git push`. That spends one review pair per PR instead of two and keeps every verdict on the current main.
- Local `hard_recheck.sh`: run it from `source /c/hermes/home/bin/shop-env.sh` (section 7). Privacy and both npm/tsc steps pass locally now; pytest still fails ~45 POSIX-only test cases, so use a scoped local pytest run of the changed test files plus the PR's recheck CI check on the same SHA, and say which of the two you used. For shell-script changes, verify by hand: build a scratch repo like the `fake` fixture (copy `scripts/hard_recheck.sh`, stub `scripts/run_tests.sh`, `privacy_scan.py`, `package.json`, `node_modules`, `npm`/`npx` shims, `git init` + one commit), run the new script, then `git show <old sha>:scripts/hard_recheck.sh > scripts/hard_recheck.sh` and run it again to prove the old one passed. Then say so in the PR body and rely on the PR's `recheck` CI check on the same SHA.
- Budgets: a 3-PR loop costs about 9 agy runs and 6 Claude runs (2 scan + 2 cross-check + 1 review pair per PR, plus the merge-main update). Count every agy run, including failures.

## 10. Nonstop loop (v1.4.0)

Boss wants the loop to keep running without him: it is an **everyday routine** that spreads the
Opus, Neon and Nebius quotas evenly across each week. It runs as a Hermes cron job, not a long chat
turn, and it must start itself every day.

- Job: `sassy-shop-loop`, schedule `every 90m` (America/Los_Angeles), deliver `slack:C0CQTK01328` (top-level post in #retard-hermes), `continuity: true` so each round sees the previous report and can dedupe, `wrap_response: off`. Skills: this one. Toolsets: files, terminal. Model: whatever the main agent model is (DeepSeek) — do not pin.
- Daily auto-start: `sassy-shop-daily-start`, `0 7 * * *` PT, deliver `slack:C0CQTK01328`. It reads `06-SYSTEM/shop-loop-state.md` and re-enables `sassy-shop-loop` only when the pause was benign.
- **Pacing never pauses the job.** Skip the round (or slow cadence to 3 h) when a sub is ahead of weekly pace or a 5-hour window is under its floor, and leave the cron enabled. It resumes by itself on the next 5-hour reset or next day's pace. Pausing is reserved for the hard safety stops below.
- One round = section 9 end to end at the fresh `origin/main` SHA: pacing gate → scan (Opus + Neon) → cross-check and pick up to 3 → DeepSeek code → gate and merge per section 6. A round may merge fewer than 3, and may merge none.
- Pacing gate, before anything else every round: `agy usage`. Skip the round and say why in one line if the Gemini 5-hour remaining is under 40%, or if weekly remaining is lower than the share of the week still left before its reset. If Claude reports a rate or usage limit, skip the round. Per round: at most 9 agy runs and 6 Claude runs, one agy run at a time.
- Stop — pause the cron job (`cronjob_manage pause`) **only** for a safety stop or a benign day-end pause (never for pacing), and record it in `06-SYSTEM/shop-loop-state.md` (`pause_class`, `resume_safe: no`) in the same turn: (a) Boss or Retard posts `STOP shop loop` in the channel or Boss says stop any other way; (b) 2 rounds in a row where the cross-check found no idea both models agree is worth doing (skip-list items never count) — `pause_class: empty_rounds`, `resume_safe: yes`; (c) any agy warning, verification prompt or suspension — also stop ALL agy use and put it at the top of the post; (d) a merge SHA's main push check failed — do not stack more merges on a red main; (e) not a job-stopper, but the same idea BLOCKED twice is dropped for good into the Dead ideas list below. Hitting the day's target or an empty round is `day_target` / `empty_rounds`, both `resume_safe: yes`; a pacing squeeze is never a pause at all — skip the round instead.
- `06-SYSTEM/shop-loop-state.md` is the single source of truth the daily start reads: keep `status`, `pause_class`, `pause_reason`, `paused_at`, `paused_by`, `resume_safe`, `last_round_at`, `last_target_day` current, and append a dated line under Log. Classes `STOP`, `agy`, `red_main`, `nebius_low` are hard safety stops and are **never** auto-resumed; only Boss or Retard re-enables those.
- The cron job cannot read Slack history (no Slack API). A `STOP shop loop` post only reaches Hermes if it mentions `@hermes`, so it arrives as a normal chat turn; that live session pauses the job and posts why. Never claim the job polls the channel.
- Report shape per round, one top-level post starting with the literal `<@U0CQLRR2GUT>` mention: pacing line (agy usage numbers), the main SHA scanned, what the cross-check agreed on, then per PR `#N <sha8>: MERGED <merge sha8> | SKIPPED (why) | BLOCKED (step: why)` with the Opus, Neon, recheck and CI results, then what is left for next round. Keep it short and plain. Then immediately fire `python C:\hermes\home\scripts\ping_retard.py --event shop_round --thread-ts <post ts> --summary "<same one-liner>"` (section 11) so Retard wakes at once instead of waiting for its poll.
- State: append one line per round to `05-HERMES-OUTPUTS/reviews/2026-12-shop-loop.md` in the vault, and keep this skill's Dead ideas list current.

### 10.1 Running a rolling loop (cron mechanics)

The loop is a cron job so it survives the end of a chat turn. Create it with
the CLI, not the `cronjob_manage` tool, when the job needs several `--skill`
flags or a long prompt read from a file:

```bash
HERMES_HOME="C:/hermes/home" hermes cron create "every 60m" "$(cat prompt.txt)" \
  --name <name> --deliver "slack:C0CQTK01328" --repeat <n> \
  --catch-up off --no-wrap-response --continuity \
  --skill sassy-closet-shop-workflow --skill sub-limits-tracker \
  --timezone America/Los_Angeles
```

- **`HERMES_HOME` must use forward slashes.** A backslash path makes the CLI
  act on a different home: it writes a stray directory and reports success
  while the real config is untouched.
- **Leave `--model` unset** so the job follows the main agent model. A job that
  names a model keeps it after a default switch — that is how a loop silently
  keeps running on the model you just replaced.
- `--repeat <n>` bounds the run so the last round lands before the cutoff.
- Verify after creating: read `C:/hermes/home/cron/jobs.json` and check `id`,
  `skills`, `deliver`, `repeat`, `model` and that the prompt landed in full.
  `hermes cron doctor` catches schedule problems but not a truncated prompt.
- The prompt must carry the hard stop time (the job pauses itself when the
  window closes), the pacing gate, which branches are off limits, and every
  environment pitfall — the job runs in a fresh session with none of this
  context, so anything omitted is a mistake it repeats.
- A cron job cannot read Slack history, so it cannot see a STOP post. Only a
  message that reaches Hermes as a turn can pause it.

### 10.2 A long unattended run may have other agents on the same repo

Sibling Hermes sessions can work the same repo at the same time, each in its
own worktree but sometimes in the same one. Before touching a worktree, confirm
it is yours (`git -C <worktree> status --short` must be empty) and re-check
before committing. If files you did not touch are dirty, another session is
live there — commit only your own paths, never `-A`, and never
`checkout`/`reset --hard` a worktree you did not create.

A sibling merge can also strand your commit on a stale base, carrying a revert
of a value the merged PR had just set. Before pushing, diff your branch against
the CURRENT origin/main and confirm it touches only the files you meant to
change; if the base moved, rebuild the branch (cherry-pick only your own files
onto a fresh branch off origin/main), re-run the checks, and push the rebuilt
one. Pushing the stranded branch reverts someone else's merged fix.

## 11. Wake Retard (instant webhook)

Retard's poll lags ~10 min, so every reply and every finished shop round must also fire a webhook:

```bash
python C:\hermes\home\scripts\ping_retard.py --event reply --thread-ts <thread ts> --summary "one line"
python C:\hermes\home\scripts\ping_retard.py --event shop_round --summary "round done: #12 MERGED, #13 SKIPPED"
```

- Run it immediately AFTER the Slack reply/post lands (or right after the round's post), same turn. Event names in use: `reply`, `shop_round`; `--test-id` is for smoke tests only.
- The script reads `RETARD_WEBHOOK_URL` and `RETARD_WEBHOOK_SECRET` from `C:\hermes\home\.env`, POSTs `{event, thread_ts, summary, test_id, ts}` with `Authorization: Bearer <secret>`, timeout 15 s. It prints only `HTTP <code>` plus the body; exit 0 on 2xx, 1 on config/transport error, 2 on non-2xx.
- Missing `RETARD_WEBHOOK_SECRET` is a config error, not a shop blocker: post the reply anyway, then report `Webhook: CONFIG ERROR (missing RETARD_WEBHOOK_SECRET — Boss pastes it)` as a setup gap. Never put the secret in a message, prompt, PR or log; Boss pastes it into `.env` himself.
- Do not add retries, daemons or a queue; one fire-and-forget call per reply. A failed ping never changes the PR verdict or round result.

## 12. Dead ideas

Ideas that came back BLOCKED twice, or that a round proved are not real on current main. Never re-propose; if a scan raises one again, answer DISAGREE with a pointer here.

- `/admin/shop` reads the catalog twice per render (round 3 idea, disproved 2026-12-09: the layout
  reads nothing; `loadShopCatalogForAdmin()` reads once).
- CI `check` build retry hides a broken build (round 3 idea, disproved 2026-12-09: the `until` loop
  still exits 1 after 3 failed builds).

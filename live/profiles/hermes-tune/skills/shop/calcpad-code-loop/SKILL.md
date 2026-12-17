---
name: calcpad-code-loop
description: "CalcPad repo: worktrees, Opus burn tasks, reviews, deploys"
version: 1.0.0
metadata:
  hermes:
    tags: [shop, calcpad]
---

# CalcPad code loop

CalcPad (github.com/SkyLanter/calcpad, Vercel project `sassy-closet/calcpad`, live at
`calcpad-mu.vercel.app`) follows the Sassy Closet discipline (see `sassy-shop-workflow`) but has its
own layout and no JS CI. Load this before any CalcPad code, review or deploy job.

## When to Use

Any CalcPad PR (build, review, rebase, merge), any edit to the Opus burn queue, any deploy, and any live
audit of `calcpad-mu.vercel.app`. Also load it before answering a status question about the loop, so the
answer matches the real gates and the quota rules.

Route contracts and expected numbers for a re-audit live in `references/live-audit-contracts.md`;
the prompt builder that avoids python's git problem is `scripts/mk-review-files.py`; what production is
actually serving (and whether it came from a merge or a dirty tree) is `scripts/deploy-state.py`.

## Where things live

- Clone: `C:/hermes/calcpad/repo` (**shared** — other agents switch its branch; never code there).
- One worktree per PR: `git -C C:/hermes/calcpad/repo worktree add ../wt-<slug> -b hermes/<slug> <base sha>`.
  There are 40+ stale `wt-*` dirs; before touching one, `git status --short` must be empty.
- Node modules: a worktree has none. Create a junction (bash `cmd //c` silently fails):
  `python -c "import subprocess;subprocess.run(['cmd','/c','mklink','/J',r'C:\hermes\calcpad\wt-X\node_modules',r'C:\hermes\calcpad\repo\node_modules'])"`.
- Native git/`gh` reject `/c/...` paths here (`MSYS_NO_PATHCONV`): pass `C:/hermes/...`.
- The workspace root `C:/hermes/calcpad` is **not** a git repo: `gh` run from there answers `failed to run git: fatal: not a git repository` and returns nothing, which reads like an empty PR queue. Pass `-R SkyLanter/calcpad` (works from any cwd) or `cd C:/hermes/calcpad/repo` first.
- The shared clone's *working tree* is not `main` (a sibling leaves it on some old branch), so reading
  files there finds nothing that merged code contains. Read merged code from the commit
  (`git show origin/main:lib/routes.ts`) or from a worktree created at that SHA.
- Removing a worktree: delete the `node_modules` junction first (`cmd /c rmdir` via
  `python -c "import subprocess;subprocess.run(['cmd','/c','rmdir',r'C:\hermes\calcpad\wt-X\node_modules'])"`
  — a bare `cmd //c` in this bash opens an interactive `cmd.exe` instead of running anything), then
  `git -C C:/hermes/calcpad/repo worktree remove --force C:/hermes/calcpad/wt-X` with the **absolute**
  path; a relative `../wt-X` is rejected with `fatal: not a working tree`.

## Gates (there is no CI)

The only workflow is `.github/workflows/build-ios-ipa.yml`, and `gh pr checks` reports nothing. So a
PR is gated by: `node node_modules/typescript/bin/tsc --noEmit`, `node node_modules/vitest/vitest.mjs run`
(full suite ~700 tests, ~60 s), `node node_modules/next/dist/bin/next build` (rc 0, and the route
list must show any new API path), plus Opus and Neon both `VERDICT: OK <full sha>` on the same head.

## Opus burn loop (`C:/hermes/calcpad/burn`)

- `driver.py` runs `claude -p --model opus --effort medium … --permission-mode bypassPermissions`
  on the first not-yet-done file in `burn/tasks/*.md`, **sorted by filename**, one at a time, and
  auto-commits the worktree. It idles at 5-hour limits and escalates only at 100% weekly.
- A task's first two lines are `# worktree: <path>` and `# title: …`; the body is the whole prompt.
  Number a new task so it sorts after the running one (e.g. `40-…`).
- The driver never dedupes: before queueing, check `gh pr list --state open` — a sibling session may
  already have built the same thing (that is how PR #34 duplicated a queued mobile-grid task).
- **A pinned single-task run re-runs that task forever.** `run_track_*.sh` calls
  `driver.py --task <name>`, and `state.json`'s `done` list only gates the queue-driven path, so a shell
  loop around `--task` keeps re-running an already-finished task and burning Opus on repeats. When a
  burn round's work is already committed, kill the driver (see pause section) and read `state.json`
  `history` grouping by task to spot the repeats.
- **A queued task's premise is not evidence.** Land tasks open with "`main` has no <feature>" cut from
  an old ancestor; by the time Opus reaches them the feature may already be live. Before letting a
  landed-style task run, read `git show origin/main:<component>` for the symbols it claims are missing
  and, when it is a UI feature, check the deployed site. If it is already there, move the file to
  `burn/tasks/archive/SUPERSEDED-<date>-<name>.md` (the driver only reads `tasks/*.md`, so archiving is
  what actually skips it) and write `archive/SUPERSEDED-<date>-README.md` with the per-claim evidence
  and how to revive it. Park only what you can prove redundant — leave speculative ones alone.
- **Check for a driver before starting one.** `burn/heartbeat.json` (pid, task, mode) plus
  `Get-CimInstance Win32_Process | Where Name -eq 'python.exe'` decide it. A sibling session may have
  archived `burn/PAUSE` and relaunched while you were reviewing; in that case adopt the running driver
  as the single coding lane, do not spawn a second, and fix the queue instead of the process list.
- **The driver fails fast and re-loops on a missing worktree.** `DONE <task> :: missing worktree <path>` in
  `burn/logs/driver.log` means the task never reached Opus — create the worktree and its `node_modules`
  junction first, then it is picked up on the next pass. Plan the queue around that: a task file whose
  `# worktree:` does not exist yet burns a loop pass, not quota.
- **Queue a dependent task only after its prerequisite merge.** A spec area that adds a control for a sort
  or endpoint the base does not have yet (e.g. pills whose "Top" pill sends `sort=quality`) must sit behind
  the PR that introduces it, or its branch is cut from a base where the tests cannot pass. Order by
dependency, not by area number; write the task when the dependency is in `origin/main`.
- **`LIMIT_5H` throws the running task's work away.** The driver logs
  `DONE <task> :: LIMIT_5H …` + `5h limit hit — Opus idle for N m`; nothing was committed, so the task stays
  pending and re-runs when the window resets. Report that as a 5-hour stop with the weekly figure beside it
  (e.g. weekly 76% used) — weekly 100% is a different, louder event.
- `burn/heartbeat.json` shows which task/worktree is live; `burn/logs/driver.log` has START/DONE.

### Stopping the loop on a Boss/Retard pause

- `driver.py` has **no pause hook** — its loop re-reads only the task queue and its own state, so a marker
  file changes nothing for an already-running process. Killing it is the only stop.
- Kill the running `claude` child **first**, then the driver. Killing the driver first lets `run_claude`
  return and the loop instantly schedules the next pending task.
- **A driver parked on a quota window has no child to kill.** `burn/heartbeat.json` mode `idle_5h` (or a last
  log line ending `5h limit hit — Opus idle for N m`) means `run_claude` already returned and nothing is
  burning Opus: kill the python driver pid alone and go straight to the pause marker. Hunting for a
  `claude.exe -p` child that does not exist is how a pause gets half-done while the loop is still alive.
- **Wrap the whole `-Command` payload in single quotes.** In this bash, `powershell.exe -NoProfile -Command "…"`
  gets `$_` expanded and its inner double quotes eaten, so `Where-Object { $_.Name -eq 'python.exe' }` arrives as
  `Where-Object { /c/hermes/calcpad.Name -eq … }` (or `Get-CimInstance : Invalid query`, or a literal
  `-Filter "Name=claude.exe"`). The single-quoted form `-Command 'Get-CimInstance Win32_Process | Where-Object { $_.Name -eq "python.exe" }'`
  passes through intact; quoting `$_` also stops cwd injection into the expression.
- `taskkill //PID <n> //T //F` does not work from this bash (MSYS leaves `//PID` literal → `Invalid
  argument/option`). Use PowerShell:
  `powershell.exe -NoProfile -Command "Stop-Process -Id <claude_pid> -Force; Start-Sleep -Seconds 1; Stop-Process -Id <driver_pid> -Force"`
  — match the burn child by `claude.exe -p --output-format text --permission-mode bypassPermissions`, its
  start time being the driver's last `START` line.
- Then write `burn/PAUSE` (paused_at / by / reason / `auto_resume: no`), archive and delete `burn/driver.lock`,
  and set `pause_class: STOP`, `resume_safe: no` in the vault `06-SYSTEM/shop-loop-state.md`. A dead pid's lock
  is only treated as stale at the *next* start, so clearing it stops a session that never read the pause note
  from relaunching the burn.
- Confirm the crons with `cronjob_manage action=list`: `calcpad-pr-loop` and `calcpad-burn-guard` must be
  `enabled: false`. A sibling session may already have paused them — verify rather than assume either way.
- Closing a stray draft on a completion order: `gh pr close N -R SkyLanter/calcpad --delete-branch --comment "<why>"`
  in one call, then `gh pr view N --json state` → `CLOSED` as the read-back. Delete the branch only when the
  content is deliberately not shipping; leave it when a later milestone may revive it.
- Sweep for a second track (`driver_b.py`) and for orphan `claude.exe -p` children left by older drivers: they
  keep burning Opus with no parent. Leave alone any process whose command line sources
  `~/.claude/shell-snapshots/` or that runs vitest/build for a `gh pr create` in flight — those belong to a
  sibling session wrapping up a fix, which a pause is supposed to let finish.
- Verification trap: `Where-Object { $_.CommandLine -match 'driver.py' }` matches its own command line and the
  parent bash, so bash.exe/powershell.exe rows appear even when nothing runs. Filter on `Name -eq 'python.exe'`
  (or assert the python row is absent) before reporting the loop idle.

## Reviews

- **Never hand-type a commit SHA into a gate or review tool.** Read it from the source of truth and pass that
  exact string: `SHA=$(gh pr view N --json headRefOid --jq .headRefOid)`. A typed or remembered sha (even one
  that looks right) makes the diff empty and the tool prints `empty diff` / writes nothing — which reads like
  a broken tool instead of a wrong identifier, and a `--sha` that is not the real head also produces a diff
  that reverts whatever landed between them.
- **Read the prompt's own base line before spending a verdict.** The generated `review-N.txt` opens with
  `Merge target: origin/main (<sha>)`. If that sha is newer than the commit your branch was cut from, the
  quoted diff contains reversions of main's newer commits and the reviewer will flag phantom deletions.
  `git checkout -B <branch> origin/main && git cherry-pick <head>` first, re-run all three gates, force-push,
  then rebuild the prompt — one rebase costs far less than a CHANGES verdict on a stale base.
- Build prompts with `python C:/hermes/calcpad/mk-review-calcpad.py --pr N --sha <full> --out C:/hermes/calcpad/review-N.txt`
  (quotes the diff, splitting >15k char diffs by whole file, plus PR body and the CalcPad rules).
  Run it **from `C:/hermes/calcpad/repo`** and **after `source /c/hermes/home/bin/shop-env.sh`**:
  from the workspace root it prints `empty diff`, and with the WindowsApps git on PATH python's
  `subprocess` dies with `PermissionError: [WinError 5]`.
- If that `WinError 5` survives the cd + `shop-env.sh`, stop fighting it: python on this host cannot
  `CreateProcess` the only git (`/ucrt64/bin/git`; there is no native `C:/Program Files/Git/...`), so
  build the inputs in bash and the prompt with the bundled `scripts/mk-review-files.py`:
  `git diff origin/main...<sha> > diff.patch`, `gh pr view N --json body --jq .body > body.txt`,
  `… --json title --jq .title`, then
  `python <skill>/scripts/mk-review-files.py --pr N --sha <full> --base-sha <main7> --diff-file diff.patch
  --body-file body.txt --title "$(cat title.txt)" --out review-N.txt`. Same prompt shape as the original
  tool (rules block, per-file parts, verdict line), so the reviewers see no difference.
- `claude -p --model opus --effort medium --permission-mode plan < review-N.txt > rev-opus-N.txt` —
  pipe the prompt on **stdin**; a 35k-char prompt dies as argv. A run takes 2-5 minutes: start it as
  a tracked background process and wait, never as a 600 s foreground call you then re-run.
- **After a fix round, review only the delta.** Send both reviewers `prev-reviewed-sha..new-sha` plus a
  numbered "the N points you raised, and what answers each" list, and re-run the full gates on the new
  head. Reviewers accept that instead of a second whole-PR prompt, and it is what keeps Neon's weekly
  quota alive across three or four rounds. Say plainly which earlier points are deliberately NOT fixed
  and why, or the reviewer re-flags them as omissions.
- **A reviewer's summary of what it fixed is not evidence.** A writer can report "`withoutLinks` added,
  stored `coverThumbUrl` stripped" while neither exists in the tree — gates still pass because nothing
  references them. Before asking for the next verdict, `grep -n '<symbol>'` each claimed addition and
  `git show HEAD:<file>` the claimed deletion; re-review only what is really there.
- **A review file that exits 0 is not a verdict.** When Claude's 5-hour window runs out mid-run, `claude -p`
  writes one line (`You've hit your 5-hour limit · resets …`) into the output file and exits 0, so
  "file is non-empty, process finished" reads like a completed review. Always `grep -c 'VERDICT'` the
  output and `grep '5-hour limit'` it before trusting the run; a hit on the quota line means no verdict
  exists and the next step is a quota decision, not a merge. Under an owner-delegated merge, ship it on
  the local gates under the personal-repo rule and say in the same message: no verdict, the quota numbers
  that made it impossible (Claude 5 h used/reset, Neon weekly remaining), and every gate actually run.

## Sibling agents work this repo at the same time

A round can be overtaken: PRs get merged by another session while this one is still coding, and main
can move four or five commits in an hour. Before pushing, and again before reporting, `git fetch origin`
and read `gh pr list --state open` plus `git log --oneline -5 origin/main`. If your head is already in
main, do not force-push or rebase it — build a fresh branch off current main with only the still-missing
change, and close a PR whose content has already landed (say which merge covered it). Re-read main's
actual files (`git show origin/main:path`) before claiming a fix is or is not in place: a merge that
carries your code does not necessarily carry your later review fixes.

- **A contradicting/cancel command can land in a second Hermes session while the first is still acting.**
  Read what the first session actually did instead of re-deriving it from live state: its transcript is in
  `C:/hermes/home/state.db` (`messages` table filtered by `session_id`), and `C:/hermes/home/logs/agent.log`
  lines carry the session id and prompt; tool outputs there show the exact env/deploy commands and whether
  it cleaned up its worktree. That matters most when a `--force` env override destroyed the old value.
- **One owner per milestone.** When Boss/Retard hands a numbered plan to the live Slack thread, the
  hourly `calcpad-pr-loop` cron is a second owner of the same branches: it opens overlapping PRs, closes
  yours as "superseded", and merges its own consolidation PR while your review pair is still running.
  Before starting such a plan, `cronjob_manage action=list` and pause `calcpad-pr-loop` with a written
  reason, and record the pause in `06-SYSTEM/calcpad-loop-state.md` (`pause_class: other`, `resume_safe: no`,
  `paused_by: <thread id>`) so a returning session does not resume it. A round already in flight keeps
  running — expect it to push, so re-fetch before every push and expect its commits in your worktrees.
- Relayed plans that name PRs (`finish and merge #41/#42/#43`) cannot be satisfied by a consolidation PR
  the other lane invented: reopen each named PR (see the reopen mechanics) and merge that content, or say
  explicitly which named PR no longer has unique content and which merge absorbed it.
- Neon takes the prompt on argv only (`-p '<text>'`), and Windows caps a child command line at ~32k, so a
  full diff + body prompt (50k+) fails to launch. Feed it on stdin instead:
  `agy --mode plan --model "Gemini 4 Neon (High)" --input-format stream-json --output-format stream-json < msg.ndjson`
  where `msg.ndjson` is one line: `{"event":"user","message":{"role":"user","content":[{"type":"text","text":"<prompt>"}]}}`.
  The `event` field is required (`{"type":"user"}` alone is rejected); the answer is the last
  `{"event":"result",…}` line, in `result.response`. `tmp/agy_stdin_review.py` does this and writes the text out.
- Neon takes the same prompt differently: `agy -p "$(cat …)"` dies on a 40k argv
  (Windows limit ~32k), `-p -` does not read stdin, and `--print --input-format text`
  makes `--print` eat the flag as its prompt. Put the prompt in a file under
  `C:/hermes/calcpad`, then call
  `agy -p "Read the file C:/hermes/calcpad/review-N.txt with the read tool, then carry out the review instructions in it exactly. Use no other tool and edit nothing." --add-dir C:/hermes/calcpad --model "Gemini 4 Neon (High)" --mode plan --settings '{"permissions":{"allow":["read(*)"]}}'`.
- Long `terminal(background=true)` jobs (vitest, `next build`) can be killed between
  tool calls on this host; run those in the foreground with a 600 s timeout instead,
  and keep each tsc/vitest/build in its own call so a timeout loses only one step.
- Neon: `agy usage` first. The pacing gate is weekly remaining >= share of week left **and** five-hour
  remaining >= 40%; below that, hold Neon and say so instead of spending it. Under 20% weekly is a
  stop. Neon is then unavailable as a reviewer, and since a merge needs both verdicts the PR stays
  BLOCKED — report the numbers and ask, never merge on one verdict and never substitute another model.
  If the owner has already delegated the merge to you in this run, a one-verdict merge is still not a
  normal gate pass: say in the same message that the second verdict is missing, quote the quota numbers
  that made it impossible, and list the gates you did run (tsc / full suite / build) so the decision is
  auditable instead of looking like the gate was skipped.
- An evidence/fixture file must never carry the deployment host or real model names and titles; counts
  and
  verdicts only. Scrubbing it later does not remove it from git history, so say that plainly rather
  than implying the leak is erased.
- A PR whose head SHA moves (a sibling pushing a fix) invalidates the earlier verdict — re-review the
  new SHA or the merge gate does not hold. So rebase only immediately before the review pair, and re-check
  `origin/main` then: every rebase costs one Opus run and one Neon run (Neon weekly is the scarce one).
- A verdict on the body is not enough: both reviewers re-read the PR **body** in the prompt. An out-of-date
  body (test counts, RED run, a claim about a deleted export) comes back as `VERDICT: CHANGES` even when the
  code is right. Update the body to match the exact head before running the pair.

## Deploy and live verification

- Deploy only from a clean worktree at the exact `origin/main` commit: run
  `npx.cmd --no-install vercel --prod --yes` there (the CLI is in the shared repo's
  `node_modules`; there is no standalone `vercel` binary in the tools dir).
- **A fresh worktree has no `.vercel/project.json`, so `vercel --prod` there creates a NEW project named
  after the directory** — it answers `Production URL: https://wt-<slug>.vercel.app` and leaves `calcpad`
  untouched, which reads like a successful deploy. Link it first:
  `mkdir -p wt-X/.vercel && cp repo/.vercel/project.json wt-X/.vercel/`, then deploy; if the stray
  project already exists, `vercel project rm <slug> --yes`.
- **`meta.gitCommitSha` absent / `meta: {}` in `vercel ls … --json` means the deployment came from a
  dirty working tree, not from a merge.** Such NO-SHA production deploys still claim
  `calcpad-mu.vercel.app` the moment they go READY, so unmerged WIP can be exactly what Boss is looking
  at. `python scripts/deploy-state.py` prints the recent production deployments (time, `SHA` or
  `NO-SHA-DIRTY`) and which one currently holds the alias — run it before believing any merge-time guess.
- `vercel inspect <dpl|url> --json` shows `readyState` and `aliases` (`calcpad-mu.vercel.app`), but a
  CLI deploy carries **no commit metadata** — tie it to a SHA by the merge time and by rebuilding
  from that SHA.
- To date the build production is actually serving, list deployments and compare their creation stamps
  with the merge times: `vercel ls calcpad --environment production` (`--prod` is deprecated) then
  `vercel inspect <dpl> --json` for `createdAt`/`readyState`. **Several recent deployments keep the same
  alias**, so finding `calcpad-mu` on a deployment proves nothing about which one is current — the newest
  `createdAt` does. A merge that happened after the newest deploy is not live yet; say that explicitly
  and judge it by whether its non-test change alters behavior (dead-code removal + guard tests ⇒ audited
  behavior still stands).
- **"The live site is empty / all my media is wiped" is a client-render or deploy question until the
  counts say otherwise.** Triage in this order: unlock → hub header `N models · Nk items` → creator strip
  with its per-creator counts → a model feed's `24 of N shown` → a thumb (`200 image/webp`) and a ranged
  `/stream` (`206 video/mp4`). Do not open with a revert: an R2 document cannot be emptied by a UI change,
  and a feed that renders `items: []` during its first page (grid fills a second later) is a client-state
  regression whose fix may already be the commit that is live. Name the deployment that broke it before
  naming a merge, then redeploy clean `origin/main` — reverting the fix commit reintroduces the blank feed.
- Feature check without logging in: fetch the page, take `/_next/static/chunks/app/page-*.js`, and
  grep for the feature strings (e.g. `Replay`, `Next clip`); the strings being present in the served
  bundle plus a green suite at that SHA is the evidence. The site itself is PIN-gated — never type
  the PIN into chat, a prompt file or argv; unlocking the live UI in the headless browser is the
  sanctioned audit path (see below).
- `C:/hermes/calcpad/verify-live.py <base-url> <pin>` is the re-runnable post-deploy audit script (unlock,
  no-host scan, tabs, per-tab views, paging, thumb bytes/type, ranged stream, shell). Do not pass the old
  default or hand-type the live PIN on argv — have the script read the owner-only PIN file in-process.
  Run it after every deploy and report its `RESULT` line: an API-level PASS plus a DOM probe of the control
  you changed is the evidence bar — a screenshot alone proves neither.

### Rotating `VAULT_PIN` and live unlock checks

- `lib/auth.ts` still falls back to `process.env.VAULT_PIN || "9645"`; an unset Production value keeps the
  old public default alive. Rotate by overwriting the Vercel env var, never by editing code.
- Generate the new PIN in-process (`secrets.randbelow`, 4–8 digits, no leading zero, not `9645` or any
  prior PIN) and write it ONLY to the owner-designated file (last rotation:
  `C:\Users\skyla\Desktop\CALCPAD-NEW-PIN.txt`). Never print it, pass it via `--value`/argv, or put it in
  chat, git, logs or a report; read it from the file inside scripts and sanitize CLI output with
  `sed "s/$PIN/<PIN>/g"`.
- Set it with `printf '%s' "$PIN" | npx.cmd --no-install vercel env add VAULT_PIN --environment production --force`
  from the linked repo. Agent-safe flags differ: `vercel env add` reads the value from stdin, while
  `vercel env remove` refuses `--yes` and needs `--confirm-name VAULT_PIN` (`-e production` scopes it).
  `--force` overwrote the old variable and converted it from Config to Secret, Production-only — confirm
  with `vercel env ls --environment production` (the positional environment arg is deprecated).
- Redeploy from a clean worktree at `origin/main` after the env change (env changes do not affect existing
  deployments); copy `.vercel/project.json` first as above.
- Verify live against `https://calcpad-mu.vercel.app`: the auth route on current main is `POST /api/c/eval`
  with `{"pin":"..."}` (`postUnlock` in `lib/auth-routes.ts`). Expected: old PIN → 401; five wrong tries →
  401 each, the sixth wrong attempt sets a 1 s client lock and the next immediate try → 429 + `Retry-After`;
  after sleeping `Retry-After` + margin, new PIN → 200 with `Set-Cookie: __Host-cpad=...` on HTTPS; an
  authenticated `GET /api/c/cfg` or `/api/c/list` → 200. Print statuses only.
- **Verify unlock on `https://calcpad-mu.vercel.app` only, never on a direct
  `calcpad-<id>-sassy-closet.vercel.app` deployment URL.** Direct deployment URLs behind Vercel
  Authentication answer HTTP 401 with `{"error":{"code":"401","message":"Protected deployment"}}`,
  which a status-only loop mistakes for a wrong PIN. Confirm the alias points at the new dpl first with
  `vercel inspect calcpad-mu.vercel.app`.
- **Cancelling a rotation / restoring the original PIN:** `vercel env add VAULT_PIN --environment production
  --force` overwrites the Secret in place and Vercel cannot return the old value (`env pull` writes
  `[SENSITIVE]`; the API `decrypt=true` returns an empty value for `sensitive`). Recover the owner's
  original value from an earlier production env-pull dump created while it was still Config
  (`C:/hermes/calcpad/repo/tmp/vercel-prod.env` or `C:/hermes/calcpad/tmp/envpull/.env.prod`) or the
  documented default, overwrite Production with it the same way, redeploy from clean `origin/main`, then
  verify original PIN → 200 + Set-Cookie and the rotated PIN → 401. Delete the owner-only Desktop PIN
  file, remove the temporary worktree, and never echo either PIN in the reply.
- **The throttle state is persisted in R2 `_meta/auth-guard.json` (`{v,b,r}`), and prior audits can leave
  the shared bucket poisoned.** Policies: client `free:5` / global `free:30`, base 1 s doubling to
  15 min / 5 min; client memory 24 h, global 1 h. A success clears only the caller's client bucket,
  decrements the shared bucket by 1, and leaves a future lock set. So a first wrong try that answers 429
  with a long `Retry-After` is stale fails from an earlier pentest, not your test: inspect `b` with the R2
  credentials in `C:/hermes/calcpad/.env.r2` (`@aws-sdk/client-s3` is in the repo `node_modules`), delete
  only `b.g` via PutObject with IfMatch (preserve `r` revocations and decoy buckets), then run the sequence
  once from a clean client bucket. Leaving `g` at high `f` locks Boss's own unlock out for minutes after
  every success.

## Live end-to-end audit of the deployed site (the sanctioned PIN route)

Route-by-route contracts and the expected numbers (item limit clamp, `206`/`304` shapes, which routes
are POST/DELETE-only) are in `references/live-audit-contracts.md`. Some older probes there and below
(`/api/items`, `/api/models`, `/api/auth/unlock`) 404 on current main — it serves `/api/c/*` plus a
catch-all; read the real path from `git show origin/main:app/api/...` before relying on an old one.

For a functional audit rather than a fix, drive the real UI in the headless browser: `new_tab` the live
URL, set the phone metrics, click the digit buttons by their `aria-label` in the order read in-process
from the owner-only Desktop PIN file when one exists (an active rotation writes
`C:\Users\skyla\Desktop\CALCPAD-NEW-PIN.txt`), then `equals`, and read
`document.documentElement.dataset.screen === 'vault'`. If no Desktop PIN file exists, Production is on
Boss's original PIN (the repo's documented default only if it was never changed); check which state you
are in rather than assuming, and ask Boss if the value is unknown. The live PIN never goes into chat, a
prompt, a skill, git or a command line.

Probe each control with DOM/network evidence, not a screenshot:

- Relock/wipe: the installed handler returns early unless `document.visibilityState === 'hidden'`, so a
  dispatched event on its own proves nothing. Override the getter, dispatch, then restore:
  `Object.defineProperty(document,'visibilityState',{configurable:true,get:()=>'hidden'});
  document.dispatchEvent(new Event('visibilitychange'))` … `delete document.visibilityState` (add
  `window.dispatchEvent(new Event('blur'))` for the blur path). Assert `data-screen == 'calc'`,
  `#vault-root` gone, `0` `<img>`, `0` `<video src>`, an empty `document.cookie`, and `/api/items` → 401.
  Opening a second tab or `Page.setWebLifecycleState` does NOT produce a hidden tab in this harness.
- Own-origin / no bucket leak: scan `src|poster|srcset|href|style` over `#vault-root` plus
  `performance.getEntriesByType('resource')` for foreign hosts, and regex `https?://` over the raw text
  of `/api/items`, `/api/models`, `/api/collections` — a payload that names the bucket is a leak even
  when the DOM looks clean.
- Media routes: `fetch(thumbUrl, {cache:'no-store'})` → expect `200 image/webp` with
  `cache-control: private, no-cache` and an ETag, then re-fetch with `if-none-match` → `304`;
  `/api/media/<id>/stream` with `Range: bytes=0-1023` → `206 video/mp4`, `location: null`,
  `redirected:false`, and `?format=json` → a relative `/api/media/...` URL.
- Player: control bar buttons are the state — `role=slider` (aria-valuenow) for scrub, ±10 s buttons,
  `Lock controls`/`Unlock controls`, and a touch swipe via `cdp('Input.dispatchTouchEvent')` to prove
  prev/next. Resume is proven by the video starting at the last stored position, not by the banner text.
- Error states: `cdp('Network.emulateNetworkConditions', offline=True)` + a tab switch must show the
  offline copy with a Retry button; `cdp('Network.clearBrowserCookies')` + any fetch must relock to the
  calculator on the 401.
- Writes on prod are allowed only for a throwaway probe (a collection named for the audit), and you
  delete it in the same session and then prove it: `GET /api/collections` → `{"ok":true,"collections":[]}`.
- **Hub controls and feed controls are two different surfaces.** The hub (`data-testid="model-hub"`) has
  one chip row `[aria-label="Sort models"]` (Quality / Most media / A-Z / Recently updated) over model
  cards. The All / Videos / Photos tabs, the feed sort and per-tab paging live *inside an open model's
  feed* — open one with `Open <name> model`, then read `data-testid="model-feed"` and its
  `model-feed-controls`. Prove tabs by content (Videos ⇒ every card starts `VIDEO`, Photos ⇒ `PHOTO` —
  the category answers `category=video|photo`) plus the request each fires
  (`view=videos|photos&category=…&model=<name>&page=N&limit=24&sort=…`), and assert a tab switch returns
  to page 1. Prove paging by walking `aria-label="Load more model items"` to the tab's own badge count:
  24 → 48 → 72 … with unique `data-id`s until the button disappears at `total`.
- The feed sort is a native `<select>`: set it with
  `Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype,'value').set.call(sel,v)` then
  `dispatchEvent(new Event('change',{bubbles:true}))`. Assigning `sel.value` alone leaves React's state
  unchanged, so the order never moves and the control looks broken.
- **Pins are browser-local, not server state.** The hub stores them in `localStorage`
  (`calcpad.modelHub.pins.v1` as `{version:1,pinned:[names]}`) and `/api/models` answers `pinned: false`
  on every row regardless, so an API-based pin probe manufactures a false failure. Persistence =
  pin → `location.reload()` → relock/unlock → that model first with the `PINNED` badge and the header
  reading `N pinned`. Unpin when finished — it is a write into the user's own browser.
- **Judge horizontal overflow on the document, never on a strip.** The category nav and the sort chip rows
  are `overflow-x-auto` scrollers whose own `scrollWidth > clientWidth` by design. The assertion is
  `document.documentElement.scrollWidth === innerWidth` on each tab (and per feed page); a strip's
  internal width is not a defect.
- **Player bar states decide what a tap means.** The control container is `pointer-events:none` with the
  inner wrapper at `opacity:0` until a tap on the video reveals it, so hit-testing the bar while hidden
  returns `VIDEO` for every button and the whole control row looks dead. Tap the video once, then confirm
  `elementFromPoint` at each centre resolves to that button. `preload="none"` also means `readyState 0`,
  `duration null` and no `/stream` request until playback starts — that is not a broken video; start it
  and expect `readyState 4`. The bar carries both `Lock controls` (padlock, hides the bar) and a red
  `Lock` (`textContent === 'Lock'` plus `bg-rose`) that **locks the vault** — an exploratory tap there ends
  the session mid-audit, so read `data-screen` after every tap in the player.
- If the harness tab dies mid-audit (`page_info` shows `about:blank`), that is not a site regression: the
  `cpad` cookie is a session cookie, so a fresh browser starts locked. Re-apply the metrics, unlock again,
  and re-run any probe whose result you had not finished reading.

## Verifying a PR against real production data (works without the PIN)

- `vercel env pull --environment production` returns the R2/session secrets as `[SENSITIVE]`, so that route
dies. Use the real R2 keys from `C:/hermes/calcpad/.env.r2` plus a **locally generated**
`VAULT_SESSION_SECRET`/`VAULT_API_TOKEN` in a per-worktree `.env.verify` (gitignore is not enough — check
`git status` and delete it when done). `next start` then reads the live bucket and `_meta/vault.json`.
- Mint the `cpad` cookie yourself (HMAC-SHA256 over base64url `{iat,exp,n}`) with that local secret, so the
production PIN is never typed. This is the only honest way to verify a *fix* before deploy.
- After deploy, re-run the same checks over HTTPS on `calcpad-mu.vercel.app` using the real PIN from
`repo/.env.example` (live unlock 200). `vercel inspect <dpl> --json` shows `readyState`; `aliases` may be
empty even when the production URL moved.

## Merge mechanics that bite

- **Prove reachability before merging a "payload leaks a stored URL" fix.** Every read is whitelisted:
  `parseEntry` in `lib/model-index-store.ts` rebuilds model-index rows field by field and `ITEM_FIELDS`
  in `lib/store.ts` does the same for items, so a stored `thumbUrl` / `coverThumbUrl` cannot survive to a
  response even where a route spreads `...entry`. Before believing the leak: read the whitelist at
  `git show origin/main:lib/<layer>`, search `tests/` for an existing guard on that field, and compare the
  PR body's claims to `git diff origin/main...<sha>` — a body naming symbols or fixtures that are not in
  the diff was written against an older base, and the reviewers return CHANGES on the body alone. Closing
  such a PR as redundant with that evidence is the correct outcome; name the layer that made it
  unreachable so the next session does not reopen it.

- **A head SHA must be checked for ancestry before it is trusted.** A branch "rebased" onto the base it
  was created from (not onto current `origin/main`) has a merge base older than the PRs merged since, and
  its diff vs main reads as a revert of them. Test before gating: `git merge-base --is-ancestor origin/main <sha>`
  must be true, and `git merge-tree --write-tree --name-only origin/main <sha>` must exit 0. GitHub's
  `mergeable` field says `UNKNOWN` while it recomputes and does not catch this.
- **`--force-with-lease` rejections mean a sibling session is live on that branch**, not that your lease
  value was wrong. Re-fetch, read the new commits, and decide whether your change is still needed before
  retrying; three rejections in ten minutes means the other session owns the PR.
- Opening/closing overlapping PRs is how two sessions duplicate a milestone: check `gh pr list --state all`
  and the day's closed PRs before building, not just `--state open`.
- **A closed PR is not evidence its work is missing.** A squash-merge leaves the branch head un-merged, so
  `git merge-base --is-ancestor origin/main <head>` says `no` even when the content shipped under another
  PR's merge commit. Prove a "missing" control on the *live site* first, then find the merge that carries
  it (`git log --oneline origin/main --grep=<feature wording>`); report that merge, not the closed PR.
- **Verify relayed repo-state claims before repeating them.** A note saying "main has no <feature>" or "no
  open PRs" is a snapshot from when it was written — a sibling lane opens drafts minutes after a merge.
  `gh pr list --state open` yourself before echoing the claim, and report the discrepancies by number and
  owner instead of repeating a stale all-clear.
- **Re-read `gh pr list --state open` immediately before deciding to open a fix PR.** A sibling can open the
  exact fix mid-audit (open a draft, status `CONFLICTING` against a main that moved). If one already
  covers the gap, report it and name its owner instead of landing a duplicate — a second PR for the same
  control is the failure the no-overlap rule exists for.
- **A takeover target can land under a different PR and close while you rebase it.** A delegated
  "finish and merge #N" is not a lock: the other lane may merge the same feature as a new PR, close #N and
  move main twice more within the hour, so the merged tree carries none of the review fixes. Recovery, in
  this order: `git log --oneline -3 origin/main` + `gh pr list --state all --limit 5` to see what really
  landed; `git diff <your-branch-tip> <merge-commit>` to confirm the trees are identical (a single-commit
  squash should be byte-identical) before assuming your work is gone; then `git worktree add … -b
  hermes/<fix-slug> <merge-sha>` and `git cherry-pick <your fix commit>` — the fix commit applies clean on
  top because the parent trees match. Ship that as a **small follow-up PR whose body opens with "the
  feature is already merged as #M; this PR is only the still-missing review fixes"**, never as a reopen or
  a second feature PR, and re-run the full gates on the new head because the SHA changed.
- **`gh pr view --json headRefOid` can lag the remote branch.** After a sibling force-push or a close, the
  PR's recorded head and `git ls-remote origin refs/heads/<branch>` disagree; and a PR closed by another
  lane keeps its old head forever. Trust `ls-remote` / `gh api repos/<owner>/<repo>/pulls/N --jq .state,.head.sha`
  for live state, and read `state` before any merge call so a `closed` answer is reported as "landed as X",
  not as a failed merge.

- PRs opened here are **drafts**: `gh pr merge` fails with `Pull Request is still a draft` until `gh pr ready N`.
- **A closed PR whose branch was force-pushed cannot be reopened**: `gh pr reopen` / `PATCH pulls/N state=open`
  answers `state cannot be changed. The <branch> branch was force-pushed or recreated`. Recover by pushing the
  PR's recorded head SHA back first (`git push --force origin <recorded-sha>:<branch>`), reopening, then pushing
  the new head — the reopen is what needs the old SHA, so order matters. Do not conclude the PR is lost or open
  a duplicate for the same content.
- **`git commit --amend` writes only the index.** A fix edited in the worktree but never `git add`-ed stays out
  of the amended commit while the gates, which run on the working tree, still pass — the pushed head is then
  missing the fix. Stage every touched file (`git add -A <dirs>`) before amending and confirm with
  `git show HEAD:<file> | grep -n '<symbol>'`; after any amend, re-push and re-run tsc, because the earlier
  green run described the worktree, not the commit.
- A squash-merge leaves the branch's own commits un-merged, so `git rebase origin/main` replays stale commits
and hits add/add conflicts (seen on collections). Fix: `git checkout -B <branch> origin/main` then
`git cherry-pick <ui commits>`; both squash-merged and cherry-picked branches are then force-pushed
(`--force-with-lease`) before `gh pr ready` + merge.
- Cross-PR dependencies are real: #39's playlist rows call `/api/items?ids=`, which only exists in #38. Merge
the dependency first, rebase the other onto the new `main`, re-run all gates, then merge.

## Headless browser checks

- **Run an audit in its own named browser session.** Another thread shares the default session and its tab
  switching lands yours on `about:blank` mid-probe; `browser_exec(session="<name>")` keeps the page alive for
  the whole audit. If it still dies, that is a lost cookie, not a site regression — re-unlock and re-run the
  unfinished probe.
- **A large clip that will not reach `readyState 4` in the harness is unverified, not broken.** With a
  multi-MB `/stream` buffering through the harness, `Runtime.evaluate` starts timing out at its ~5 s budget;
  do not retry in a loop. Prove what is provable — `/stream` with `Range: bytes=0-1023` → `206 video/mp4` with
  `accept-ranges`, the control set present with the right aria labels, the `Seek` slider's `aria-valuetext`
  carrying the real duration — and report playback as unverified rather than as a defect or as working.
- Chromium throttles media in an unfocused tab: images stay `complete=false` and `<video>` sits at
`readyState 0`. Call `cdp('Page.bringToFront')` (plus `Emulation.setFocusEmulationEnabled`) before judging
playback, and start it with a real Space keydown or the Play button — a JS `video.play()` alone can be
swallowed.
- Phone layout: `cdp('Emulation.setDeviceMetricsOverride', width=390, height=844, deviceScaleFactor=3, mobile=True)`.
Collections delete is a two-step confirm (`Delete X?` → `Yes`).
- **The calculator facade is the PIN pad.** Read the live PIN in-process from the owner-only Desktop
  file when one exists (otherwise Boss's original PIN), click its digit buttons by `aria-label` then
  `equals` to unlock, and check `document.body.innerText` for `LIBRARY` afterwards. `repo/.env.example`
  only documents the public default and is not proof of the live value.
- **A session cookie alone does not unlock the UI.** Obtain the session from the API (`POST /api/c/eval`
  `{"pin":"<live PIN>"}` → `Set-Cookie`; the name is `__Host-cpad` under HTTPS, `cpad` otherwise) and
  inject it with the matching name,
  `cdp('Network.setCookie', name='__Host-cpad', value=tok, url='https://calcpad-mu.vercel.app/', httpOnly=True, secure=True, sameSite='Lax')`
  — the `url=` form stores a cookie where `domain=` silently stores nothing, and a non-numeric `expires`
  fails with `Failed to deserialize params.expires - double value expected`; confirm with
  `cdp('Network.getCookies', urls=[…])`. The app then still starts on the calculator, so run the live
  PIN digit sequence to set its unlocked state before probing; with a cookie and no-digit load the page
  makes zero `/api/` calls and looks like a broken build.
- **Run a multi-step UI audit inside ONE `browser_exec` call.** Each call can take focus, and the privacy
  lock fires on `window blur` as well as `visibilitychange`, so an unlock performed in one call is wiped
  by the next: a control that "vanished" between calls is the lock, not a regression. Unlock → open the
  surface → measure in a single script, and treat any step that needs a second call as a fresh lock.
- **A tab switch cannot be faked with a new target or `Page.setWebLifecycleState`** — `visibilityState`
  stays `visible`, so the privacy handler never fires. Override the getter on that page and dispatch
  `visibilitychange` instead; the exact recipe and the assertions that prove a wipe are in the live-audit
  section below.
- Judge a scrubber by `aria-valuetext`, not by `video.currentTime`: the video keeps playing between the tap
  and the read, so the seconds drift away from the position you asked for. `±10 s` taps and button taps land
  correctly with `Input.dispatchMouseEvent` (press+release at the element's centre); CDP touch coordinates
  need the device-metrics viewport and are the least reliable probe for a fine-grained slider.
- **The `js()` helper has a ~5 s IPC response timeout and top-level `await` is rejected.** One `fetch`
  per call (`.then(...)` chain, no `await`): five endpoint probes in one expression time out and the
  whole call dies. Probe `/api/storage` on its own — it can take seconds on a cold instance.
- **React controlled inputs ignore `el.value = …` + `dispatchEvent(new Event('input'))`.** Use
  `fill_input(selector, text)` for the search box and the collection name field, or the app keeps its
  old state and the test silently proves nothing (a hub search looked broken this way).
- Guard DOM probes against SVG: `el.className` on an `<svg>` is an `SVGAnimatedString`, so
  `className.slice(…)` throws and kills the evaluation — use `typeof el.className === 'string' ? … : el.className.baseVal`.
- Layout numbers to assert: `document.documentElement.scrollWidth === innerWidth` at 390 px, header
  action buttons and the player controls ≥44 px tall, bottom Lock FAB 64×64; the five rating stars are
  28×44 by design (all five fit one card row) and are not a tap-target defect.
- **A surface that grows its own bottom bar must suppress the floating Lock, not share the corner.**
  Measure both rects and assert they do not intersect (`fab.right < bar.left || fab.top > bar.bottom`):
  the FAB is `fixed` bottom-right 64×64 and a 44 px control bar is the same height band, so it lands on
  the bar's rightmost control (the feed sort) and a screenshot-level glance misses it because the card
  behind is what draws the eye. The right fix is conditional rendering on that surface (`!feedOpen && …`)
  with a test that pins both halves; moving the FAB up just shifts the overlap onto the last card row.

## Traps seen

- **A sibling Hermes subagent may work the same PR and the same worktree.** It commits (`git log` shows a
  message you did not write), pushes, marks the PR ready and can even merge it mid-gate. Before acting on a
  worktree, check `git log -3` and `git rev-parse HEAD` against what you last saw. Never force-push a branch
  that has moved under you: adopt the pushed head (`git reset --hard <origin/head>`) and append a new commit,
  so history stays add-only. `gh pr merge` answers `already merged` when a sibling won — read
  `gh pr view --json state,mergeCommit` and report that SHA instead of assuming failure. It can also delete
  the untracked secrets file (`.env.verify*`) from the worktree; rebuild it from `C:/hermes/calcpad/.env.r2`
  plus a fresh `VAULT_SESSION_SECRET` and unlock with the PIN route rather than minting a cookie.
- **Changing a helper's signature is a whole-tree edit.** Grep `tests/` for the symbol before widening or
  removing a parameter: test files hand-roll the call (`thumbSrc(item, true, HOST)`) and fail tsc on shards
  you did not run. Removing a prop that came from a payload field also means removing the payload interface
  field, the `useState` + setter, the JSX prop, every test that passes it, and the doc comments left above the
  next field — call args alone pass tsc and come back as "dead prop / orphaned comment" in review.
- **Never sweep call sites with a multi-argument regex.** `re.sub(r'\b(f)\(([^()]*?), ([^(),]*?), ([^()]*?)\)', …)`
  matches commas inside object arguments and silently drops the wrong argument across hundreds of lines. Do
  exact-string replacements with an asserted occurrence count (`assert s.count(old) == 1`) and revert a bad
  sweep with `git checkout -- <file>` rather than patching the damage.
- **A strip that the API path cannot reach has to be unit-tested at the boundary.** When a read layer
  whitelists fields or a freshness rule rebuilds the stored document, an API-level "no leak" test passes
  without ever touching the guard. Export the boundary helper, unit-test it directly (and check the stored row
  is not mutated), then prove RED by deleting the strip lines and watching only that test fail.
- Hermes secret-masking rewrites a cookie literal built from a variable into `***` when the text
  passes through a heredoc or a tool echo. Re-read the file with `python -c "print(repr(open(p).read()))"`
  after any bulk edit of a test that builds a cookie, and fix the line with a targeted patch.
- **A query-param base string cannot also carry `page`/`limit`.** `URLSearchParams.get()` returns the FIRST
  value, so a shared `const base = "model=X&page=1&limit=24"` plus a per-call `&limit=10` silently tests
  page size 24 — the assertion then measures the wrong page. Keep the base to the filters only and put
  `page`/`limit` on each call. Two related server facts when writing these route tests: `limit` is clamped
  to `MIN_ITEM_LIMIT` 10 / `MAX_ITEM_LIMIT` 100, and the response `counts` describe the rows the current
  `view`/`category` matched (a videos-only request answers `{video:12, photo:0}`), not the model's totals.
- **Reading the DOM immediately after a modal closes races the re-render.** A probe fired right after
  `Back`/`Close` can report the FAB "missing" or `0` images while the grid is still re-mounting, which reads
  as a regression. Re-query once after a short wait (or wait for the expected test id) before believing a
  negative result.
- `cookie` name for the session is `cpad` when cookie security is off and `__Host-cpad` on HTTPS/Vercel
  (`sessionCookieName()` in `lib/auth.ts`), not `calcpad_session`.
- The collections/playlists document is `_meta/collections.json` (KV `calcpad:collections`, file
  fallback `COLLECTIONS_DATA_FILE`); it is deliberately separate from `_meta/vault.json`.

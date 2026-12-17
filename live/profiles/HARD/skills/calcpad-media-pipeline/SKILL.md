---
name: calcpad-media-pipeline
description: "CalcPad workspace: R2 creds, media ingest, tooling state."
version: 1.3.0
author: Hermes Agent
license: MIT
platforms: [windows]
metadata:
  hermes:
    tags: [calcpad, r2, cloudflare, media, ingest]
    category: productivity
    related_skills: [computer-use]
---

# CalcPad media pipeline (workspace + R2)

## When to Use

Any task touching Boss's private CalcPad media vault: provisioning or rotating
R2 credentials, uploading/downloading media, the `/api/ingest` flow, or checking
the workspace's tooling state. Not for general S3 work.

## Workspace

- `C:\hermes\calcpad` — root; `tmp\` for yt-dlp downloads and ffmpeg work
- `C:\hermes\calcpad\.env.r2` — R2 credentials (never echoed, never pasted into chat)
- `C:\hermes\calcpad\STATUS.md` — tooling state; update it after changing tooling
- Obsidian vault `C:\Users\skyla\Documents\HermesVault`: the CalcPad project
  note is `02-PROJECTS/calcpad.md` and the filter backlog is
  `03-NOTES/calcpad-filters-and-sorting.md`. These carry the corpus totals,
  the measured limits and the decisions — update them in place when any of that
  changes (see the `obsidian` skill's "Keep a note true" rule).
- **A request for ideas is two deliverables: the list in the reply AND the
  backlog written down.** "List all the filters that would make the app
  better" means enumerate broadly in chat, then persist the same backlog to
  `03-NOTES/calcpad-filters-and-sorting.md` so the next session inherits it
  instead of re-deriving it. Mark a proposal as a proposal, not as shipped
  behaviour, and check the repo before proposing something that already
  exists.

`.env.r2` keys: `R2_ACCOUNT_ID`, `R2_BUCKET_NAME`, `R2_ACCESS_KEY_ID`,
`R2_SECRET_ACCESS_KEY`, plus `R2_ENDPOINT` and `R2_API_TOKEN`.

## Provisioning an R2 API token (S3 keys)

The R2 token page at `https://dash.cloudflare.com/<account>/r2/api-tokens`
offers **Account API token** and **User API token**. Either produces the pair
CalcPad needs; choose the account-level one for a service that must outlive a
person leaving the org.

1. Create the token with permission **Object Read & Write**, scoped to the
   single bucket (`Apply to specific buckets only` → pick the bucket from the
   suggestion list; the form refuses to submit until a bucket tag exists).
2. The success page is the only time the values exist: it carries *Token
   value* (Cloudflare API token), *Access Key ID* (32 chars), *Secret Access
   Key* (64 chars) and the `https://<account>.r2.cloudflarestorage.com`
   endpoint. Read them once, straight into `.env.r2`.
3. Never print them — extract with a script, print only key names and value
   lengths, delete the scratch dump, close the tab afterwards. Recipe: load the
   computer-use skill's chromium-uia-page-driving reference.

Driving that page needs the user's signed-in browser and there is no CDP
endpoint on it: use `computer_use` + UIA, not vision-estimated pixels.

## Verify the keys before reporting success

Run `scripts/r2_s3_probe.py` (stdlib only, no boto3). It signs a
`ListObjectsV2` with SigV4 against region `auto` and prints the HTTP status and
bucket name. HTTP 200 with the right `<Name>` is proof the pair works; an
`HTTPError 403` means the key/secret pair or the bucket scope is wrong. Do not
claim credentials work from a successful file write alone.

## Repo
- `C:\hermes\calcpad\repo` — private clone of `SkyLanter/calcpad` (Next.js app:
  `app/`, `components/`, `lib/`, `tests/`; vitest). Clone with
  `gh repo clone SkyLanter/calcpad repo` from `C:\hermes\calcpad`. Report the
  clone as the full 40-char `git rev-parse HEAD` plus the branch.
- Never code or commit in `repo` itself. Other agents use the same clone and
  `git checkout` it mid-run, which deletes your branch's tracked files out from
  under you. One worktree per PR:
  `git -C repo worktree add ../wt-<slug> -b hermes/<slug> origin/main`.
  Check `git rev-parse --abbrev-ref HEAD` before every commit and push.
- **Sibling Hermes sessions run this same queue in parallel.** Several sessions
  can be working CalcPad at once, each in its own worktree but sometimes in the
  SAME one (`wt-p0`). Before writing in a worktree, confirm it is yours:
  `git -C <worktree> status --short` must be empty, and re-check it before
  committing. If files you did not touch are dirty, another session is live
  there — commit ONLY your own paths (`git add <path> <path>`, never `-A`) and
  leave the rest of the working tree alone. Never `git checkout`/`reset --hard`
  a worktree you did not create: it destroys the other session's uncommitted
  work. If a writer is mid-flight, wait for it rather than fighting it.
- **Before coding a "next feature" track, prove it is not already on main.** A job post is written from someone's older view of the repo, so the feature it asks for may already be shipped: `git -C <worktree> ls components lib tests | grep -i <topic>` and `git log --oneline -3 -- <file>` on a fresh `origin/main` worktree settle it in seconds. The one-handed mobile player, for example, already lives in `components/Player.tsx`, `Lightbox.tsx`, `SwipeArea.tsx`, `Scrubber.tsx`, `lib/history.ts` and `lib/watch-progress.ts`, with `tests/onehand-player*.test.tsx` and `tests/swipe-player.test.tsx` green — and unmerged branches named after that work (`hermes/b-onehand-player`, `hermes/m4-onehand-player`) sit BEHIND main, so they are stale leftovers, not a plan. Answer with the evidence (files, tests, live behaviour) instead of writing a duplicate PR; a second implementation of shipped code is churn the job forbids.
- **Check for in-flight app work before implementing an app-side feature.**
  The repo often carries a sibling session's branch with uncommitted changes
  and several draft PRs, and the schema/UI you were asked to add may already
  be on that branch. Read `git branch -a`, `git worktree list`, `git status`
  and `gh pr list` first; deliver the data side of a request and leave the
  repo to whoever owns the branch. An uncommitted tree is someone else's
  in-flight work — touching it is the fastest way to destroy a session's
  output.
- **When the biggest gap lives in a file an open PR owns, ship the best gap OUTSIDE it and name the
  blocked one.** A job that says "fix the #1 gap, zero file overlap with PR #N" is asking for both;
  report the measured #1 with its numbers, take the next-best real defect in a file nobody else has,
  and list the blocked one as a follow-up naming the file that owns it. Do not edit the shared file
  quietly and do not ship nothing while waiting.
- **Before calling live behaviour a bug, check that a test does not encode it as intent.** The
  lightbox fades its bar after `CONTROLS_HIDE_MS` and keeps the resume pill up on purpose
  (`tests/onehand-player*.test.tsx` assert exactly that), and the vault grid is one column below the
  `sm` breakpoint by design-of-record. A "fix" that contradicts a green test is a product call for
  Boss, not a bug fix — grep the tests for the behaviour before writing the patch.
- **A sibling merge can strand your commit on a stale base.** When another
  session merges a PR it may also rebase branches, so the parent of your
  commit moves under you and your commit ends up carrying a REVERT of a value
  that the merged PR had just set (a storage cap, a constant, a schema field).
  Before pushing, diff your branch against the CURRENT origin/main and confirm
  it touches only the files you meant to change. If the base moved, do not push
  the stranded branch: rebuild it — cherry-pick only the files you own onto a
  fresh branch off origin/main (`git cherry-pick -n <your-sha>`, then restore
  the paths you did not touch), re-run the checks, and push the rebuilt branch.
  Pushing the stranded one reverts someone else's merged fix.
- **Cherry-picking a stale branch's feature onto a moved main: keep main as the base, port the
  branch's API surface.** When the branch was written against an older main, `git checkout --theirs`
  on a conflicted component silently drops whatever main gained in it (a signed-thumb resolver,
  `loading="lazy"`/`decoding="async"`, a fallback chain), and `--ours` drops the feature. Do it in
  two moves: keep main's file as the base, add the API the branch's callers expect (handle methods,
  exported types, new props), then diff the branch's version for behaviour it added and re-add that
  explicitly. Chase it with the test suite — the failures name exactly which main behaviour you
  dropped.
- **Two test files can encode contradictory contracts after such a merge — that is a product call,
  not a bug to fix silently.** When main's test demands "a ±10 s tap before metadata reports the
  pending target" and the branch's demands "nothing is reported before metadata", pick the one that
  matches Boss's stated rule, rewrite the other test, and put the choice in the report as a question.
  Never let the merge's outcome decide it by whichever side you resolved first.
- **Rebase onto a moved base with `--onto`, never plain `git rebase origin/main`.**
  When your PR's dependency merges while you are still based on its branch, the
  plain form replays the dependency's already-merged commits and conflicts on
  every file both branches touched. `git rebase --onto origin/main <old-base-tip>
  <branch>` replays only YOUR commits. Re-run tsc/tests/build afterwards — the
  new base may carry review fixes that overlap your change.
- **Prove a merge contains your work by CONTENT, not ancestry.** A squash merge
  replaces the SHAs, so `git merge-base --is-ancestor <your-tip> origin/main`
  returns FALSE even when every line of your change is in. Check the content:
  `git show origin/main:<file> | grep <your-constant>`, and confirm the PR reads
  MERGED via `gh pr view <n> --json state,mergeCommit`.
- `state.db` (table `sessions`) shows the other live sessions and their
  session keys; `messages` shows what each one is doing. Use it to find out who
  owns a branch before you touch it.
- **A live agent is a process, not just a dirty worktree.** When a job turns up
  mid-flight (a dev server on a scratch port, a worktree cut seconds ago, a
  queue task you did not write), enumerate `claude.exe` / `python.exe` command
  lines with their parent PIDs before starting anything: whoever owns that
  lane is already doing the work, and a second session does not speed it up,
  it collides with it. Take the lane nobody is on, say which, and record it in
  the branch-ownership note. Killing a worker means killing its children too —
  commands in `references/review-and-rolling-loop.md` §7.
- **The same job can be delivered TWICE, into two different Slack threads.** Do
  not open a second lane on the second delivery: read the `sessions` table
  (`last_activity_at`, `last_activity_description`, `title`) and the FIRST
  `user` message of each recent session; when an earlier session holds the same
  job text and is still active, it owns the job — verify its worktrees/PRs
  read-only and report the state instead. Two PRs for one feature is exactly
  the duplicate the job forbids. Take the lane over only after it has gone
  quiet for ~20 min with no new commit.
- **Two sessions implementing one handover spawn duplicate CRON jobs.** Before
  creating a handover or regime-switch job, read `C:/hermes/home/cron/jobs.json`
  and leave exactly one ENABLED entry per handover (a second, disabled twin is
  leftover, not a plan). The file is `{"jobs": [...]}` — index it as a store,
  never as a bare list. Also PAUSE any job whose prompt pins a SHA that has since
  been superseded — a gate job pinned to a dead tip would merge or deploy the
  pre-cleanup work. A job whose prompt names the PR's BASE, rather than a tip,
  needs the opposite fix: amend it with a pre-review update step so the verdict
  lands on a tip that already contains the newer main (§7, "Amending a gate job").
- A fresh worktree has no `node_modules`. Do not `npm ci` per worktree (438 MB, minutes): junction
  the shared clone's tree instead — `MSYS_NO_PATHCONV=1 cmd /c mklink /J node_modules
  'C:\hermes\calcpad\repo\node_modules'` from inside the worktree. The bare `cmd //c "mklink /J …"`
  form silently does nothing on some calls; the `MSYS_NO_PATHCONV=1` form prints
  `Junction created` and is the one to use. Then run the tools through node directly, because
  `npx`/`npm` are not reliably on PATH here: `node node_modules/typescript/bin/tsc --noEmit`,
  `node node_modules/vitest/vitest.mjs run`, `node node_modules/next/dist/bin/next build`.
- **A PR that needs a NEW dependency: install it in the shared clone, then copy the manifests.**
  `npm install` inside a worktree dies in the postinstall phase (esbuild's `install.js`) with
  `'node' is not recognized as an internal or external command`, because npm spawns scripts through
  `cmd.exe`, which does not see the MSYS `PATH` — prefixing `PATH` in bash does not help either. Run
  `npm.cmd install --no-audit --no-fund --ignore-scripts <pkg>@<ver>` in `C:\hermes\calcpad\repo` (its
  tree is already installed, so skipping scripts is safe), then copy `package.json` and
  `package-lock.json` into the worktree: the lockfile is what Vercel's `npm ci` reads, so a
  `--no-save` install ships a build that cannot resolve the import. Say in the PR body that the install
  touched the shared tree. Re-junctioning a worktree also needs its `node_modules` removed first — a
  failed `npm ci` leaves a real directory and `mklink` then answers `Cannot create a file when that
  file already exists`. When the `cmd //c` forms misbehave (they can open an interactive cmd instead
  of running the command), drive them from Python:
  `subprocess.run(["cmd", "/c", "rmdir", "/s", "/q", nm])` then `["cmd", "/c", "mklink", "/J", nm,
  shared]` — that pair printed `Junction created` every time.
- **WindowsApps binaries cannot be spawned by a Python child.** Same denial as ffmpeg, and it bites
  `git` too: `shutil.which('git')` resolves into `Program Files\WindowsApps\…` and `subprocess` dies
  with `PermissionError: [WinError 5]`. Use `C:\hermes\home\tools\git-2.56.1+1-win32-x64\cmd\git.exe`
  (and `…\tools\node-<ver>-win32-x64\node.exe`) for anything a script spawns. When a wrapper fails
  this way, spy on `subprocess.run` to see which command actually raised before editing the wrapper.
- **Your burn-queue / driver directory is not safe just because it is outside the repo.** A sibling
  session that owns a shared scratch path will archive your task files and reset your state, and your
  driver then exits "queue empty" mid-run (the CLI child dies with it, exit code a bare 1). Keep the
  harness in your own directory — `<workspace>\burn-<agent>` with its own `tasks/`, `logs/`, `state.json`
  — and point the watchdog at that path. Two sessions burning the same quota need separate harnesses,
  separate worktrees and separate branches.
- **This repo's files are CRLF.** Script the multi-file edits in Python with
  `p.read_text(encoding="utf-8")` + `p.write_text(...)` (universal newlines
  handle both directions). Do NOT use `p.read_bytes().decode().split("\n")`
  and then assert an exact multi-line `old` string: every line keeps a
  trailing `\r`, the match fails, and the assert looks like the code changed
  underneath you. If a pattern has to be line-based, `rstrip("\r")` while
  matching and re-join with `"\r\n"`.
- Keep `.vercel` and `tmp/` in `.gitignore` (they were untracked-but-listed in
  this repo) so a `git add -A` can never publish deploy metadata or scratch files.
- Writer/reviewer loop (DeepSeek write, Opus + Neon review, merge gate) is
  `code-review-loop`. Boss's CalcPad PRs are personal-only: when a reviewer is out of quota or keeps re-opening style-only points, merge on a green
  `tsc`/tests/`npm run build` and list the open review points as follow-ups in
  the PR body. The same applies when the reviewer harness itself cannot run (an empty agy output):
  say so in the PR rather than pretending the PR was reviewed. Ping `scripts/ping_retard.py --event reply --thread-ts <ts>` after
  every shipped PR.
- **Headless Opus only writes code when it is allowed to.** Plain `claude -p` returns a plan and an
  access-request list with the tree untouched; `--permission-mode bypassPermissions` is what lets it
  edit and run `npm.cmd`/`git`. Contract and pitfalls: `delegate-clis`. Drive it as a queue
  (`burn-<agent>\tasks\NN-*.md`, one worktree per task) rather than one prompt per turn, so a run that
  hits the 5h wall can be resumed after the reset without rebuilding context.

## Vercel login (device code, survives the turn)

CalcPad runs on Vercel and talks to R2 over the S3 API, so **never** `wrangler login`
for it. Vercel is authenticated with a device code that Boss approves once:

1. The `vercel` command on PATH is a bash shim; call the real entry directly so the
   process is not tied to the calling shell:
   `cd C:/hermes/home/tools/node-<ver>-win32-x64 && node node_modules/vercel/dist/vc.js login`
   (this is the same script `vercel.cmd` runs, and it spawns
   `@vercel/vc-native-win32-x64/bin/vercel.exe`).
2. **No pty is needed for vercel** — it prints the device banner and polls on a
   plain pipe. Detach it in one call and log the output:
   `(node node_modules/vercel/dist/vc.js login > /c/hermes/calcpad/tmp/vercel-login.log 2>&1 < /dev/null &)`,
   then `sleep 12` and read the log. Only `npx wrangler login` needs the pty/PowerShell
   treatment (its `localhost:8976` listener dies with the session).
3. The log holds `Visit https://vercel.com/oauth/device?user_code=XXXX-XXXX`. Paste that
   URL and the 8-char code (dash-separated) verbatim into the reply so Boss can tap Allow
   once, and save them to `tmp/vercel-login.state` in case the turn ends.
4. Confirm it detached with `ps -W | grep -i 'vc-native\|node'` — the `vercel.exe` child
   is the proof the login is polling. Re-reading the log and seeing the same banner means
   not yet approved, not a failure; never kill or restart it.
5. Verify afterwards in a separate call: `node node_modules/vercel/dist/vc.js whoami`.

Never type a Vercel/Cloudflare password or 2FA code; hand Boss the device URL instead.

## Vercel project link + env vars

Once the login is confirmed, `repo` is linked to the team project and the R2 keys are
pushed into all three Vercel environments. Full commands, the non-TTY typing pitfall and
the secret-safe verification recipe: `references/vercel-env-vars.md`.

Always-on rules for this step:

- Every Vercel command needs `--scope sassy-closet`; the team slug is the only way to
  address the project from a CLI logged into the personal account.
- Push values straight from `.env.r2` on stdin (`printf '%s' "$(… tr -d '\r')"`), and pass
  `--sensitive` explicitly per environment — a missing/default type silently stores
  credentials as readable Config.
- Prove the push by pulling a Config-typed variable to the scratch dir, comparing it to
  `.env.r2` in Python printing only `match`/lengths, then deleting the pull. Report key
  names and types only, never values.
- `vercel link` edits `.gitignore` and creates `.env.local`; keep both local.

## Deploy + iOS IPA
- Redeploy **after the merge commit is on origin/main**, and deploy from a CLEAN checkout of it, never mid-branch. Prefer a throwaway detached worktree over resetting an existing one — sibling sessions own those worktrees and `reset --hard` destroys their uncommitted work: `git -C C:/hermes/calcpad/repo fetch origin && git -C C:/hermes/calcpad/repo worktree add C:/hermes/calcpad/wt-deploy --detach origin/main` (always `git -C <repo>`: the workspace root `C:\hermes\calcpad` is NOT a git repo and a bare `git worktree add` there dies with "not a git repository"), then `mklink /J` the `node_modules` junction and copy `repo/.vercel/project.json` in (the only file Vercel needs to resolve the project). Then `node "C:/hermes/home/tools/node-<ver>-win32-x64/node_modules/vercel/dist/vc.js" deploy --prod --yes`. Pass that path in native `C:/…` form — an MSYS `/c/…` argument reaches node as `C:\c\…` and it fails with MODULE_NOT_FOUND.
- **"Auto-deploy stalled" is a measurement, not a guess.** After a merge, compare the newest Production deployment's age against the merge time: `vercel ls calcpad --scope sassy-closet` (the first row is the newest; `--prod` is deprecated, use the plain list). This project is **not wired to push-deploy**: a merge often produces NO deployment at all, so the newest row's timestamp lands BEFORE the merge — that is not a slow deploy, it is none, and waiting longer only burns the turn. Deploy from a clean worktree at the merge SHA, then `vercel inspect calcpad-mu.vercel.app --scope sassy-closet` prints the deployment (id, `created`) the alias actually serves — that is the proof prod is current. CLI deploys here carry **no git metadata** (`meta.githubCommitSha` is null, and `gh api repos/…/deployments` lists none), so the commit tie is by timing — say that, never claim a commit match you cannot show.
- The deploy log ends with `readyState: READY` plus the alias; confirm with `curl -s -o /dev/null -w '%{http_code}' https://calcpad-mu.vercel.app` (200).
- Clean up the deploy worktree afterwards: `git worktree remove --force <dir>`. The `node_modules` junction usually refuses with "Device or resource busy" — remove the junction first, then the empty directory; a lingering empty dir is harmless.
- Prove a new API route actually shipped by curling it unauthenticated: an auth-gated route must answer **401** (`/api/storage`, `/api/items`), not 404.
- Skills/loop: `code-review-loop`.
- `build-ios-ipa.yml` runs on `push` to main touching `ios/**` and on `workflow_dispatch`. A push-triggered run means no `gh workflow run` is needed (and `gh` has no `workflow` scope anyway).
- It finishes in well under a minute on `macos-26-arm64`; artifact name is `CalcPad` and holds `CalcPad.ipa` (~85 KB). `gh run download <id> --name CalcPad -D tmp/ipa-dl`, then move to `C:\hermes\calcpad\CalcPad.ipa`.
- Verify the artifact is a real IPA, not just a green check: `unzip -l` must list `Payload/CalcPad.app/Info.plist` and the `CalcPad` binary.

## Local pipeline scripts (C:\hermes\calcpad\tools)
`lg_paths.py` (the inbox layout: one folder per source domain, model nested
inside), `lg_pipeline.py` (enumerate/download), `lg_metadata.py` (rank/views/
likes/tags sidecars), `lg_upload.py` (ffmpeg + R2 PUT + vault.json),
`lg_orchestrate.py` (runs download -> metadata -> upload for several models),
`lg_repair.py` (re-fetches files whose size does not match the source),
`lg_finish.py` (serialised metadata+upload tail for several models),
`lg_upload_queue.py` (waits on the uploader lock and runs models one at a
time), `lg_cosplaytele.py` / `_rename.py` / `_repair.py` (the WordPress
source).

**`tools/*.py` are shared state — a parallel session can rewrite them under
you.** The workspace scripts are not your scratch space: a sibling session may
replace `lg_upload.py` with a different implementation (other CLI flags, other
cap, other retention policy) while you are mid-task on it. Re-read a script
immediately before patching it, and when a patch no longer matches, re-read and
re-apply instead of forcing the stale text. Re-read the script's argument
parser before running it — a flag you remember may now be refused, and a flag
you invented may no longer exist. Deliver the data side of the job and leave the
script's policy to whoever owns the script.

### A metadata pass must survive a crash
`lg_metadata.py` fetches one `/media/<id>` per item, so a 15k-item model is a
multi-hour run. Two rules make it survivable:
- **Checkpoint partial results to disk every N items** and resume from the
  checkpoint on the next start. A run that dies at 7,000/15,000 must not throw
  away the 7,000.
- **A token mint is a network call and can fail transiently — retry it with
  backoff, never let it raise out of the run.** An exception raised from
  `fetch_token` killed a run and lost everything not yet written. The retry
  pass only covers items that came back EMPTY, not an exception that ended the
  process.

  **Sidecar schema: keep source links OUT.** The vault holds no link to any
  outside site, and the sidecars are read back into vault rows. `lg_metadata.py`
  must write only: `id`, `model`, `mediaId`, `title`, `description`, `tags`,
  `rank`, `rankMostLiked`, `rankMostViewed`, `likes`, `views`, `dislikes`,
  `ratioLikes`, `isVideo`, `durationSec`, `fileSizeBytes`, `added`, `filePath`,
  `thumbnailPath`. A `url` key in a sidecar is a LATENT leak: the uploader's
  allowlist strips it on the way in, so the vault still looks clean, and the
  link reappears the moment a row is written by another path. Keep the source
  permalink in `tmp/manifest_<model>.json`, which never enters a vault row.
  `creator` is not in the allowlist either - the model name belongs in `model`.

### Fetch the ranked top FIRST on a huge model
A 48k-item model is ~10 hours of `/media/<id>` calls at the API's measured
1.3 req/s ceiling, and every one of those hours the model is invisible in the
vault - even though the app only ever renders the top 100 videos and top 1,000
photos of it. `lg_metadata.py --top N` reorders the work: it takes the ids the
ranked listings put first (by `MostLiked`, by `MostViewed`, and by category),
fetches those first, **publishes `tmp/meta_<model>.json` as soon as they are
in** so the uploader can start, then keeps going through the rest for the
local sidecars. `lg_finish.py --top N` forwards it. Size the model against the
API ceiling first: if `items / 1.3` is hours and the vault only shows a
thousand of them, use `--top` and let the sidecars finish in the background.

`lg_upload.py` (2026-12 rewrite) enforces Boss's retention policy and is the only
supported uploader:
- `--all` / model names, `--limit`, `--dry-run`, `--prune-only`,
  `--sweep-orphans [--dry-run]`, `--older-than-hours` (sweep age gate, default 24),
  `--keep-videos 100 --keep-photos 1000`, `--cap-gb`, `--allow-empty-vault`.
- Hard cap `HARD_CAP_BYTES = int(500e9)` (decimal GB). `--cap-gb`/`R2_CAP_BYTES` can
  only lower it; `--no-cap` only with `--dry-run`.
- Never touches `inbox\`; only `tmp\` outputs are removed (`_cleanup` uses
  `commonpath` and refuses `INBOX_ROOT`).
- One eviction plan per candidate (quota victims then cap victims), starred rows
  never evicted, `If-Match` conditional vault writes with merge-on-412, atomic
  token lock at `tmp\lg_upload.lock`, vault backup to `tmp\vault_backup_*.json`
  + `_meta/vault.json.bak` before the first write, corrupt/empty vault aborts.
- Offline tests: `python tools/test_lg_upload.py` (FakeR2, no network/ffmpeg).

**Concurrency pitfall (real incident):** a `lg_upload.py ... --no-cap --keep 100000`
run from a parallel session filled the bucket and clobbered `_meta/vault.json`, leaving
~124 orphan objects. Two uploader runs, or the app's own `writeVault`, race on the
same key - always check `wmic process ... | grep lg_` before pruning/sweeping, and let
the lock do its job. `--sweep-orphans` skips objects younger than 24 h for that reason.
Never pass `--no-cap` in a real run.

**Uploading a set that is already on disk (no-double-download check).**
- Compare the manifest (`tmp\manifest_<domain>_<model>.json`) against disk by
  mediaId/basename BEFORE any download; skip every item already present.
- Always dry-run first: `python tools\lg_upload.py <model>... --dry-run`
  prints predicted uploads plus `skipped_duplicate` / `skipped_quota` /
  `skipped_cap` counts and the final kept state per model. It hashes nothing
  and runs no ffmpeg, so it is fast. Working example (2026-12-11):
  `python tools\lg_upload.py okita-rinka cinas_worldx --dry-run` then the
  same command without `--dry-run` — one process, models sequential.
- The candidate scan only accepts files whose stem starts with an integer
  mediaId. Files with no numeric prefix (e.g. the 1,573 truncation-incident
  leftovers in `cosplaytele.com\okita-rinka\photos\`) are invisible to the
  uploader; they are SHA-256 byte-duplicates of already-renamed `.webp`
  files, so leave them alone — do not "repair" or re-download them.
- `cosplaytele.com/okita-rinka` has **0 downloadable videos**: the "N videos"
  in post titles are embeds; the manifest carries 0 video URLs (verified
  2026-12-11 on the office-lady-2 page: 164 `<img>`, zero `<video>`/`.mp4`).
  An empty `videos\` folder there is correct, not a failed download.

**Queue uploads, don't race them.** `lg_upload.py` takes an advisory lock at
`tmp\lg_upload.lock` and exits with **code 4** when another uploader holds it.
`tools/lg_upload_queue.py <model> ...` runs models one at a time, waiting out
the lock with a growing backoff, so a long upload can be followed by a queue of
models without anyone watching. The uploader enforces the quota for EVERY
model in the vault at startup, not only the one you named - so one run can
bring the whole vault into policy - and it never touches the inbox.

`lg_upload.py` signs R2 PUTs with SigV4 straight from `.env.r2` — stdlib only, no
boto3 — and rewrites `_meta/vault.json` in place, preserving existing items.

**ffmpeg/ffprobe must be called from `C:\hermes\home\tools\ffmpeg-9.0.1-win32-x64\bin`.**
The copy on PATH is under `C:\Program Files\WindowsApps`, which Windows denies
to non-packaged processes — Python `subprocess` fails with `WinError 5`.

### Quality rules (Boss's standing instruction)
- Always the **maximum available** resolution and FPS. Videos keep their
  native resolution and frame rate: `-c copy -movflags +faststart` when the
  source is already H.264/AAC, otherwise `-c:v libx264 -crf 18 -pix_fmt
  yuv420p -c:a aac -movflags +faststart`. Never downscale, never cap FPS.
- Photos are the **original full-resolution file**, never a thumbnail variant.
- Before honouring a "max resolution / max fps, re-download it" request,
  **probe the CDN for variant filenames first** (`_1080p`, `_4k`, `_original`,
  `_2160p`, …). When the raw path in `file_path` already IS the original
  (resolutions vary per item), re-downloading returns identical bytes — report
  the source ceiling instead of deleting and refetching.
- Frame interpolation is not a substitute for source frames that do not
  exist. Say so rather than silently upsampling.

The bucket starts EMPTY: `_meta/vault.json` 404s until the first write, and a
404 there means the SigV4 request was authorised (a 403 would mean bad creds).

## LeakGallery source
Full endpoint list, field names, enumeration recipe and known dead ends:
`references/leakgallery-source.md`. The three things that break a first
attempt:
- The page number is part of the **PATH** (`/profile/<model>/<page>`), not a
  query param — `?page=` and `?offset=` are ignored and always return page 1.
- Auth is an `x-app-token` header carrying the `APP_TOKEN` embedded in the
  page's `ng-state` JSON. Missing → `MISSING_APP_TOKEN`; wrong →
  `INVALID_APP_TOKEN`.
- The API rate-limits hard (HTTP 429). One metadata job at a time,
  exponential backoff, and a retry pass over anything that came back empty.

## Inbox layout
Downloads are grouped by source DOMAIN first, then creator:
`inbox\<domain>\<model>\videos\<id>_<slug>.mp4` and
`inbox\<domain>\<model>\photos\<id>_<slug>.webp`.
`tools/lg_paths.py` owns the mapping (`SOURCE_DOMAINS`, `domain_for`,
`media_dirs`). A creator that appears on more than one domain gets ONE folder
per domain - `inbox\leakgallery.com\<model>\` and
`inbox\cosplaytele.com\<model>\` side by side - so the domain is the folder
you navigate, not a field on the row. Register a new source in
`SOURCE_DOMAINS` before downloading it.

Download in **descending file size** order so a bandwidth or host problem
surfaces on the first files instead of the last. Downloads hit the CDN and may
run alongside one metadata job; two metadata jobs against the same API make
both slower and lose items to 429.

- **Verify the whole set before reporting a download complete**: re-check every
  file's size against the source `Content-Length`. A run that reports
  "failed=N" can still leave oversized, resume-corrupted files that open
  fine and are simply wrong. `tools/lg_repair.py <model>` re-fetches every
  mismatch; the downloader also does it inline.
- **The local archive is the deliverable; the vault upload is secondary.** When
  Boss says "download all of it into our computer", the inbox is what he asked
  for — finish and verify the local set before spending the slow, metered R2
  uplink on it, and report the inbox as the primary result.

## R2 upload discipline
- **PUT retry**: large objects (100–700 MB) need a long socket timeout (~900 s)
  and several attempts; re-sign on every attempt because the SigV4 signature
  itself is time-bounded. A 500 or a write timeout on a big body is transient —
  retry, don't fail the item.
- **Best-ranked first**: upload in rank order so an interrupted run keeps the
  most valuable content. **`_meta/vault.json` writes are COALESCED** (at most
  every 25 items / 30 s), not written after every item: the vault reaches
  megabytes, so a per-item write re-uploads megabytes per item. Writes are
  forced only where correctness needs it (after an eviction, at the end of a
  model). A crash between coalesced writes leaves the freshly uploaded
  objects out of the vault, but the next run re-hashes the local files and
  re-links them, and `--sweep-orphans` reclaims what stays orphaned.
- **Hash-skip**: keep a SHA-256 of each uploaded source and skip content
  already in the bucket, so re-running a model cannot duplicate it.
- **SigV4 canonical query string**: a GET *with* query parameters must include
  that query string in the canonical request, or the signature mismatches and
  R2 answers `403 SignatureDoesNotMatch`. A plain GET/HEAD/PUT on a single key
  has no query string and needs none.
- **Uplink, not the source, is the bottleneck**: R2 PUTs from this host measure
  ~2 MB/s and parallel PUTs barely scale (~2 MB/s aggregate), so a full-corpus
  upload is measured in hours. Don't try to parallelise the PUT path; use the
  time to run downloads and metadata instead.
- **Quota skips are by design**: each model keeps at most `--keep-videos`
  (default 100) / `--keep-photos` (default 1000) items. `[model] skip quota N
  (video)` means the vault is full for that category and local candidates rank
  below the eviction line — not an error; check the quota before "fixing" it.
- **Scope runs to target models**: `--all` re-scans every inbox creator (a
  dry-run took >10 min: norafawn 48k, belledelphine 24k, hannahowo 15k
  candidates). Pass explicit model names for targeted jobs.
- **cossora.stream HLS defeats curl/ffmpeg TLS** (`Creating security context
  failed 0x80090308` / `HTTP:000`): only Chrome gets through. Fetch the `.ts`
  segments with in-page `fetch()` from a `cossora.stream/embed/<uuid>` origin
  page, concat into one Blob, anchor-click download, then mux locally with
  `ffmpeg -c copy -movflags +faststart`. Name vault videos
  `<postId>001_<slug>.mp4` with a `<stem>.meta.json` sidecar
  (id/title/description/creator/category/tags/sourceUrl). Verified
  2026-12-11: each video's `index.m3u8` master playlist has exactly ONE
  rendition (1080 wide, height varies 1444-2344 by source aspect ratio,
  ~9.8 Mbps, h264 30 fps) — that variant IS the source original, so the
  browser fetch loses nothing; heights differ per video, not truncation.

- **R2 signed URL host shape:** the AWS SDK signs VIRTUAL-HOSTED URLs by default
  (`<bucket>.<account>.r2.cloudflarestorage.com`), NOT the path style
  (`<account>.r2.cloudflarestorage.com/<bucket>/<key>`). Any client-side check
  that the signed host matches `^https://[a-z0-9]+\.r2\.cloudflarestorage\.com/`
  rejects EVERY real URL. Do not set `forcePathStyle` to "fix" it — the
  presigned PUT URLs already work in production with the virtual-hosted form.
  Prove the shape by running the app's own `presignGet()` with fake credentials
  and testing the validator against that real URL, not a hand-written fixture.
- **The vault must never link, redirect or navigate to an outside site.**
  A signed URL on our OWN bucket is our own file and may be an `img src`, but
  an ANCHOR may never carry an absolute URL — not even our own bucket. Keep
  anchors and media sources checked separately in the tests.
- Retention policy (Boss's caps):
  - Total bucket cap: **500 decimal GB** (`DEFAULT_CAP_GB` in `tools/lg_upload.py`;
    override with `R2_CAP_BYTES` or `--cap-gb`). 500 GB × $0.0185/GB = $9.25/mo,
    under the $10/mo budget — do not raise it without a new budget check.
  - Per-model cap: **top 100 videos + top 1,000 photos** by rank
    (`DEFAULT_KEEP_VIDEOS`/`DEFAULT_KEEP_PHOTOS`, mirrored by `MODEL_TOP_VIDEOS`/
    `MODEL_TOP_PHOTOS` in `repo/lib/models.ts` — keep both in sync).
  - **The app renders exactly that cap, so the uploader must not exceed it.**
    `modelSections()` in `repo/lib/models.ts` slices every model to
    `MODEL_TOP_VIDEOS` videos and `MODEL_TOP_PHOTOS` photos by rank, and the
    UI says so ("Top 100 videos and Top 1,000 photos by rank"). Uploading more
    than that per model buys NOTHING visible — the extras are invisible
    objects that cost uplink time (the 2 MB/s bottleneck) and bucket budget
    for ever. Run the uploader with its DEFAULT `--keep-*` values; do not
    pass `--keep-videos 100000 --keep-photos 100000` to "get everything in".
    To make a bigger archive browsable, raise the APP constant in a PR — do
    not change it by uploading more.
  - **Prove the prune deleted the objects, not just the vault rows.** A quota
    trim must remove the R2 objects too, or the bucket keeps paying for media
    no row points at. List the bucket and compare the two sets: the `media/`
    keys must equal the keys the vault references, with 0 orphans and 0
    missing references. `lg_upload.py`'s own `R2` class lists the bucket
    (`list_objects_detailed()`), so the check runs in the same credential path
    as the uploader. Report the orphan count and the bucket size, not just the
    row count.
- Local inbox files on the laptop are **never** deleted by any pipeline step.
- **The policy above is the source of truth.** If the uploader refuses
  `--no-cap` at a ceiling far below the documented 500 GB, the TOOL is out of
  sync with this policy — reconcile the tool, do not change the policy, and do
  not propose a smaller cap to Boss.
- Paid R2 storage is already budgeted (the cap is costed at $0.0185/GB,
  ~$9.25/mo against a $10/mo budget). Do not raise a free-tier storage
  ceiling as a blocker or ask Boss to approve storage that is already paid for.
- **Never ask Boss to approve a limit the policy above already resolves.**
  Read the retention policy before raising any ceiling as a blocker: a "should
  I enable paid storage / should I raise the cap?" question is a false blocker
  that stops a multi-hour job for nothing, and asking it twice in a row is
  worse than deciding from the policy and saying which way you went.
- **The app must measure the same total the tool caps.** `listBucketObjects()` in
  `repo/lib/r2.ts` lists the WHOLE bucket (no `Prefix`) because the uploader's
  `load_objects("")` counts `_meta/` too; `lib/storage.ts`'s `STORAGE_CAP_BYTES`
  must equal the uploader's `CAP_BYTES`. When they disagree, fix the app constant
  to match the tool — a panel that shows free space the uploader is already
  evicting into is a bug, not a display choice.
- A bucket listing is the truth even when it is empty: pass `null` (not `[]`) to
  mean "listing unavailable" so the summariser falls back to recorded
  `fileSizeBytes` only in that case. Item keys missing from a successful listing
  were evicted — charge them 0 bytes, not their recorded size.

## The vault holds no link to anywhere else

The vault is our own library, not a bookmark list. Nothing in it may point off
the site, so a click can only ever open the in-app player on our own R2 file.

- An item row carries the keys of its uploaded objects and safe metadata only
  (`title`, `model`, `mediaId`, `rank`, `likes`, `views`, `tags`, `category`,
  `r2VideoKey`, `r2ThumbKey`, `durationSec`, `fileSizeBytes`, `sha256`,
  `notes`, `description`, `mediaStatus`, `creatorId`/`creatorName`, the rank
  and history fields). **No `url`, `thumbnailUrl`, `domain` or `siteName`.**
- A creator row carries no `socials`, `avatarUrl` or `coverUrl`.
- The uploader writes rows keyed by `(model, mediaId, category)`, never by a
  url. `tools/lg_metadata.py` / `lg_pipeline.py` must not put a source url in
  the sidecars either — the sidecars are read back into vault rows.
- **Check the sidecar schema, not just the vault row.** The uploader's
  allowlist strips a `url` key on the way into the vault, so a sidecar that
  carries one still produces a clean vault — the leak is latent, and it
  reappears the moment a row is written by another path. Keep the sidecar
  fields to the metadata the vault actually stores: `id`, `model`, `mediaId`,
  `title`, `description`, `tags`, `rank`, `rankMostLiked`, `rankMostViewed`,
  `likes`, `views`, `dislikes`, `ratioLikes`, `isVideo`, `durationSec`,
  `fileSizeBytes`, `added`, `filePath`, `thumbnailPath`. Keep the source
  permalink in the manifest (`tmp/manifest_<model>.json`), which never enters
  a vault row.
- `lib/store.ts` rebuilds every row from an explicit field allowlist, so an
  unknown key (`sourceUrl`, `pageUrl`) cannot reach the API, and free text
  (title, notes, description) is stripped of URLs.
- An item is only listed when it has the object its category needs: a **video
  needs `r2VideoKey`**, a **photo needs `r2ThumbKey`** (the picture itself),
  and `mediaStatus` must be `ready`. A video with only a thumb key is listed
  but cannot play — that is a bug.
- `tools/clean_vault_links.py` rewrites `_meta/vault.json` in R2 without the
  link fields (backup first, `If-Match` write). It also rewrites
  `_meta/vault.json.bak`, because the backup is a copy of the old bytes and
  would otherwise keep the links alive. Delete the local
  `tmp/vault_backup_*.json` copies too — they hold the pre-clean bytes.

### Overlays must never cover the player
The creator drawer and the media lightbox are both full-screen overlays. The
drawer used to be `z-50` and the lightbox `z-50` as well, and the drawer is
rendered *after* it — so clicking a saved item opened the player **behind** the
drawer and the click looked like it did nothing. The lightbox is `z-[60]` and
`openItem` closes the drawer (`setActiveCreator(null)`) before setting the
viewer. When adding any overlay, check its z-index against the drawer and the
lightbox; happy-dom does not test stacking, so this needs a real check.

### Prove an invariant, don't argue it
Rebuilding every row from an allowlist makes a source link impossible *by
construction* — but "there is no spread, so it cannot be stored" is an argument,
not evidence. When the claim matters, prove it: write a THROWAWAY test that
posts hostile fields (`url`, `thumbnailUrl`, `domain`, `siteName`, `sourceUrl`,
`pageUrl`, `avatarUrl`, `coverUrl`, `socials`) through every write route
(ingest → patch item → create creator → patch creator), then walk the stored
vault recursively collecting every string that starts with `http` and assert
the list is empty, plus `JSON.stringify(stored)` contains no legacy key. Delete
the probe after it passes — it is evidence for the report, not a permanent test.
Run it in a scratch worktree off `origin/main` so it never pollutes the PR.

### Verifying a deploy really shipped the fix
`scripts/verify_live.py` is the runnable probe: it unlocks prod, asserts the
vault payload carries no link fields, exercises `GET /api/models?search=`, a
ranged video stream and a real photo, and greps the live chunks. Run it with
`python C:/hermes/home/skills/calcpad-media-pipeline/scripts/verify_live.py` and
report its numbers rather than "looks fine". Two unlock facts it relies on:
`VAULT_PIN` is in `repo\.env.example` (the real `.env.local` holds only
`VERCEL_OIDC_TOKEN`), and in a browser the vault opens from the calculator by
keying `9 6 4 5 =` (`dataset.screen` becomes `vault`) — but the API route
`POST /api/auth/unlock` is the scriptable path.

- **A same-bucket 302 is inline media, not an external redirect.** `/api/media/<id>/thumb`
  answers 302 to a presigned `https://<bucket>.<acct>.r2.cloudflarestorage.com/…`
  URL and then 200 `image/webp`; the stream route's `?format=json` answers a
  **same-origin** `/api/media/<id>/stream` (the Range proxy), not an R2 URL. Follow
  the redirect, check the host, and call it inline when it is our own bucket;
  only an off-site host is the failure. Report the final status, `Content-Type`,
  byte count and the rendered natural size (a photo must show the original,
  e.g. 1918×2560, not a thumb variant).
- **Synthetic gestures prove nothing: `dispatchEvent(new PointerEvent('pointerdown'))`
  generates no `click`, and `SwipeArea` deliberately reads taps from `click`.** A
  double-tap or swipe "failing" that way is the harness, not the app. Use CDP
  touch instead — `cdp("Input.dispatchTouchEvent", type="touchStart", touchPoints=[{…}])`
  then `touchEnd` — and read the video's own state (`currentTime`, `duration`,
  `readyState`, `paused`) before/after each gesture.
- **`elementFromPoint` returning `VIDEO` where a control button should be usually means
  the controls auto-faded (`CONTROLS_HIDE_MS`), not a z-index bug.** In that state the
  video is the topmost element and a tap lands on it (it can even jump the timeline) —
  tap once to reveal the bar, re-check `elementFromPoint`, then press the control. Do
  not report a stacking defect from the faded state; confirm with a screenshot before
  calling it a bug.
- **Faded means `pointer-events: none` on the bar AND every control inside it.** Read
  `getComputedStyle(button).pointerEvents` before concluding a button is broken: `none` is the fade
  state, `auto` is pressable. A tap on the media surface *toggles* visibility, so a tap while the bar
  is up HIDES it — read the state first, then tap once, then read again, or you will spend the turn
  chasing a press you hid yourself.
- **An item with a saved watch point opens on a `Resume from m:ss` pill, with the bar faded
  underneath.** That pill is the only pressable control in that state (it is deliberately kept up
  after the fade), and pressing it is how a resume is verified: `readyState` goes 0 → 1, `currentTime`
  jumps to the saved point, `paused` false. Never read "paused at 0 with no Play" as a broken player.

### Live functional scan of prod (mobile + desktop)

For "audit the live app on real data" jobs, one browser session covers it:

1. `cdp("Emulation.setDeviceMetricsOverride", width=390, height=844, deviceScaleFactor=3, mobile=True)`
   plus `Emulation.setTouchEmulationEnabled`; repeat at 1440×900 with touch off for desktop, and once
   at 844×390 for landscape. A fresh load lands on the calculator (the session cookie survives, the
   unlocked screen does not), so unlock each time with the keypad taps `9 6 4 5 =`.
2. Fill search inputs through the React value setter, not `fill_input`:
   `Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(i, text)` then
   `dispatchEvent(new Event('input',{bubbles:true}))` — the input is `aria-label="Search"`, and the
   helper's CSS selector can miss it mid-render.
3. Probe in this order and record numbers, not adjectives: unlock/lock round-trip time, first card
   count, `document.documentElement.scrollHeight` at 390 px, search → model chips + item count,
   Videos/Photos chip counts, playback (`readyState`, `currentTime`, `duration`, src on our own
   origin, a Range `fetch` on `/api/media/<id>/stream` → 206 `video/mp4`), resume pill, swipe to next,
   photo lightbox natural size, Model Hub card targets, then `Show more`/pagination.
4. Known-by-design, do not file them: `preload="none"` (nothing fetched until a play gesture, so
   `readyState 0` / `networkState 1` on open), tap = toggle the bar, the chip row is a horizontal
   scroller wider than the viewport, and the vault grid is one full-width column below the `sm`
   breakpoint. Write each measurement and each by-design note into
   `05-HERMES-OUTPUTS/reviews/<date>-calcpad-<scope>-scan.md` in the vault — Boss wants the scan
   persisted, not only posted in chat.

After `vercel --prod`, the proof is in the **live bundle**, not in the local
build: fetch the page chunk the live HTML references and grep it.
`https://calcpad-mu.vercel.app/_next/static/chunks/app/page-<hash>.js` must
contain no `leakgallery`, no `target:"_blank"`, no `window.open`, and no
`http(s)` literal of ours. Minified names hide the source, so assert on
structure instead: the open handler must read
`function ek(e){ee(null),T(e.id)` (close drawer, then open viewer) and the
lightbox must carry `z-[60]`. Then unlock with the PIN against the live site
and assert on `GET /api/items`: zero fields holding a web address, no legacy
link fields, and every listed item backed by the object its category needs.

## Grid thumbnails (WebP)

Boss's decision: a **wasm encoder at rebuild/ingest time**, never request-time encoding and no
Cloudflare Images add-on (it would break the 500 GB / <$10-per-month budget).

- `@jsquash/webp` + `@jsquash/resize` run in Node, but their wasm loader calls
  `fetch(new URL("…wasm", import.meta.url))` and Node's fetch refuses `file:` with
  `[TypeError: fetch failed] … not implemented`. Install a file-only shim for the length of the encode:
  swap `globalThis.fetch`, answer a `file:` URL with `new Response(await fs.readFile(new URL(url)))`,
  restore in `finally`, and serialise encodes through one module-level promise chain so two calls
  cannot fight over the shim.
- Measured here: 800×600 at quality 80 → decode → 400×300 `cover` → quality 60 = **~16 KB**, inside
  the 30–60 KB target. Never upscale a source that is already smaller.
- The source is already `media/<id>/thumb.webp`, so the pipeline is decode → resize → encode →
  `media/<id>/thumb-sm.webp` → set `r2GridThumbKey` in the same single CAS write. One item per rebuild
  call with a `remaining` count; never a loop over the library inside one request.
- **A derived object is only current when the ROW says so.** `thumb-sm.webp` outlives the picture it was
  made from, so "the object exists" must never be read as "it is current": after a source replacement
  the row's grid key is cleared and the object stays, and adopting it silently shows the old picture.
  Encode again unless the row already names that exact key and the object really is there.
- **A queue that retries a row it can never build is a livelock.** A corrupt or non-WebP source stays
  "needs a thumb" forever and blocks every row behind it. Park it with a persisted marker on the row
  (`gridThumbSkip`, a fixed reason set normalised on read), exclude parked rows from the queue, and
  clear the marker on a successful rebuild, a forced one, or an ingest that rewrites the picture.
- **Only queue what the UI reads.** Photos keep the full thumb because the lightbox shows the same
  picture big, so a small object for a photo is bytes nobody downloads. Grid thumbnails are a
  video-card feature; a named rebuild may still build one on request.
- **Re-read the row just before writing the object.** Encoding takes long enough for the source to be
  replaced or the row to be deleted; without the re-check, bytes made from the old picture land on the
  object the newer source will use, and a deleted row turns the whole call into a 404.

## Reviewing a CalcPad PR

Both reviewers (Opus and Neon) are read-only and each returns a verdict for one
exact head SHA. The always-on gates:

- **The reviewer only sees the diff: quote the pre-existing constants it depends on, or it will re-read a
  class as missing.** A `pointer-events-auto` that lives in a shared `pill` const defined OUTSIDE the hunk
  cost a whole review round (Opus reported "pills sit in a pointer-events-none slot" as blocking). When a
  rule hinges on a constant, a helper or a prop default, paste that line into the prompt under "context you
  cannot see in the diff".
- **An auto-loading list needs a latch that survives the effect, and the latch must be keyed to the list
  too.** Count-only latches stall: 50-item pages collide on the same count, so a model/view/search switch
  never auto-loads (and A → B → A stalls on a stale latch). Keep `{listKey, count}` in a ref, drop it on a
  list change, and only allow another ask when the count GREW — a card removed mid-flight must not re-ask.
  Keep the manual button and its accessible name; the observer is an addition, not a replacement.
- **`verify_live.py` photo-thumb line** used `re.sub(r"^https://([^/]+).*", r"\\1", …)`, which returned a
  literal `\1` and reported a same-bucket 302 as a failure. It now uses `urllib.parse.urlparse(...).hostname`.

- **Verify a reviewer's mechanism claim with a probe before briefing a fix.**
  A reviewer reasons from the diff, so it can be confidently wrong about what a
  library actually emits. Run the app's own function (e.g. the real
  `presignGet()`) against the claim before telling the writer to "fix" it —
  otherwise a fix round chases a non-bug and misses the real one.
- **Deduplicate the two reviews into ONE numbered list for the writer**, Neon's
  points first. Two reviewers describe the same root cause through different
  symptoms; sent raw, the writer fixes it three different ways.
- **The reviewer must see the WHOLE diff, and the diff must be the PR's.** First
  `git merge-base --is-ancestor origin/main HEAD`: if main is not an ancestor, `git merge origin/main`
  into the branch, re-run tsc/tests/build and push, then packet that tip. A behind-branch diff renders
  main's merged work as your deletions and invites a review of a revert you never wrote. Write the
  diff to a FILE
  (`git diff origin/main...HEAD > rev-N.diff`) and build the prompt from it;
  piping the diff through a shell command truncates it, and a reviewer handed a
  truncated diff will (rightly) refuse to approve. Split a big diff by file
  group into parts of at most ~16k chars, one whole file per part, and say the
  parts are split by file only.
- **`***` in a diff is transport masking, not file content.** Hermes redacts
  session cookies when it echoes text, so a pasted diff shows `{ cookie: ***` }`
  and a reviewer reads it as invalid TypeScript. Check the file in Python (it
  holds zero `***` occurrences) and say so in the prompt.
- **A verdict is void if the tip moved.** If the head SHA changes after a
  review — a fix push, a rebase by another session — both reviewers must
  re-review the new tip. Re-read the SHA right before merging; if it differs
  from the reviewed one, redo the whole gate.
- **An empty reviewer output file is not a verdict.** After every headless run check `wc -c` on the
  output AND the `.err` file: 0 bytes on the output means the run was blocked on a permission (stderr
  names it) and it still exited 0. Fix and re-run; never merge or report off an empty file. Settings
  file recipe and the headless-writer contract: `references/review-and-rolling-loop.md` §4c.
- **A merge endpoint that 500s on every method is GitHub, not your branch.** If `gh pr merge`, the
  REST `PUT /pulls/<n>/merge` with `squash`/`merge`/`rebase`, and `--auto` all return HTTP 500 with an
  empty body while `mergeable_state` is `clean`, probe an already-merged PR: `405` means the problem is
  yours, `500` means repo-wide. Leave the code alone and retry on the REST endpoint; §5 of the same
  reference has the loop.
- **`422 "The sha parameter must be exactly 40 characters"` is your own truncation**, not a GitHub
  fault: `sha` on the REST merge endpoint must be the full `git rev-parse HEAD`, so an abbreviated
  `d803c0c` never merges. Read the body of a 422 before retrying — the loop above hides the reason.
- **Bus errors and `remote helper 'https' aborted session` mean the box, not git.** When every binary
  after a shell call dies with `Bus error` (even `sleep`), or a push dies in `git-remote-https`, check
  for stale dev servers holding commit charge: `Get-CimInstance Win32_Process -Filter "Name='node.exe'"`,
  kill the leftover `next start`/`next dev` processes (they run ~1 GB each), and the same commands work
  again. Sourcing `shop-env.sh` into a shell whose PATH is already poisoned keeps the bus errors alive —
  run it in a fresh call instead.
- **A test that proves nothing is worse than no test.** Have the writer SHOW the
  RED (revert the source change, run the new test, expect it to fail, restore)
  and re-run that RED once yourself — a subagent's claim that it proved RED is
  a self-report, not evidence. **A new test that passes on the OLD code proves there is no bug yet:**
  find the reviewer's reproducing shape (the exact row, route or fixture it named) and confirm it fails
  before old code, and say plainly that the first shape did not reproduce — do not report a fix for a
  bug you have not shown.
- This repo has no CI on its branches, so local verification (tsc, vitest,
  build) IS the gate. Say that in the report instead of implying CI ran.
- **Give a new control its own accessible name; the bar already uses the obvious ones.** A pill
  labelled `Next` next to the bar's own `Next` makes `getByRole("button", {name:"Next"})` throw
  `getMultipleElementsFoundError` and the suite reads as a broken fix. Name it for what it does
  (`aria-label="Next clip"`) and query that.
- **With `preload="none"` the element cannot be seeked before metadata lands**, so a test must not
  assert `video.currentTime === 0` right after asking for playback. Assert `play()` was called, then
  define `duration`/`readyState` and fire `loadedmetadata`, and assert the position after that.

Merge authority and the rest of the gate live in `code-review-loop`. The
CalcPad specifics: the writer commits with `[DeepSeek Flash]` in the message,
and after each shipped PR ping
`python C:/hermes/home/scripts/ping_retard.py --event reply --thread-ts <ts>`.

Mechanics, chunking code, and the multi-hour rolling loop (cron job, state
file, what the cron prompt must carry, how to amend a live job's prompt when
main moves under its PR or a sibling lane must be excluded), plus **continuous
mode** — the Opus burn queue, its watchdog, killing a stale worker, and why a
regime change must land in the cron prompt AND the state file:
`references/review-and-rolling-loop.md` (§7).

## Rules
- Never type a Cloudflare password or 2FA code; if the browser asks, stop and
  tell Boss.
- Never echo `.env.r2` values, even to prove they exist — report key names
  and value lengths only.
- Leave the user's other browser tabs alone; close only the tab you opened.
- The live app's unlock endpoint is `POST /api/auth/unlock` with `{"pin":…}`
  (not `/api/unlock`); the response sets the `cpad` session cookie, which
  `/api/items` and `/api/ingest` then accept as `Bearer`-less session auth.

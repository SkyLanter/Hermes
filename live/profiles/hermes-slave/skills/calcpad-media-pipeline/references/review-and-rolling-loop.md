# Reviewing a CalcPad PR, and rolling PRs unattended

Depth for the two parts of the CalcPad PR workflow: the single-PR review gate
and the multi-hour rolling loop. The always-on gates are in SKILL.md; this file
has the mechanics.

## 1. The reviewer must see the WHOLE diff

A reviewer handed a truncated diff will refuse to approve, and its refusal is
right — it cannot vouch for code it never read. So the diff must reach the
reviewer intact.

**Write the diff to a file, never pipe it through a shell command.**

```bash
git diff origin/main...HEAD > C:/hermes/calcpad/tmp/rev-N.diff
```

Captured stdout is the bottleneck. A ~56 KB diff read through a tool call comes
back cut off mid-file, and the reviewer sees an `[OUTPUT TRUNCATED]` marker and
reports that the diff is incomplete. Read the file in Python afterwards to
confirm nothing was lost (`"OUTPUT TRUNCATED" in text` must be False).

**Split a big diff by file group.** Over roughly 16k characters, cut it into
parts of at most ~16k, one whole file per part, and label each part
`PART n of m`. Say in the prompt that the parts are split by file only, so a
hunk continuing into the next part is not reported as a missing hunk. A
reviewer told it is looking at part 3 of 5 reads it as a complete packet
instead of a broken one.

```python
import re
parts = re.split(r'(?=^diff --git )', data, flags=re.M)
groups, cur, cur_len = [], [], 0
for p in [x for x in parts if x.strip()]:
    if cur and cur_len + len(p) > 16000:
        groups.append(cur); cur, cur_len = [], 0
    cur.append(p); cur_len += len(p)
if cur: groups.append(cur)
```

**`***` in a diff is transport masking, not file content.** Hermes redacts
secret-looking literals (session cookies, auth headers) when it echoes text, so
a diff pasted through the tool chain shows `{ cookie: ***` }`. A reviewer reads
that as invalid TypeScript and burns a whole round on it. Check the file
itself, in Python, not through the shell:

```python
data = open("tests/api.test.ts", encoding="utf-8").read()
print("markers:", data.count("***"))   # 0 in a real file
```

If it is zero, say in the prompt that `***` is masking applied to the pasted
text and not the file's content, and that `tsc --noEmit` exits 0 on that SHA.
Never paste a secret's real value to "prove" it.

## 2. A verdict is bound to one head SHA

Both reviewers are read-only and each returns a verdict for one exact SHA. If
the tip moves after a review — a fix push, a rebase by another session, a
merge from main — both verdicts are void and both reviewers must re-review the
new tip. Re-read the head SHA immediately before merging and compare it with
the reviewed SHA; if they differ, redo the whole gate rather than merging a
SHA nobody reviewed.

A reviewer that reports CHANGES sends you a list of issues, not a new verdict.
Fix them, commit a new tip, and restart the gate on that tip.

## 3. A test that proves nothing is worse than no test

Every behaviour change ships with a test that fails without it.

- Have the writer **show** the RED: revert the source change, run the new test,
  expect it to fail, restore. An assertion that the test "would fail" is a
  claim, not evidence.
- Re-run that RED yourself once before trusting it. A subagent's report of what
  it verified is a self-report; the RED proof is cheap to reproduce and the
  whole gate rests on it.
- Two RED proofs are stronger than one when a test covers a rule rather than a
  single call: revert the whole subsystem the rule lives in, and revert only
  the one mechanism. Both should fail the new test.
- A test that seeds its fixture through a helper that might sanitise is not
  pinned to the behaviour it claims. Seed the raw bytes on disk, assert the
  bytes on disk still carry the bad data, then read them back and assert the
  sanitising happened on read.

## 4. This repo has no CI on its branches

Local verification IS the gate: `npx.cmd tsc --noEmit`, `npx.cmd vitest run`,
`npm.cmd run build`, all green on the reviewed SHA. Say that in the report
instead of implying CI ran. Always use `npx.cmd` / `npm.cmd` — a bare `npx`
pops a Windows OpenWith dialog.

Merge authority and the rest of the gate live in `code-review-loop`. The
CalcPad specifics: the writer commits with `[DeepSeek Flash]` in the message,
and after each shipped PR ping
`python C:/hermes/home/scripts/ping_retard.py --event reply --thread-ts <ts>`.

## 4b. Recovering an interrupted writer run

A long writer run dies mid-task more often than it fails cleanly: exit 130, a
stale session turn lease, or a tool timeout. Its partial edits ARE on disk and
its analysis is in its session.

- **Resume it, do not restate the brief.**
  `hermes chat --resume <session-id> -q "continue from where you left off,
  finish and commit" --oneshot --yolo` — a fresh writer re-derives the whole
  analysis and can overwrite coherent partial work with its own first pass.
- **`--resume` refuses launch overrides.** `--max-turns` (and a model change)
  error with *"Resume retains gateway session policy; creation overrides are
  unsupported on resume"*. Drop them and resume again; the session keeps its
  original limits.
- **Check what it left before resuming.** `git status --short` plus
  `git diff --stat` in the worktree; if files it never had in scope are dirty,
  a sibling session is in there and you must not resume on top of it.
- **A partial tree is not a base.** It can have failing tests or a type error
  the run had not reached yet. Never report or push it; resume (or finish it
  yourself) until tsc + vitest + build are green on a committed tip.

## 4c. Calling the reviewers headless

- **Neon (`agy`) reads the repo when handed a permissions file.** Write once:
  `{"permissions":{"allow":["read(*)","read_file(*)","grep(*)","list(*)","glob(*)","command(*)"]}}`
  to `C:/hermes/calcpad/tmp/agy-review-settings.json` and pass
  `--settings C:/hermes/calcpad/tmp/agy-review-settings.json`. Missing `read_file(*)` or `command(*)`
  ends the run with `jetski: no output produced … permission that headless mode cannot prompt for`.
  Never write the JSON inline through a shell heredoc — it arrives mangled. This is the supported
  route; `--dangerously-skip-permissions` is not.
- **An empty output file is not a verdict.** `wc -c` both the output and the `.err` file after every
  headless run. 0 bytes on the output means the run was blocked (stderr names the permission) and it
  exited 0 anyway — fix and re-run, never merge or report off an empty file.
- **Opus as a writer: `--permission-mode acceptEdits` edits files and cannot run shell.** It leaves a
  dirty tree, no commit, and a printed list of the commands it wanted to run. Run
  `node node_modules/typescript/bin/tsc --noEmit`, `node node_modules/vitest/vitest.mjs run` and the
  build yourself, fix what is red, and make the commit. Its "test counts" are read from the source,
  so re-derive them from your own run.
- Give the writer a **fix brief that numbers the reviewer's points verbatim** and names the files;
  it converges in one pass far more often than an open-ended "address the review".

## 5. Merging when the API misbehaves

- Merge with `gh pr merge <n> --squash --match-head-commit <reviewed-sha>` so a tip that moved under
  you is refused instead of merged unreviewed.
- **An HTTP 500 with an empty body on every merge method is GitHub, not your PR.** `gh pr merge`
  (GraphQL), `PUT /repos/<owner>/<repo>/pulls/<n>/merge` with `squash`, `merge` and `rebase`, and
  `--auto` all fail the same way while `mergeable_state` is `clean` and a plain comment posts fine.
- **Prove it with a control probe before touching the branch:** `PUT /pulls/<already-merged>/merge`
  must answer `405 already merged`; a `500` there means the endpoint is down repo-wide. Then leave the
  code alone and retry — a background loop every ~90s on the REST endpoint cleared it after six tries.
- Record the verdict and the gates as a PR comment while you wait, so a later session does not
  re-review a green PR because it looks untouched.

## 6. Rolling PR loop (multi-hour, unattended)

Drive a long run from a cron job with a state file, not from one long chat
turn. A chat turn ends when the turn ends; the cron keeps going.

### The job

```bash
HERMES_HOME="C:/hermes/home" hermes cron create "every 60m" "$(cat prompt.txt)" \
  --name <name> --deliver "slack:<channel>" --repeat <n> \
  --catch-up off --no-wrap-response --continuity \
  --skill <skill-a> --skill <skill-b> --timezone America/Los_Angeles
```

- `--repeat <n>` bounds the run. Set it so the last round lands before the
  cutoff rather than letting the job run on.
- `--continuity` gives each round the previous round's output, so it can dedupe
  and carry on instead of redoing work.
- **Leave `--model` unset** so the job follows the main agent model. A job that
  names a model keeps it when the default changes — that is how a loop silently
  keeps running on the model you just replaced.
- `--catch-up off` so a missed slot is skipped, not run late and stacked.

`HERMES_HOME` must use forward slashes. A backslash path makes the CLI act on
a different home: it writes a stray directory and reports success while the
real config is untouched.

### Verify the job after creating it

Read `C:/hermes/home/cron/jobs.json` and check `id`, `skills`, `deliver`,
`repeat`, `model`, and that the prompt landed in full. `hermes cron doctor`
reports schedule problems but not a truncated prompt.

### The state file

One `key: value` block plus a dated log, written next to the vault's system
notes. The cron prompt and any later live session both read it, so it is the
only channel between rounds.

Keep current: `status`, `pause_class`, `pause_reason`, `paused_at`,
`paused_by`, `resume_safe`, `last_round_at`, the cutoff, and the model the
writer must use. Distinguish benign pauses (the daily start may resume) from
hard safety stops (only Boss may resume).

### The prompt must carry

- The **hard stop time** and the instruction to pause itself when the window
  closes. Check the clock first, every round.
- The **pacing gate** before any work: read the subscription limits, skip a
  reviewer whose floor is breached, and never let quota pressure pause the job.
- Which branches are **off limits**: another agent's worktree with uncommitted
  changes, a branch with commits in the last ~90 minutes, a PR not written by
  the expected model. Say that the shared clone must never be checked out, and
  name the branch and worktree of any lane a sibling session is live on (§7).
- The **work order plus its qualifier**. When the order is functional-first, the
  prompt must say what qualifies: a PR fixes a real user-facing flow proven on
  prod data; a refactor, test-only or micro-optimisation PR is out of scope while
  a functional gap is open, and a speed win counts only when it makes a real flow
  usable. Without the qualifier the next round picks the easiest backend change
  and calls it progress.
- Every environment pitfall that cost time this session — the forward-slash
  `HERMES_HOME`, `npx.cmd`/`npm.cmd`, the bundled `git` for `gh`, the
  worktree-per-PR rule, the diff-through-a-file rule, the `***` masking note.
  The cron job runs in a fresh session with none of this context, so anything
  you leave out is a mistake it will make again.

### One PR at a time

Start a second PR only after the first is gated and merged. Two open PRs from
one loop means two branches, two review pairs, and a merge that moves main
under the other one.

## 7. Continuous mode: an Opus burn queue plus a watchdog

When Boss lifts the time cap ("nonstop until I say stop"), the loop stops being
"one round per cron slot" and becomes a queue of coding briefs that Opus drains
while it has quota. The mechanics here are what keep that honest.

### The queue

- One file per job in `C:/hermes/calcpad/burn/tasks/<nn>-<slug>.md`. The first
two lines are machine-read: `# worktree: C:\hermes\calcpad\wt-<slug>` and
`# title: <one line>`; everything after is the brief Opus sees.
- Run one at a time: `python C:/hermes/calcpad/burn/driver.py --task <slug>`.
  The driver takes `burn/driver.lock`, writes `burn/heartbeat.json`
  (`mode`, `task`, `worktree`, `usage`) and appends `burn/logs/driver.log`, so
  "is Opus actually burning?" is answered from the heartbeat, never from the
  fact that a cron exists.
- **A queued task pointing at a merged or closed branch burns real quota for
  nothing.** Before leaving anything queued (or accepting a sibling's queue),
  read its `# worktree:` line, resolve that branch, and check
  `gh pr list --repo <repo> --state all --json headRefName,state`: a MERGED or
  CLOSED branch means the task is stale — move the file to `tasks/archive/`.
  The driver happily re-runs it forever, committing junk into a dead worktree.
- An Opus pass can end with an **uncommitted tree and a printed list of
  commands it wanted to run** (its session had no git/node rights). That is not
  a finished task: run tsc + vitest + build yourself and make the commit before
  the item can be called done, exactly as with a headless writer (§4c).

### The watchdog

A `no_agent` script cron every ~10 minutes relaunches the driver if the process
died. Two rules keep it from becoming noise:

- **It may ping only on 100% WEEKLY quota.** A 5-hour session limit is waited
  out silently (the driver idles until the reset), and an empty queue between
  rounds is normal — a watchdog that pings "queue empty, send more" every tick
  is telling Boss nothing he can act on.
- **A relaunched driver is the usual reason Opus looks busy but nothing ships**
  — it re-picks the same stale head of the queue. Check the queue before
  blaming the model or the quota.

### Killing a stale worker cleanly

Killing the Python driver does NOT stop the `claude.exe` child it spawned: the
parent dies, the child keeps editing the worktree. Find both, leaf last:

```bash
MSYS2_ARG_CONV_EXCL='*' wmic process where "name='claude.exe'" get ProcessId,ParentProcessId,CommandLine /format:csv
MSYS2_ARG_CONV_EXCL='*' taskkill /F /PID <pid>
```

`MSYS2_ARG_CONV_EXCL='*'` is mandatory: without it MSYS rewrites `/F` and
`/PID` into paths and taskkill answers `Invalid argument/option`. Then clear
`burn/driver.lock` (a dead PID's lock survives) and leave the half-written
worktree alone — it belongs to whichever branch owned it.

### Changing the regime means editing TWO places

A cap, a deadline or a work order lives in the **cron prompt** and in the
**vault state file**. Editing one leaves the other to resurrect the old rule on
the next round (a `cutoff_at` still in the state file pauses a loop that was
just declared unlimited). Do both in the same pass:

1. Back up `C:/hermes/home/cron/jobs.json`, load it in Python, replace the
   prompt text, dump atomically, re-read and assert the old cutoff string is
   gone. `write_file`-style overwrite of `jobs.json` breaks the store.
2. Patch the state file's `key: value` block and append a dated Log line.
3. `cronjob_manage list` and read `repeat`. An interval job can carry a consumed
   `repeat: "1/8"`; for indefinite running set a large `times` (e.g. `1000000`)
   in an update — omitting the field does not reset the counter, and the job
   quietly expires after its remaining slots.
4. Re-enable the job (`resume`) and confirm `enabled: true` plus a future
   `next_run_at`; a resume can leave `next_run_at` in the past, which is fine
   only because the scheduler fires the missed slot once.

### `jobs.json` is a store, not a plain list

- Shape: `{"jobs": [ … ], "updated_at": "…"}`. Load it as `json.load(...)["jobs"]`.
  Code that treats the file as a list, or as an int-keyed dict, dies with
  `KeyError: 0` / `'str' object has no attribute 'get'` and reads like a corrupt
  store when the store is fine.
- Edit order: `cp jobs.json jobs.json.bak-$(date +%Y%m%d-%H%M%S)` → load → per
  replacement `assert s.count(old) == 1` → `json.dump(..., ensure_ascii=False,
  indent=1)` → **re-read after ~20 s**. The cron ticker owns the file, so a
  `cron/ticker_heartbeat` mtime newer than your write is the proof it loaded your
  version instead of clobbering it; check `enabled`, `state`, `next_run_at` and
  the prompt length in that readback.
- Prompt bodies carry literal `\r\r\n`. Do single-line replacements (no newline
  in `old`), and build any inserted block with `\r\r\n` separators so the
  prompt stays uniform.

### Amending a gate job when main has moved under its PR

A prompt that says "the PR is already rebased on `<old base>`" is a landmine the
moment another PR merges: the job reviews and merges a tip that predates that
merge, then deploys it. Fix the prompt — do not add a second job and do not
re-gate by hand.

- Add a **pre-review update step ahead of the review step**. The verdict must
  land on a tip that already contains the newer merge; doing the update after
  the review voids the verdict you just paid for.
- The update itself: confirm `HEAD` is the expected SHA and the worktree is clean
  (otherwise another session moved it — stop and report), then
  `git fetch origin && git rebase origin/main`. When the tip is a merge-of-main
  commit, that rebase drops the old merge and replays only the feature commit;
  it is conflict-free exactly when the two PRs share no file — check with
  `git diff --name-only <old base>..<new main>` against
  `git diff --name-only <base>...<branch>`.
- **Prove the rewrite changed no content**: `git diff --stat <old tip> HEAD` must
  be empty AND the file list identical. A different file list is a bad rebase —
  fix it or report it, never review it.
- `push --force-with-lease` is justified only when THIS job owns the branch, the
  PR is a draft, and no verdict exists yet (nothing is being voided). Otherwise
  push a merge-from-main commit and re-review the new tip.
- Put the fallback in the prompt: if the rebase is not clean,
  `git rebase --abort` then `git merge --no-edit origin/main`, and say which of
  the two was used.
- Re-run tsc/vitest/build on the new tip before pushing, re-read the head SHA,
  and review that one.
- If the deploy step follows a merge, say in the prompt that this one `--prod`
  ships every PR merged since the last deploy, and that the alias must show all
  of them live afterwards.

### Name the sibling lane, not just "off limits"

A cron prompt only protects what it names. "Never touch another agent's branch"
is not enough, so write the exact pair — `hermes/<branch>` and
`C:/hermes/calcpad/wt-<slug>` — into every job that could reach it, plus "do not
run git inside it, do not open a competing PR for the same fix". Find the live
lane from `git -C repo worktree list` (the new branch sitting on the current main
tip) before writing the exclusion, and use `state.db`'s `sessions` table to
confirm it is still active.

### Prove the shipped tip is live

After a merge, "the deploy said READY" is not evidence. Fetch the page chunk
the live HTML references and grep it for a string that only the merged change
adds (an offline banner, a new route name). Unauthenticated API probes answer
`401` on auth-gated routes — that is proof the route exists, not proof of its
behaviour.
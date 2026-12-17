# Nonstop burn loop around a subscription CLI

When the user wants a subscription CLI (Claude Opus, agy, Cursor) kept busy for hours — burning expiring quota, or coding a backlog — do not babysit single runs in chat. Build a small driver plus a watchdog, then let it run detached.

## Shape

- `tasks/NN-slug.md` — one self-contained task per file. First lines are metadata the driver parses:
  ```
  # worktree: C:\path\to\wt
  # title: one line
  ```
  then the full prompt (scope, files it may touch, gates, commit convention). Self-contained beats clever: the driver never adds context.
- `driver.py` — takes the lowest pending task, runs the CLI with the worktree as cwd, commits, then loops. `state.json` holds `done`/`failed`/`history`; keep it a set and filter by basename, and when a task fails mark it failed and move on instead of retrying it in a loop.
- `heartbeat.json` — pid + timestamp + mode (`running` / `idle_5h` / `queue_empty`). Rewrite it at least once a minute, including inside long idle sleeps: a watchdog that only reads the heartbeat will otherwise relaunch a second driver mid-sleep.
- `driver.lock` — pid + start time; take over only when the pid is dead or the lock is stale.

## Quota handling

- Read Claude utilisation from `~/.claude.json` → `cachedUsageUtilization.utilization.{five_hour,seven_day}` (`utilization_precise` when present, plus `resets_at`). It is only refreshed when a run finishes, so a mid-run value looks frozen — that is normal.
- 5-hour wall: never escalate. Detect it in the CLI's own output (`hit your 5-hour limit`) and idle until `resets_at`, then continue with the same task. The owner's rule is explicit: cover the gap with the cheap model and say nothing.
- Weekly wall: at ~100% stop coding and notify once (one flag file so the alert does not repeat every tick).
- Do not count a quota-wall exit as a failed task; retry it after the reset.

## Process hygiene (the part that actually cost time)

- **One driver only.** Before trusting the log, list `python.exe` processes whose `CommandLine` matches `driver.py`; a `powershell`/`Get-CimInstance` filter also matches its own command line, so filter on `Name='python.exe'` or you will count phantoms. Two drivers on one state file interleave START/DONE lines and produce fake failures.
- **Launch detached** (`creationflags=0x00000008|0x00000200`, stdout to a log file) or via a watchdog script. A driver started as a chat-tool background child can die with the tool session and take the in-flight CLI run with it; the exit code is a bare 1 with no traceback, which reads like a crash but is an external kill.
- **Keep the harness out of shared paths.** Another agent session working the same repo will clear a "shared" scratch/queue directory — tasks archived, state reset, queue empty, driver exits. Put the harness in your own directory (e.g. `<workspace>/burn-<agent>`) and point the watchdog at it. If two sessions must both burn, they need separate harness dirs, separate worktrees and separate branches; say so plainly rather than fighting over one.
- **The queue is not yours while you idle.** A driver that sits in `idle_5h` until the reset can wake to an empty `tasks/` because another session archived or moved your task file, log `queue empty — idle`, and exit with rc 0 — the window then burns with nothing running and the log reads like success. Re-check the pending task file exists every idle tick (or keep the queue inside your own harness dir), and re-queue before the window opens rather than after. Starting with `--max-tasks 1` makes that miss permanent.
- Watchdog: a cron/no-agent script every 5–10 min that prints nothing when healthy, relaunches when no live driver and no live CLI run exists, and handles the weekly alert. Empty stdout = silence.

## Before the CLI writes

- Worktree per task, cut from current `origin/main`, with `node_modules` junctioned from the main clone (`New-Item -ItemType Junction`); never the shared clone — another session switches its branch under you.
- Run the baseline gates once in a fresh worktree so a later red is attributable.
- Expect duplicates when other sessions are live: check `gh pr list --state all` and the PR state before merging — a merge can already have happened, and `gh pr merge` then answers "was already merged" instead of failing.
- Before pushing a branch, `git ls-remote origin <branch>`. A sibling loop on the same PR will push its own fix for the same review verdict; a rejected non-fast-forward means the remote moved, so fetch and adopt/rebase onto the pushed tip instead of your equivalent commit. Never force-push a shared branch, and merge only with `--match-head-commit <reviewed sha>`.
- Before starting a review run, confirm no other `agy`/`claude` process is mid-flight (`Get-Process agy`); two runs at once break the one-job rule and both lanes report garbage.
- Re-verify every gate yourself after a run (`tsc`, tests, build) before pushing or merging; the CLI's summary is a claim.

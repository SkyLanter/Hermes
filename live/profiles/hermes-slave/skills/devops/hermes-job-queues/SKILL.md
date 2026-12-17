---
name: hermes-job-queues
description: "Use when managing Hermes games/marketing job queues."
version: 1.0.0
author: Hermes Agent
license: MIT
platforms: [windows]
metadata:
  hermes:
    tags: [ops, jobs, windows, runner]
    related_skills: [delegated-todo-runs, retard-slack-comm]
---

# Hermes Parallel Job Queues

## When to Use

Operating or repairing the local parallel job queues under `C:\hermes\home\jobs\`
(the `games` queue and `marketing-dec14` queue): checking what is running, pausing or
renumbering briefs, requeuing failed or empty jobs, restoring missing briefs from Slack
threads, applying or lifting a global no-new-jobs hold, or confirming provider routing for queue work.

Queueing NEW work goes through the device router (`C:\AI\shared\jobs\queue\`, see
`references/device-router-queue.md`): it replaced the old `C:\hermes\home\jobs\` runners for
new briefs, which now only finish what they already have.

## Procedure

1. **Read live state before changing anything.** In the queue directory read `status.txt`
   and tail `runner.log`; list the matching `briefs\` files and `.done` / `.result.md`
   markers. Check running processes if the status is stale. Other sessions may be editing
   the same queue; do not fight their active jobs.
2. **Pause without editing the runner:** move the brief into `briefs\paused\`.
   The runner scans only top-level briefs (non-recursive), so a subfolder removes it from
   scheduling while preserving the text. Do not delete the brief.
3. **Renumber a brief completely:** change every job-number token, the local port
   (`8940 + job number` for games), and any result/output folder paths that embed the old
   number; save under the new filename in `briefs\paused\`. Verify with `grep` that the old
   number/port is gone and no active job owns the new number/port.
4. **Requeue a finished job:** remove `<job>.done`, rename the slug result (`<slug>.result.md`) to a timestamped `.bak-*` file, remove `<job>.log`, `<job>.err.log` and `<job>.attempts`, and append a short `REVISION` note to the source brief if the rerun must change anything. The runner rebuilds its prompt from the brief on each run; `prompts\*.prompt.txt` are generated artifacts, not the source of truth.
   - **Why `.attempts`:** the runner ends retries when a `.done` marker exists and allows only two attempts total; leaving the old `.attempts` file (value 2 after a failed pair) means the first new failure goes straight to FAIL-FINAL. Delete it for a full two-attempt run.
   - **Clean-start requeue of a failed/partial job:** a job can carry a `.done` marker (`exit=130`, model-wait timeout) and a stub `<slug>.result.md` with no build. For a genuine clean start, move the partial output folder `out\<slug>` aside to `out\_superseded-exit130-<slug>-<timestamp>` (archive, never delete) so the new run does not resume from half-written files, then remove the state files above. The runner does not create `out\<slug>` from state; the new job recreates it on start.
5. **Restore a missing brief from its Slack thread:** fetch the thread with
   `conversations.replies`, collect the numbered `brief, part n/m` messages in order, strip
   the Slack label line and `Sent using` footer, join with newlines, apply any later
   correction message, and write the expected filename in `briefs\`. Re-check the job number,
   port, acceptance threshold and forbidden stale clauses before saving.
6. **Confirm a job actually started, not that it was requested:** verify a running process
   (status/runner.log/PID), its brief and its log/output file. A message in Slack or a
   half-finished planning log does not prove a job exists; if none is present, report
   `not started` with the evidence.
7. **Provider rule:** never use Nebius. Confirm from the refusal-router log's latest
   `loaded v2.0-round-robin` line (chain `[openkodo, opencode_go, commandcode]`, `rotation_mode: round_robin`)
   and that there are no Nebius call/failover lines after that load time. The router rotates the chain start per
   call via a shared counter (`plugins\refusal-router\rotate-state.txt`), so three equal PRIMARY-OK counts mean
   the load is spread; after a plugin edit reload with `python C:/hermes/home/cache/scratch/reload_router_plugin.py`.
   The Hermes active-model label may still be the Nebius trigger model because the router intercepts it; that is
   interception, not a Nebius call.
8. **Lessons gate for games work:** `games\GAME-QUALITY-LESSONS.md` is the canonical append-only
   lessons file (rules R1-R9; encoded in the `game-quality-lessons` skill). Every new brief and
   G-FIX brief must open with `FIRST read C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md and
   obey every rule.` The runner prompt injects that file and asks the job to append one lesson
   line; the runner itself auto-appends a line via `Add-Lesson` on END/FAIL/FAIL-FINAL/killed and
   missing-result exits. Keep those hooks and the preface intact when editing briefs, the spec,
   or `parallel-runner.ps1`. `kit\qa-headless.js` enforces the measurable gates (5 viewports,
   <12 px wide-screen canvas+DOM text, `?debug=1` overlay on/off).
9. **Restarting a runner to load script edits:** PowerShell loads the script at start, so
   edits to `parallel-runner.ps1` do nothing until the runner process is restarted. Stop only
   the runner PID (`Stop-Process -Id <runnerPid> -Force`; find it by `Win32_Process` command
   line `parallel-runner.ps1 -Name games`), never the `hermes chat` job processes — killing
   those kills in-flight jobs. Start hidden with
   `Start-Process powershell -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-WindowStyle','Hidden','-File','C:\hermes\home\jobs\parallel-runner.ps1','-Name','games' -WindowStyle Hidden`
   then confirm `ADOPTED running job ...` lines in `runner.log` and that the new pid is alive.
10. **Global no-new-jobs hold ("finish what's queued, add nothing new"):** do NOT create
   `<queue>\STOP` — STOP blocks pending briefs from starting too, and exits the runner when nothing
   is running, which violates "finish queued jobs, don't stop the runners". Instead: leave both
   runner PIDs alive, check whether any generator brief (a `backlog-builder` brief whose job is to
   write 12 new briefs/concepts) is running or pending, move any such brief to `briefs\paused\`,
   and confirm the actual pending/running lists with a script (not a guess). Record the hold as
   `C:\hermes\home\jobs\HOLD-NO-NEW-JOBS.txt` plus a vault note `06-SYSTEM/job-queue-hold.md` and a
   daily-note line, so future sessions don't re-queue backlog builders. Lift only when Boss/Retard
   says resume, then requeue a backlog-builder brief.

## Device-router queue — default path for all new work

New work (games, research, anything) is a `.md` brief dropped in `C:\AI\shared\jobs\queue\`.
Full mechanics: `references/device-router-queue.md`.

1. **Header lines first, within the first 12 lines:** `title: ...`, `difficulty: hard|easy`,
   `review: yes|no`, `notify: yes`. The dispatcher regex-scans only those lines; `difficulty`
   must be literally `hard` or `easy` (else a keyword fallback decides), and `review` defaults
   to yes for hard / no for easy. Game briefs still open with the lessons gate line.
2. **The router picks the machine, never you:** nuc first while its RAM < 80%, otherwise
   hard -> scar then acer, easy -> acer then scar (85% gate). The model is picked per machine by
   the refusal-router chain `[openkodo, opencode_go, commandcode]`; never Nebius.
3. **The job folder is where the result goes:** the worker runs `hermes -z` in
   `C:\AI\jobs-local\<job-key>\` and expects `result.md` there. Tell the brief to write that
   file AND copy it to `C:\hermes\home\jobs\games\<name>.result.md` when the games pipeline
   reads it there. `C:\hermes\home\jobs\games\` is synced across nuc/scar/acer, so any device
   can edit `out\<game>`.
4. **One game, one Slack thread:** if the game already has a thread ts in `game-pipeline.md`
   or a prior job's brief, reuse it in the new brief (do not open a second thread for the same
   game); otherwise post the job card with `hermes send --json --to slack:C0CQTK01328 "..."` and
   use the returned `message_id` as the thread ts. Put `slack:C0CQTK01328:<ts>` in the brief as
   the job's thread and require START now, PROGRESS at least every 10 minutes and RESULT at the
   end via `hermes send -q --to slack:C0CQTK01328:<ts>` with a literal `<@U0CQLRR2GUT>` mention.
   Confirm replies with `conversations.replies` (token in the header only). Dispatcher
   START/DONE posts are top-level, not in the thread.
5. **Verify intake, do not assume:** dispatcher polls every 15 s, consumes the queue file and
   logs `QUEUED <id> difficulty=... review=...` then `START <id> on <device> (key <key>...)` in
   `C:\AI\device-router\dispatcher.log`; live state in
   `C:\AI\shared\jobs\<id>\status.json` (`state: running`) and
   `\shared\jobs\device-router-status.json`; the work dir `C:\AI\jobs-local\<key>__a1\` holds
   `brief.md` + `work\`. Report the job id and device from that evidence.
6. **Review gate:** `review: yes` calls local `claude --model opus` after DONE and parks at
   `needs-review` when it prints `Not logged in`; reviews in this setup are delivered by the
   external `opus-box` reviewer (dispatcher logs `REVIEW <id> by opus-box: N/10`, writes
   `review.md` / `review-external.done.md`). Check the log for `by opus-box` before reporting
   scores as blocked; queue anyway when asked and state which review path is active. A follow-up
   brief must paste the prior reviewer's notes itself — non-nuc workers cannot read
   `C:\AI\shared\jobs\<id>\review.md`.
7. **Follow-up / polish-pass briefs:** start from the existing build folder, name the prior Opus
   score and the new target, and require measurable proof (geometry probes for layout defects at
   named viewports, screenshots retaken on the final build, a self-score per internal loop,
   `result.md` standalone, playable build copied into the job folder, exact qa-headless duration,
   one lessons line in the brief's exact format, progress line every 10 min). See
   `game-quality-lessons` for the game-brief checklist.
8. **Hold artifacts:** `C:\hermes\home\jobs\HOLD-NO-NEW-JOBS.txt` + vault
   `06-SYSTEM/job-queue-hold.md`. When lifting a hold, rewrite both (status: lifted) with the
   current queue rules; read both before queueing anything new.
9. **Compression thresholds differ hard vs easy:** hard jobs run under the cloned `hard`
   Hermes profile (`worker.py` adds `-p hard` before `-z`), whose `config.yaml` sets
   `compression.threshold_tokens: 256000`; easy jobs and normal chat stay on the default
   profile at `128000` (`compression.tail_mode: legacy` on both; Hermes has no `normal` mode).
   Never try to pass the threshold through `HERMES_MANAGED_DIR`: `hermes -z` runs through the
   gateway and the gateway strips `HERMES_*` env from client sessions. Verify in `worker.log`
   START lines: `difficulty=hard profile=hard compression_threshold_tokens=256000` vs
   `difficulty=easy profile=default compression_threshold_tokens=128000`; new jobs pick up
   the profile, already-running jobs keep their old threshold until relaunched. The
   `post-compression-reread` plugin blocks job tools after a compaction until `progress.md`
   (or `brief.md`+`result.md`) and the lessons file are read; it identifies job sessions by
   cwd in `state.db` (job cwd is `C:\AI\jobs-local\<key>\work`). Restarting the worker (kill
   pid in `worker.pid`, relaunch detached via `Win32_Process.Create`) adopts running child
   jobs (`ADOPT` lines in worker.log), so it is safe while jobs run.
10. **Global device-router pause:** create `C:\AI\shared\jobs\PAUSED` (JSON) and leave
   `queue\` untouched. A dispatcher only honours it after the pause-aware code is installed
   and restarted on that machine; patch every device's dispatcher (mechanics in
   `references/device-router-queue.md`). Pause in-flight jobs only at a quiet write window;
   verify each stopped job's `status.json` shows `state: paused`, its current `key`, and
   `attempt`.

## Pitfalls

- **Keep `.ps1` scripts pure ASCII.** Windows PowerShell 5.1 parses a BOM-less UTF-8 script
  using the ANSI code page; a non-ASCII character such as an em dash inside a string breaks
  the whole file's parse (`Unexpected token '{'`, `Missing closing ')'`). Replace non-ASCII
  punctuation with `-`/plain quotes and validate before launch with
  `[System.Management.Automation.Language.Parser]::ParseFile(path,[ref]$null,[ref]$errors)`.
- **A `$(if ...)` subexpression inside an interpolated string is fragile**; assign the value
  to a variable (`$tag = if (...) {...}`) before formatting.

- **Killed workers poison the failure throttle.** A bulk kill of `hermes chat` workers makes
  jobs exit `-1`; the old runner counted those as real failures and `fails30m` collapsed `effMax`
  to 1. The runner now ignores negative exit codes for `$fails` and logs a lesson line. Never
  bulk-kill `hermes chat`/runner workers while jobs are active; if the throttle already tripped,
  fix the cause and restart only the runner (it adopts running jobs) to clear the in-memory fail list.
- **Focus slot:** the runner promotes a pending `G105-G108` brief to the head of candidates when no
  focus job is running, so one focus slot sits next to G-FIX19 without changing `effMax`.
- **Playtest watcher:** `games\work\playtest-dec15\orchestrator.py` watches G-FIX19 pass markers
  (`.done` + result + `qa\report.json` pass true), runs at most 2 headless `?bot=1` playtests at once
  (helper `playtest-bot.js`: 390x844 + 1280x720 bot session ~2x70 s, then 20 fresh-context runs), and
  allows up to 2 short Hermes scorers alongside them; it drops to 1 playtest at games RAM >= 90% and
  waits at >= 95%. It writes `games\hermes-funtest-dec15.md` ranked by FUN and Slack-tags Retard once
  all 7 SHIP games are scored. Each child writes `<slug>/worker.json`; the orchestrator adopts live
  children on restart, so stopping only the orchestrator PID is safe and a second copy must not be
  started without that adoption (it would duplicate an active scorer/playtest). Cap the scorer prompt
  to <=4-5 screenshots and 1-2 short code greps; otherwise a score takes 6+ minutes per game.
- **Effective concurrency is not the number in `concurrency.txt`.** The runner computes
  `effMax = max(1, configured - failures in the last 30 minutes)` with the failure list held
  in memory. A wave of exits throttles the queue even when RAM is fine; check `status.txt`
  before expecting a queued job to start or before changing concurrency.
- **Pending briefs are taken in alphabetical order.** Zero-padded numeric prefixes sort ahead
  of larger-numbered briefs; another batch can sit in front of the job you expect. Confirm
  the pending list rather than promising which job is next.
- **Moving a brief out of `briefs\` also cancels its pending retry**, because retries still
  require an existing top-level brief on the next scan.
- **A requeued brief is not started until RAM drops below the gate.** `status.txt` keeps only
  the `running=[...]` list, so a requeued job that is absent from it is pending, not lost. Check
  `status.txt` (`RAM X% >= limit%` shows why nothing started) and `runner.log` for `START <job>`
  before reporting it as started. When a focus job (G105-G108) is already running, the focus-slot
  promotion is occupied and other requeued focus briefs wait for normal slots or the RAM gate.
- **Games jobs exiting 130 with "Operation interrupted: waiting for model response (~60x s)" are turn-liveness aborts, not RAM-gate kills.** The runner's RAM gate only blocks new starts; it never kills a running job (only the per-job `$TimeoutMin` does). The 600s default `agent.turn_liveness.timeout_s` in config.yaml force-interrupts a turn whose single API call makes no progress for 600s - a refusal-router call failing over across 3 providers (185s each + all-limited waits) can exceed that. Fix with `hermes config set agent.turn_liveness.timeout_s 1800` (file tools refuse to edit config.yaml); it is read per new job process, so running jobs keep the old limit until relaunched. Requeue the 4 FAIL-FINAL jobs per step 4 (move `.done`/`.attempts`/logs, archive `out\<slug>`), then confirm in `status.txt`/`runner.log`.
- **Use real filesystem walks for bulk text edits on Windows.** Calling `grep` via
  `subprocess` from Python can raise `WinError 5`; use `os.walk` in Python or the shell
  `grep -rl` command when replacing names across job trees.
- **Do not edit game builds while their fix jobs are actively rewriting them.** Read-only
  marketing jobs are safe, but concurrent playtests or QA against builds being patched can
  read half-written files.
- **`STOP` is not a queue hold.** Creating `<queue>\STOP` stops the runner from starting queued
  briefs and makes it exit once nothing is running, so it cannot be used for "let the queue drain";
  for a no-new-briefs hold, block the generator (backlog-builder) briefs only and leave the runner up.
- **Pending/running sets drift from `status.txt` snapshots.** Compute them per queue with Python:
  `done = {basename(p)[:-5] for p in glob('*.done')}`, `running` from `status.txt`'s
  `running=[...]`, and `pending = [b for b in briefs if job not in done and job not in running]`.
  A backlog-builder job can already be `.done` — check before saying it must be paused.
- **Never echo `.env` tokens** when calling Slack or other APIs from a queue script; pass
  credentials only in request headers and print only status codes or counts.
- **One-shot job sessions cannot be paused by gateway steering.** `hermes -z` job sessions are
  not live TUI sessions: `session.active_list` is empty for them and `session.steer` /
  `session.interrupt` do not reach them. Pause via the `PAUSED` flag plus the dispatcher, wait
  for the job's work directory to have no writes for 20-30 s, then stop only that job's process
  tree with `taskkill /T /F /PID <pid-from-state-key.json>`. The paused dispatcher converts the
  worker exit to `state: paused`; never kill the worker or gateway. A job that reaches DONE
  naturally while paused stays `needs-review` (review is skipped) - report it as completed, not
  paused.
- **Cancel background stop-watchers when a STOP/cancel message arrives.** A watcher loop that
  kills a job after a quiet period keeps running when the turn is yielded to background on a
  new message. Poll/kill every background watcher first, confirm no managed job PID remains,
  then answer with exactly what changed. Never leave a time-delayed kill loop armed after STOP.

## References

- `references/queue-runner-mechanics.md` — runner field formulas, retry/result paths and
  read-only inspection snippets.
- `references/device-router-queue.md` — device router: brief header parsing, routing gates,
  per-job Slack threads, review gate, shared-folder/ssh checks.

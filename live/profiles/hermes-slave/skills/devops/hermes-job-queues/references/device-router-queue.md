# Device-router queue (`C:\AI\shared\jobs\queue`)

Distributes new Hermes work across nuc (local), scar and acer. Use this instead of the old
`C:\hermes\home\jobs\` runners for every new brief.

## Layout

- Intake: `C:\AI\shared\jobs\queue\` — drop `.md` briefs; the dispatcher unlinks the file on intake.
- Job record: `C:\AI\shared\jobs\<job-id>\` with `brief.md`, `status.json`, `result.md`,
  `output.txt`, `usage.json`, optional `review.md`; id = `%Y%m%d-%H%M%S-<sanitized-stem>`.
- Runtime: `C:\AI\device-router\` — `dispatcher.py` (nuc), `worker.py` (each device),
  `config.json`, `dispatcher.log`, `dispatcher-state.json`, `heartbeat.json`, `inbox/`, `state/`.
- Per-machine work dir: `C:\AI\jobs-local\<job-key>__a<n>\` (job runs `hermes -z` there).
- Live status: `C:\AI\shared\jobs\device-router-status.json`.

## Brief header (first 12 lines)

```
title: <one line>
difficulty: hard|easy
review: yes|no
notify: yes
```

- Parsed with `^\s*(difficulty|review|notify|title)\s*:\s*(.+?)\s*$` over the first 12 lines.
- `difficulty` other than `hard`/`easy` falls back to a keyword scan (hard keywords -> hard, else easy).
- `review` truthy values: yes/true/1/opus; default yes when hard, no when easy. `notify` default yes.
- Game briefs still open with `FIRST read C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md and obey every rule.`

## Routing (`config.json`)

- nuc is primary and takes any job while its RAM is under `ram_gate_pct` (80%). Over the gate:
  `difficulty_map: {hard: [scar, acer], easy: [acer, scar]}` at their 85% gates. `max_retries` 2,
  `offline_requeue_s` 90, `job_timeout_min` 240, poll 15 s (5 s busy), 20 s settle between launches.
- Model choice is NOT made by the dispatcher: each machine's refusal-router plugin serves the
  active model call from `[openkodo, opencode_go, commandcode]`. Never Nebius.
- Kill switches: `config.json "enabled": false`, `C:\AI\device-router\STOP` (dispatcher),
  `C:\AI\device-router\WORKER-STOP` (worker).

## Per-job Slack thread

- One game = one thread. Before creating a new thread for a follow-up job (polish pass 2,
  review-fix round, G-FIX), check the game's existing thread ts in `game-pipeline.md` (or the
  prior job's `brief.md`). If one exists, put that ts in the new brief so the job posts its
  START/PROGRESS/RESULT there instead of opening a second thread for the same game; confirm it
  with `conversations.replies` first that the thread is the game's and still active.
- New game / first job: root post `hermes send --json --to slack:C0CQTK01328 "<job card>"`
  returns JSON with `message_id` — that value is the thread ts.
- Put `slack:C0CQTK01328:<ts>` in the brief and require START immediately, PROGRESS at least
  every 10 min, RESULT at the end, each sent with
  `hermes send -q --to slack:C0CQTK01328:<ts> "<@U0CQLRR2GUT> [<Game> ...] ..."`.
- Verify replies with `conversations.replies?channel=C0CQTK01328&ts=<ts>`; read
  `SLACK_BOT_TOKEN` from `C:\hermes\home\.env` only into the Authorization header, never print it.
- The dispatcher's START / still-running / DONE / REVIEW posts go top-level to the channel.

## Review gate

- `review: yes` runs `claude --model opus` when the job reaches DONE (pass_score 8, max_loops 2).
- If local Claude is not logged in the job first parks at `needs-review`
  (`REVIEW opus unavailable ... Not logged in · Please run /login`), but in this setup reviews are
  delivered by the external `opus-box` reviewer: the dispatcher then logs
  `REVIEW <id> by opus-box: N/10 -> <state>` and writes `review.md` (round notes +
  `SCORE: N/10`, plus `review-external.done.md` in the job folder) which can trigger a review-fix
  requeue of the same job. Check the dispatcher log for `by opus-box` before telling anyone scores
  are blocked; probe `claude -p "reply with OK" --model opus` only to know which path a NEW job
  will take, and say so plainly in the queue confirmation rather than refusing to queue.
- The reviewer often cannot open screenshots/build artifacts — that is why the brief must make
  `result.md` stand on its own (numbers, file paths, screenshot list) and copy the build into the
  job folder.

## Global pause (`C:\AI\shared\jobs\PAUSED`)

- Flag file: `C:\AI\shared\jobs\PAUSED` (JSON: `paused`, `at`, `at_iso`, `reason`, `by`).
  Create it, leave every `<queue>/*.md` file in place, and do not start jobs while it exists.
- **Dispatcher code must know the flag.** Set `PAUSED = SHARED / "PAUSED"` and add:
  - `intake`: return before scanning `queue\` when `PAUSED.exists()`.
  - `requeue`: route to `pause_job(c, j, why)` instead of requeueing while paused.
  - `collect`: when a job/worker is missing while paused, skip offline/vanished requeue; when a
    worker reports `state == "running"`, skip stall/timeout kills; when it leaves `running`, pull
    results, then call `pause_job` before the DONE / needs-review / requeue branches.
  - `pause_job`: set job `state: paused`, `paused_at`, `paused_reason`, `ended`; clear
    `review_loop_pending`; mark the current attempt `paused`; append a `paused` history event;
    write `status.json` and notify the thread.
  - `tick`: skip reconcile/intake/check_drops/review and new launches while paused; still run
    `collect`; exclude paused from `active`.
- `python -m py_compile dispatcher.py`; restart only the dispatcher (stop dispatcher PID, run the
  Startup `AI-device-router-dispatcher.vbs`, confirm the new PID and `dispatcher started pid=`).
  Patch every device's dispatcher - the shared flag alone does not stop unpatched dispatchers.
- **Pause a running job:** one-shot `hermes -z` sessions are not steerable over the gateway WS.
  Wait for the job's work dir to have no file writes for 20-30 s, then stop only that job's PID
  tree from `C:\AI\device-router\state\<key>.json` (`taskkill /T /F /PID`). The paused
  dispatcher records `state: paused`, `paused_reason: ... worker state=failed exit=1`, keeping
  the current attempt key. Never stop the worker or gateway; record the last write file/time so
  the stop point is honest. A job that finishes on its own stays `needs-review`.
- **Resume:** remove `PAUSED` only when instructed; paused jobs do not auto-resume and need a
  deliberate requeue/new attempt. Review remains skipped while paused.

## Shared folders and ssh checks

- `C:\hermes\home\jobs\games\` (out/, kit/, lessons) is synced across nuc/scar/acer, so a job on
  any device can edit a game folder.
- `C:\AI\shared\jobs\<job-id>\` (brief.md, review.md, result.md) is NOT part of the job's shared
  world on scar/acer: a follow-up brief must be self-contained. Read the previous job's
  `review.md` / `result.md` and paste the reviewer's notes (with the prior score and the new
  target) into the new brief instead of pointing at a path only nuc can see.
- Confirm intake from three places: `dispatcher.log` (`QUEUED <id> difficulty=... review=...`
  then `START <id> on <device> (key <key>, ... RAN ...)`), `\shared\jobs\<id>\status.json`
  (`state` "running", `history` start event), and the work dir
  `C:\AI\jobs-local\<key>__a1\` containing a non-empty `brief.md` + `work\/`.
- Update `C:\AI\shared\jobs\game-pipeline.md` in the same turn you queue: swap the in-flight
  table row (job id, stage/target, brief name, thread ts), update the game's Stage 3 line, and
  add a dated note at the end. For a game, reuse its existing thread ts in that row.
- Check a remote file with `ssh -n <host> 'cmd /c dir C:\hermes\home\jobs\games\out\<slug>'`.
  Keep the Windows command in one single-quoted string. Prefer `cmd /c type` / `cmd /c findstr`
  for simple reads; avoid `powershell -Command "... $var ..."` over ssh because `$` is expanded
  or stripped by the outer bash/ssh quoting. For complex checks, write a `.ps1` on the host or
  pipe it via stdin, and do not chain `&` in PowerShell (use `;`).
- Tell jobs to write `result.md` in their job folder (worker prompt names the path) and copy it to
  `C:\hermes\home\jobs\games\<name>.result.md` when the games pipeline expects it there.

## Old runners

- `C:\hermes\home\jobs\` runners finish only what they already have; add no briefs to them.
- Hold files: `C:\hermes\home\jobs\HOLD-NO-NEW-JOBS.txt` and vault
  `06-SYSTEM\job-queue-hold.md` (status: lifted when a hold ends).

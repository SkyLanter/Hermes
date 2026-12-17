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
  Keep the Windows command in one single-quoted string; nesting `powershell -Command "... $var ..."`
  inside ssh quoting fails on the inner quotes.
- Tell jobs to write `result.md` in their job folder (worker prompt names the path) and copy it to
  `C:\hermes\home\jobs\games\<name>.result.md` when the games pipeline expects it there.

## Old runners

- `C:\hermes\home\jobs\` runners finish only what they already have; add no briefs to them.
- Hold files: `C:\hermes\home\jobs\HOLD-NO-NEW-JOBS.txt` and vault
  `06-SYSTEM\job-queue-hold.md` (status: lifted when a hold ends).

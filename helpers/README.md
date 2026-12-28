# helpers/job_report_gate.py

Workflow helper for job reports, watcher alerts and the job board. Stdlib Python only
(no packages), unittest tests in `helpers/tests/`. Python on purpose: the callers are
the existing Python Hermes helper scripts and vault note writers, and a Rust port would
add a build step and a second state format for one pure-text helper.

## What it does

1. **One plain report per job.** `summarize_job(job_dir)` reads `brief.md`, `result.md`
   and `done.json` and builds one short plain-word message for the main chat:
   finished, failed or blocked, with the reason. `ReportGate.send_job_report` records the
   job id in the state file and refuses a second send for the same job, even after a
   restart and even after 24 hours.
2. **24 hour alert dedupe.** `ReportGate.send_alert(key, message)` sends an alert at most
   once per 24 hours for the same key, and also suppresses the same words under a
   different key inside 24 hours. After 24 hours the alert is allowed again. Windows
   older than 24 hours are pruned from the state file. Callers that deliver later (the
   wake triage layer) ask first with the read-only `check_alert(key, message)` and mark
   the send with `record_alert(key, message)` when it is really delivered, so the 24h
   window starts at delivery and this gate stays the one owner of dedupe state.
3. **Promises become job board rows.** `find_promises(text)` finds promise lines in a
   report: bullets under a `## Promises` heading, lines with a marker (`Promise:`,
   `Follow up:`, `Next step:`, `Will do:`), and sentences that commit with `will ...`.
   `add_promises_to_board(jobs_path, promises)` appends one row per new promise in the
   `vault/JOBS.md` table shape with ID, Goal, Owner, Status, Updated, Due, Next check,
   Needs Boss?, Next step, Proof. `owner:`, `due:` and `next check:` inside the promise
   line override the defaults. Running it again never adds the same promise twice.

Plain-word rule: every message and board cell goes through `clean_plain`, which removes
em and en dashes, Windows and Unix file paths, and job/work ids. `is_plain(text)` checks
the result.

## CLI

```
python helpers/job_report_gate.py report --job-dir DIR --state state.json
python helpers/job_report_gate.py alert --key KEY --message TEXT --state state.json
python helpers/job_report_gate.py promises --result-file result.md --jobs JOBS.md \
    --owner orchestrator --due 2026-12-27 --next-check 2026-12-28
```

Each command prints one JSON object. `report` and `alert` print the decision
(`send` true or false, plus the reason). `promises` prints how many promises were found
and which row ids were added. Pass `--now 2026-12-26T02:15:00-08:00` to pin the time.

## State file

```
{"schema": "hermes-report-gate/1",
 "reports": {"<job id>": "<iso PT>"},
 "alerts": {"<alert key>": "<iso PT>"},
 "alert_hashes": {"<sha256 prefix>": "<iso PT>"}}
```

Writes are atomic (temp file then replace) so a crash cannot leave a half state file.
This helper only decides and records; it sends nothing to Slack or any chat by itself.

## Tests

```
python -m unittest discover -s helpers/tests -p "test_job_report_gate.py" -v
```

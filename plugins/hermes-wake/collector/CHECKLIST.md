# Wake collector coverage checklist

Machine-checked by `cargo test --offline --test checklist` (every snapshot path below must resolve in a real collected snapshot, every collector function must exist in `src/collect.rs`, and every required watcher field keyword must appear).

| Group | Watcher field | Snapshot path | Collector function | Source | Notes |
|---|---|---|---|---|---|
| core | PRs open list and draft flag | `prs.items` | `collect_prs` | gh pr list -R <repo> --state open --json number,title,isDraft,state,mergeStateStatus,url (repos from config pr_repos; pr_json_file for offline/test) | strict superset of watcher PRS line: adds title, state, merge status, url, sorted by repo then number |
| core | TO file size | `to.bytes` | `collect_to` | C:/AI/slime-mold/mold-polish/TO-HERMES.md (config to_file) | existing watcher TO; plus lines, sha256, last_line |
| core | TO file tail | `to.last_line` | `collect_to` | same file | extra for smart filter; missing file -> present=false, no crash |
| core | devices on/off | `devices.devices` | `collect_devices` | C:/AI/shared/jobs/device-router-status.json devices{} | per device: name, online, status, detail, ram_pct; sorted by name |
| core | devices file freshness | `devices.age_bucket` | `collect_devices` | device-router-status.json at field (fallback mtime) | fresh/aging/stale/missing bucket, no raw age so quiet ticks stay identical |
| core | router queued jobs | `router.queued` | `collect_router` | device-router-status.json queued, queued_jobs, waiting_long, scar_busy_flag, enabled | existing watcher router fields |
| core | router freshness heartbeat | `router.heartbeat.age_bucket` | `collect_router` | C:/AI/device-router/heartbeat.json at (unix float) and running/ram/busy flags | brief: devices plus router freshness; age bucket |
| core | router freshness status file | `router.status_file.age_bucket` | `collect_router` | device-router-status.json at field | fresh/aging/stale/missing; router_running combines both |
| core | cron list | `cron.items` | `collect_cron` | <HERMES_HOME>/cron/jobs.json (fallbacks in config) | id, name, schedule, enabled, paused, deliver, monitor, last_status; sorted by id |
| core | cron counts | `cron.count` | `collect_cron` | same cron jobs.json | count and enabled_count |
| board | JOBS board rows | `job_board.rows` | `collect_job_board` | HermesVault/Hermes/JOBS.md markdown table | id, goal, owner, status, updated, due, next_check, needs_boss, next_step, proof, malformed, closed |
| board | JOBS board flags | `job_board.flags` | `collect_job_board` | computed from JOBS.md rows against today PT | stale, overdue, check_due, blocked_without_next_step, malformed_row |
| board | JOBS board size | `job_board.bytes` | `collect_job_board` | HermesVault/Hermes/JOBS.md size | existing watcher printed JOBS size |
| board | JOBS board hash | `job_board.sha256` | `collect_job_board` | HermesVault/Hermes/JOBS.md sha256 | existing watcher hashed JOBS.md so a status-only edit still wakes the watcher |
| goals | GOALS size | `goals.bytes` | `collect_goals` | C:/hermes/home/GOALS.md (candidate paths in config) | existing watcher GOALS size; missing on a worker -> present=false |
| goals | GOALS items | `goals.items` | `collect_goals` | same GOALS.md | headings and bullets for the wake prompt |
| manager | manager results | `orchestrator_results.items` | `collect_orchestrator_results` | C:/AI/orchestrator-home/orchestrator/RESULTS-FOR-HERMES.md (candidates) | last 10 ## entries with id, title, Verdict line |
| manager | manager results alias | `manager_results.items` | `collect_orchestrator_results` | identical alias of orchestrator_results | compat with watcher key name orchestrator_results |
| fleet | fleet refresh | `fleet_refresh.updated_text` | `collect_fleet` | <HERMES_HOME>/memories/FLEET.md (candidates incl vault mirror) | Updated line, bots, schedules, active recurring, router line |
| fleet | fleet freshness | `fleet_refresh.updated_age_bucket` | `collect_fleet` | parsed Updated timestamp vs now | fresh/aging/stale bucket |
| extra | wake note presence and sections | `wake_note.present` | `collect_wake_note` | HermesVault/03-NOTES/HERMES-WAKE-NOTE.md | has_priorities, has_tasks, has_background_qol, has_last_session_notes, counts; corrupt UTF-8 tolerated |
| extra | latest job results | `latest_results.items` | `collect_latest_results` | C:/AI/shared/jobs/*/result.md newest N (config latest_results_max) | job, path, mtime, bytes, verdict; sorted newest first |
| extra | Claude limits | `limits.claude.five_hour_used` | `collect_limits` | HermesVault/Hermes/Memory/live/claude-limit-nuc1.txt | read_at_pt, 5h/weekly used and reset times, age bucket; missing tolerated |
| extra | OpenCode limits | `limits.opencode.present` | `collect_limits` | optional limits file candidates (config limits_opencode) | if no local file exists, present=false with error missing |
| extra | nudge inbox latest | `nudges.inbox_latest` | `collect_nudges` | C:/AI/orchestrator-home/orchestrator/inbox (candidates) | latest handoff file, count, mtime bucket; results latest job alias |
| health | source presence map | `sources` | `build_sources` | all configured paths | name, path, present, error per source |

Required 15-min watcher fields: PRs, TO file, devices, router freshness, cron list, JOBS board flags, GOALS, manager results, fleet refresh.

Required extra wake fields: wake note, latest job results, Claude limits, OpenCode limits, nudge inbox, source presence.

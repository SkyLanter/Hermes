# Watcher field coverage checklist (integrated package)

Every field the 15-minute proactive watcher snapshot covers, mapped to the staged package:
- collector: full Rust snapshot path (see collector/CHECKLIST.md, machine-checked by cargo).
- engine: key present in wake_engine.builtin_snapshot fallback (machine-checked by unittest).

| # | Watcher field | Collector snapshot path | Engine builtin key | Collector checklist | Engine key present |
|---|---|---|---|---|---|
| 1 | PRs | `prs.items, prs.count` | `prs` | PASS | PASS |
| 2 | TO file | `to.bytes, to.lines, to.sha256, to.last_line` | `to` | PASS | PASS |
| 3 | devices | `devices.devices, devices.devices[].online/ram_pct` | `devices` | PASS | PASS |
| 4 | router freshness | `router.heartbeat.age_bucket, router.status_file.age_bucket` | `router_freshness` | PASS | PASS |
| 5 | router queue | `router.queued, router.waiting_long, router.scar_busy_flag` | `router` | PASS | PASS |
| 6 | cron list | `cron.items, cron.count` | `cron` | PASS | PASS |
| 7 | JOBS board flags | `job_board.flags, job_board.rows, job_board.sha256` | `job_board` | PASS | PASS |
| 8 | GOALS | `goals.bytes, goals.items` | `goals` | PASS | PASS |
| 9 | manager results | `manager_results.items (alias orchestrator_results.items)` | `manager_results` | PASS | PASS |
| 10 | fleet refresh | `fleet_refresh.updated_text, fleet_refresh.updated_age_bucket` | `fleet_refresh` | PASS | PASS |
| 11 | wake note | `wake_note.present, wake_note.has_priorities/has_tasks/has_background_qol/has_last_session_notes` | `wake_note` | PASS | PASS |
| 12 | latest results | `latest_results.items` | `latest_results` | PASS | PASS |
| 13 | limits (Claude/OpenCode) | `limits.claude.five_hour_used, limits.opencode.present` | `limits` | PASS | PASS |
| 14 | nudges | `nudges.inbox_latest, nudges.results_latest_job` | `nudges` | PASS | PASS |
| 15 | sources | `sources[]` | `sources` | PASS | PASS |

WATCHER_FIELDS=15 rows=15 all_pass=True

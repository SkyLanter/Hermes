# wake-collector (staged only, NOT live)

Host-agnostic snapshot collector for the Hermes wake plugin (Phase 1 piece of job
o-9d9a07f29bba-p1s3, work id W-20261225-201230-76026f). Staged inside the job folder;
nothing live was changed and no running job file was touched.

## What it is

A std-only Rust binary that reads the same state sources as the live 15-minute
proactive watcher (`proactive_state.py` on NUC 1) plus the extra fields the wake
plugin needs, and prints one deterministic JSON snapshot.

No external crates. Rust 1.100.1. Read-only: it never writes outside its own `--out`
file and never calls anything that changes state. `gh pr list` is the only network call
and only when `allow_network` is true and no `pr_json_file` override is set.

Strict superset of the 15-minute watcher fields:
- PRs: open PR list per repo with draft flag, state, merge status, url
- TO file: bytes, lines, sha256, last line
- devices: per device online/offline, detail, ram_pct
- router: queue fields plus heartbeat and status-file freshness buckets
- cron list: from `<HERMES_HOME>/cron/jobs.json`
- JOBS board: rows, size, sha256, and flags (stale, overdue, check_due,
  blocked_without_next_step, malformed_row)
- GOALS: bytes, sha256, heading/ bullet items
- manager results: RESULTS-FOR-HERMES.md entries with Verdict (also exported as
  `orchestrator_results` and alias `manager_results`)
- fleet refresh: FLEET.md Updated line, bots, schedules, router line, freshness bucket

Extra wake fields:
- wake note (`HermesVault/03-NOTES/HERMES-WAKE-NOTE.md`) presence, section flags,
  checkbox/task counts; corrupt UTF-8 tolerated
- latest job results: newest `C:/AI/shared/jobs/*/result.md` with verdict
- limits: Claude 5h/weekly reading from the published NUC 1 file, optional OpenCode file
- nudges: latest handoff inbox file and latest result job
- sources: per-source presence/error map so the wake filter can see degraded sources

Machine-checked coverage: `coverage/checklist.tsv` is the source of truth and
`CHECKLIST.md` is generated from it (`cargo run --offline --bin gen-checklist`).
`tests/checklist.rs` fails if any row's snapshot path does not resolve in a real
collected snapshot, if a mapped collector function is missing, or if a required
watcher field keyword disappears.

## Build and test (staged, offline)

```
cd stage/wake-plugin/collector
export RUSTUP_TOOLCHAIN=stable-x86_64-pc-windows-gnu   # NUC 2 has no MSVC link.exe
cargo build --offline
cargo run --offline --bin gen-checklist
cargo test --offline
```

On a host with a working default linker (`stable-x86_64-pc-windows-msvc` on NUC 1/NUC 3
if VS Build Tools are present) plain `cargo build --offline` works the same. NUC 2
only has the GNU target linker, which is why the env line is needed there.

## Run

Default config on the current host (paths from `HERMES_HOME` and the vault):

```
wake-collector --out snapshot.json --summary
```

With an explicit config (see `examples/config.sample.json`; relative paths in a config
resolve against the config file's folder):

```
wake-collector --config path/to/config.json --out snapshot.json --summary
```

Smart filter support:
- `stable_hash` is a sha256 over canonical stable JSON run through `hash_view`:
  it excludes `collected_at_*`, raw mtimes, `at` timestamps, heartbeat per-second
  numbers (at/ram/running), device RAM/job detail text (name + online stays),
  JOBS `today_pt`, the Claude `read_at_pt`, FLEET `updated_text`/`router_line`, and
  the file content hashes of FLEET.md and the Claude limit file (their bytes carry
  a refresh timestamp). Age is a fresh/aging/stale bucket, not raw seconds. So a
  quiet tick keeps the same hash and the hash only moves on real state changes or a
  freshness threshold crossing. Verified live on NUC2: two collections 4 s apart
  gave UNCHANGED while the router heartbeat was ticking.
- `wake-collector --compare previous.json --quiet` prints `UNCHANGED stable_hash=...`
  or `CHANGED fields=a,b`.

## Edge cases covered by tests

- quiet noise: heartbeat churn, device RAM/job text, limit read timestamp and a
  FLEET.md timestamp-only refresh do not move the hash; device offline and a bot
  state change do
- missing sources: every section still exists with `present=false` and an error; no crash
- corrupt JSON in device status, heartbeat, cron jobs, PR file; corrupt binary wake
  note, FLEET.md and result.md (lossy decode, no crash, `corrupt_utf8` flagged)
- JOBS.md with a header but no usable rows, or short/malformed rows (row flag)
- wake note with no sections yet
- determinism for the same `--now`; stable hash unchanged across seconds
- change detection reports only `goals` when only GOALS.md changes

## Real run on NUC2 (2026-12-25 20:32 PT)

`run-output/real-snapshot.json` and `run-output/real-run-summary.txt` in the job root
(also copied under `run-output/` here). On NUC 2 some NUC 1 only files are absent
(GOALS.md, TO-HERMES.md, RESULTS-FOR-HERMES.md, cron jobs.json, wake note) and the
snapshot reports them as `present=false` instead of failing. Live sources present on
NUC 2 at run time: PRs (gh, 0 open on SkyLanter/slime-mold), device-router status,
router heartbeat, JOBS.md (7 rows, 9 flags), FLEET.md (stale 21h bucket), 860 job
results (newest 5 listed), Claude limit file (5h 8.8% used).

## Shared status cache (bot, RAM and schedule reads)

Repeated status readers can share one cached snapshot instead of re-reading every
source (devices and RAM, bots, cron schedule, FLEET.md):

```
wake-collector --status-cache <cache.json> --summary
```

- Cache file schema `hermes-status-cache/1` stores `cached_at_unix`, `cached_at_pt`
  (for example `2026-12-25 20:05:00 PT`) and the full snapshot.
- First run (no cache file) collects live and writes the file.
- Any run under the max age (default 1800 s = 30 minutes, override with
  `--cache-max-age <secs>`) serves the cached snapshot with
  `cache.source=cache`, `cache.hit=true`, `cache.fresh=true` and does not run the
  source collectors.
- At 30 minutes or older (age >= max age), or with a future timestamp, the cache
  is stale: the collector runs live, rewrites the cache, and reports
  `cache.source=live` with reason `refreshed_stale_age_secs=<n>` (and similar for
  missing or corrupt cache files). A stale snapshot is never served as fresh.
- The cache is also refreshed live when the embedded snapshot schema does not
  match the collector's snapshot schema (`hermes-wake-snapshot/1`) or the stored
  `max_age_secs` is present but not a positive integer. The reader's own
  `--cache-max-age` decides freshness; the stored value is informational.
- Every served snapshot carries `cache` (source, hit, fresh, cached_at_pt,
  age_secs, max_age_secs, reason), `status_fresh` and `status_as_of_pt`, and the
  summary prints one `CACHE ...` line. `cache`, `status_fresh` and
  `status_as_of_pt` are volatile keys, so `--compare` and `stable_hash` do not
  move on cache annotation alone.
- The snapshot's own age buckets (router heartbeat, FLEET updated) are as of
  `cached_at_pt`. Readers that need a stricter live check refresh themselves or
  lower `--cache-max-age`.
- Library entry point: `status_cache::load_or_collect(cache_path, now, max_age, collect_live)`.
- Tests: `tests/status_cache.rs` (cache hit under 30 min with no live collect,
  live refresh at and after 30 min, stale never fresh, missing/corrupt/future
  timestamp refresh, PT timestamp winter and summer, CLI end to end).

## Files

- `Cargo.toml`
- `src/main.rs` CLI, `src/lib.rs`
- `src/json.rs` minimal JSON (adapted from the earlier proactive-sentinel, MIT)
- `src/sha256.rs`, `src/timept.rs` (PT/DST rules), `src/config.rs`
- `src/collect.rs` all collectors, canonical hash, changed_fields, summary
- `src/status_cache.rs` shared status cache (PT timestamp, 30 minute refresh)
- `src/coverage.rs`, `src/bin/gen_checklist.rs`
- `coverage/checklist.tsv`, `CHECKLIST.md`
- `tests/integration.rs`, `tests/checklist.rs`, `tests/status_cache.rs`, `tests/fixtures/full/...`
- `examples/config.sample.json`, `run-output/`

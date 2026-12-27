# Worker gateway and intake startup (non-elevated)

Worker hosts (NUC 2 and NUC 3) accept dispatched work only when two things are healthy:

1. the **Hermes gateway** (`gateway_state.json` fresh and `running`, pid alive, `/api/status` 200,
   pid not elevated), and
2. the **device-router worker intake** (`worker.pid` alive, `heartbeat.json` fresh, `inbox/` present,
   pid not elevated).

## Problem fixed

`scripts/admin/startup-vbs/AI-device-router-worker.vbs` launched `worker.py` with `-Verb RunAs`
(elevated). An elevated worker starts jobs from an administrative token, which broke the Hermes
CLI path (`client_elevated` failures) and forced manual restarts. The old watchdog was also a
`Highest` scheduled task.

## What is in this change

| File | Purpose |
| --- | --- |
| `scripts/admin/startup-vbs/AI-device-router-worker.vbs` | Non-elevated logon launcher. Prefers `C:\AI\device-router\worker-startup.ps1 -Mode Start`, falls back to a plain `pythonw.exe worker.py` launch. No elevated verb anywhere. |
| `scripts/admin/worker-runtime/Start-WorkerRuntime.ps1` | Readiness check + auto-repair. `-Mode Check` is read-only (safe on a live host). `-Mode Repair` / `-Mode Start` clear a stale lock/pid file only when its owner pid is dead, stop an unhealthy or elevated gateway/worker, launch them again with the current non-elevated user token, then wait for readiness. Refuses to run Start/Repair from an elevated token (exit 3, `ELEVATED-REFUSED`). |
| `scripts/admin/worker-runtime/Register-WorkerStartupTasks.ps1` | Registers `HermesGateway` and `HermesWorkerStartup` At-Logon tasks with `RunLevel Limited` + `LogonType Interactive`, and disables legacy `Highest` worker/gateway tasks (`-Apply`; dry-run with no switch). |
| `device-router/gateway_readiness.py` | Portable stdlib readiness logic + non-elevated recovery plan + CLI (`--json [--plan]`, exit 0 ready / 2 unhealthy). Knows both pid formats (`{"pid": N}` JSON and plain integer) and never clears a lock owned by a live pid. |
| `device-router/tests/test_gateway_readiness.py` | 14 unit tests: healthy/unhealthy gateway and intake, stale timestamps, stale vs live lock, JSON pid files, recovery plan contains no elevated verb, CLI exit codes. |
| `scripts/admin/worker-runtime/test_startup_harness.py` | Windows end-to-end harness with real child processes (sandbox stubs speaking the same files/HTTP as the real gateway/worker): proves non-elevated start, readiness pass, dead gateway detected and repaired, dead intake detected and repaired, and a dropped brief accepted with no manual step. Also checks the live host (NUC 2/NUC 3) gateway+worker are ready and non-elevated, and the task plan is `Limited`. |

## Readiness signals

Gateway (`%HERMES_HOME%`): `gateway_state.json` (`pid`, `gateway_state == running`, `updated_at`
within 90 s), `gateway.pid` (JSON `{"pid": N}`), `gateway.lock` (stale when owner pid is dead),
HTTP `GET /api/status` on the Tailscale IP or `127.0.0.1` port 9120.

Intake (`C:\AI\device-router`): `worker.pid` (JSON `{"pid": N}` or plain int), `heartbeat.json`
mtime within 90 s, `inbox/` directory present.

## Installing on a worker host

Run from a normal (non-elevated) PowerShell window:

```powershell
copy scripts\admin\worker-runtime\Start-WorkerRuntime.ps1 C:\AI\device-router\worker-startup.ps1
copy scripts\admin\startup-vbs\AI-device-router-worker.vbs "$env:APPDATA\Microsoft\Windows\Start Menu\Programs\Startup\AI-device-router-worker.vbs"
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\admin\worker-runtime\Register-WorkerStartupTasks.ps1 -Apply
```

`-Apply` only registers the two Limited tasks and disables legacy Highest worker/gateway tasks.
Nothing is deleted. Start/Repair always refuses an elevated token, so services cannot come back
elevated by accident.

## Verify

```powershell
# read-only live readiness check (safe while jobs run)
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\admin\worker-runtime\Start-WorkerRuntime.ps1 -Mode Check -Json
# unit tests (run anywhere)
python device-router/tests/test_gateway_readiness.py -v
# real process harness (Windows; sandboxed, does not touch live services; live host is check-only)
python scripts/admin/worker-runtime/test_startup_harness.py -v
```

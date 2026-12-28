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
| `scripts/admin/startup-vbs/AI-device-router-worker.vbs` | Manual non-elevated fallback launcher (do NOT put it in the Startup folder). Prefers `C:\AI\device-router\worker-startup.ps1 -Mode Start -SkipGatewayStart`, falls back to a plain `pythonw.exe worker.py` launch. No elevated verb anywhere. |
| `scripts/admin/worker-runtime/Start-WorkerRuntime.ps1` | Readiness check + auto-repair. `-Mode Check` is read-only (safe on a live host). `-Mode Repair` / `-Mode Start` clear a stale lock/pid file only when its owner pid is dead, stop an unhealthy or elevated gateway/worker, launch them again with the current non-elevated user token, then wait for readiness. `-SkipGatewayStart` makes it check but never stop, launch or edit the gateway, and it never removes or modifies `gateway.lock` (used by the logon worker task because `HermesGateway` owns gateway launch); with that switch it still waits up to `-TimeoutSec` for the externally owned gateway to come up, then bases `ok`/exit on the worker alone and reports the gateway state separately as `gateway_ready`. An existing `gateway.lock` whose pid cannot be parsed is retried briefly, then reported as `gateway_lock_pid_unreadable` (unknown / possibly live) and never marked stale. An elevated target process is never killed or relaunched: repair logs `stop_failed_elevated:<role>:<pid>` and skips the launch; `stopped_unhealthy_gateway` / `stopped_unhealthy_worker` is logged only after the process is confirmed gone. Start/Repair take a per-router named mutex (`Local\HermesWorkerRuntime-<hash of RouterDir>`) so concurrent Starts cannot double-launch; a second Start waits up to `-TimeoutSec` and then re-checks readiness. Child arguments are quoted per Windows `CommandLineToArgvW` rules, so paths with spaces work. Refuses to run Start/Repair from an elevated token (exit 3, `ELEVATED-REFUSED`). |
| `scripts/admin/worker-runtime/Register-WorkerStartupTasks.ps1` | Registers `HermesGateway` (single owner of gateway launch at logon) and `HermesWorkerStartup` (`worker-startup.ps1 -Mode Start -SkipGatewayStart`, repairs the intake only) as At-Logon tasks with `RunLevel Limited` + `LogonType Interactive`, and disables legacy `Highest` worker/gateway tasks (`-Apply`; dry-run with no switch). |
| `device-router/gateway_readiness.py` | Portable stdlib readiness logic + non-elevated recovery plan + CLI (`--json [--plan]`, exit 0 ready / 2 unhealthy). Knows both pid formats (`{"pid": N}` JSON and plain integer) and never clears a lock owned by a live pid: an existing `gateway.lock` whose owner pid cannot be parsed is retried briefly, then reported as `gateway_lock_pid_unreadable` (unknown / possibly live) and never marked stale. The CLI probes `GET /api/status` (stdlib HTTP, default `http://127.0.0.1:9120/api/status`, override with `--gateway-status-url`) and fails with `gateway_http_unreachable` on anything other than HTTP 200. |
| `device-router/tests/test_gateway_readiness.py` | 24 unit tests: healthy/unhealthy gateway and intake, stale timestamps, stale vs live vs unreadable lock, JSON pid files, recovery plan contains no elevated verb, CLI exit codes, CLI HTTP probe (200 ready, down/non-200 unreachable). |
| `scripts/admin/worker-runtime/test_startup_harness.py` | Windows end-to-end harness with real child processes (sandbox stubs speaking the same files/HTTP as the real gateway/worker): proves non-elevated start, readiness pass, dead gateway detected and repaired, dead intake detected and repaired, a dropped brief accepted with no manual step, the exact registered `HermesWorkerStartup` command line run through an installed copy named `worker-startup.ps1` with `-SkipGatewayStart` (worker starts, gateway not launched), an externally owned gateway that comes up a few seconds late (script waits for it, exit still 0), `-SkipGatewayStart` never deleting or modifying `gateway.lock`, an unreadable `gateway.lock` treated as unknown instead of stale, `CommandLineToArgvW` quoting edge cases (2n+1 / 2n backslashes), and an elevated target process producing `stop_failed_elevated` with no false `stopped_...` action or relaunch. Also checks the live host (NUC 2/NUC 3) gateway+worker are ready and non-elevated, and the task plan is `Limited`. |

## Readiness signals

Gateway (`%HERMES_HOME%`): `gateway_state.json` (`pid`, `gateway_state == running`, `updated_at`
within 90 s), `gateway.pid` (JSON `{"pid": N}`), `gateway.lock` (stale when owner pid is dead;
exists but pid unreadable -> retried briefly, reported `gateway_lock_pid_unreadable`, treated as
possibly live and never removed; with `-SkipGatewayStart` the lock is never removed or modified
even when its owner pid is dead), HTTP `GET /api/status` on the Tailscale IP or `127.0.0.1` port
9120 (the `gateway_readiness.py` CLI probes it and reports `gateway_http_unreachable` unless it
returns 200).

Intake (`C:\AI\device-router`): `worker.pid` (JSON `{"pid": N}` or plain int), `heartbeat.json`
mtime within 90 s, `inbox/` directory present.

## Installing on a worker host

Run from a normal (non-elevated) PowerShell window:

```powershell
copy scripts\admin\worker-runtime\Start-WorkerRuntime.ps1 C:\AI\device-router\worker-startup.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\admin\worker-runtime\Register-WorkerStartupTasks.ps1 -Apply
```

`-Apply` only registers the two Limited tasks and disables legacy Highest worker/gateway tasks.
Nothing is deleted. Start/Repair always refuses an elevated token, so services cannot come back
elevated by accident.

Single gateway owner at logon: `HermesGateway` is the only logon task that launches the gateway.
`HermesWorkerStartup` runs `worker-startup.ps1 -Mode Start -SkipGatewayStart`, so it checks the
gateway and repairs only the intake. Do NOT copy `scripts/admin/startup-vbs/AI-device-router-worker.vbs`
into the Startup folder: that would be a third concurrent launcher racing with the two tasks.
The VBS is kept only as a manual non-elevated fallback (it runs `worker-startup.ps1 -Mode Start
-SkipGatewayStart`), and a per-router mutex in `Start-WorkerRuntime.ps1` still prevents two Starts
from double-launching. With `-SkipGatewayStart` the worker task waits up to `-TimeoutSec` for the
externally owned gateway to become ready, then exits 0 when the worker is ready and reports the
gateway state in `gateway_ready`.
If an older `HermesGateway` or `HermesWorkerStartup` task exists (even with `RunLevel Highest`),
`Register-WorkerStartupTasks.ps1 -Apply` refreshes it in place with `-Force` to `Limited` and leaves
it enabled. Only legacy Highest tasks with other names are disabled; a task registered in the same
run is never disabled. Regression test:
`powershell -NoProfile -ExecutionPolicy Bypass -File scripts\admin\worker-runtime\test_register_legacy_refresh.ps1`.
To remove a previously copied Startup-folder launcher on a host, delete the shortcut/VBS that was
copied there by hand (nothing here deletes files).

## Verify

```powershell
# read-only live readiness check (safe while jobs run)
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\admin\worker-runtime\Start-WorkerRuntime.ps1 -Mode Check -Json
# unit tests (run anywhere)
python device-router/tests/test_gateway_readiness.py -v
# real process harness (Windows; sandboxed, does not touch live services; live host is check-only)
python scripts/admin/worker-runtime/test_startup_harness.py -v
```

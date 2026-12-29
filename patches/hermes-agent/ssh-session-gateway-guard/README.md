# Hermes worker gateway: refuse SSH-session auto-start

Patch bundle for the worker gateway lifecycle bug on NUC2 and NUC3.

## Bug

When anyone logs into a worker over SSH and runs a Hermes client that asks for the gateway
(`ensure_gateway_runtime` -> `spawn_unmanaged_gateway`), the client detached-starts a second
`gateway run --quiet --idle-exit --sessions-only` daemon inside that SSH login. That daemon
is a background-session gateway: it dies with the SSH session or lingers to race the real
user-session gateway started by the interactive logon task (`Hermes_Gateway`).

The bug was reproduced on NUC2 in an earlier job run: the unpatched module spawned under
`SSH_CONNECTION` (1 spawn call) and the patched module refused with `ssh_session_refused`
(0 spawn calls). `test_ssh_session_gateway_guard.py` is the committed reproduction:
`test_spawn_refused_in_ssh_login_env` and `test_user_session_spawn_is_allowed` cover both paths.

## Fix

`gateway_runtime_start.py` here is a copy of the installed payload module
`C:\hermes\payload\hermes-agent\hermes_cli\gateway_runtime_start.py` (v1.1.0, which already
carries the worker job breakaway fallback) with one guard added in
`spawn_unmanaged_gateway()` before any process is spawned:

- The refusal applies only on Windows (`sys.platform == "win32"`). On Linux and macOS the old
  spawn path is unchanged: SSH is the normal way to run a headless host there and a detached
  daemon survives logout. A non-Windows host can opt in with `HERMES_GATEWAY_SSH_GUARD=1`.
- `in_ssh_session()` is true when any SSH login env marker is set (`SSH_CONNECTION`,
  `SSH_CLIENT`, `SSH_TTY`) or, on Windows, when a parent process in the ancestry chain is
  `sshd.exe` or `sshd-session.exe` (Win32 Toolhelp snapshot, stdlib only). The SSH check runs
  before any daemon command is resolved or spawned.
- `start_detached_replacement()` (`gateway restart --detach`) runs after the caller already
  stopped the old gateway, so there is always a stop-to-start window. On a Windows SSH login
  (where the refusal applies) it hands the replacement to the scheduled task that owns the
  requested profile (`schtasks /Run`), which starts the gateway in the logged-in desktop
  session. The task name is resolved per profile the same way `gateway_windows.get_task_name`
  does: `Hermes_Gateway` for the default home, `Hermes_Gateway_<profile>` for a named profile
  under `<root>/profiles`, and `Hermes_Gateway_<hash8>` for a custom home. Before the task is
  run, `_verify_gateway_task()` queries that task's XML and its launcher script and proves the
  launcher lives under the requested profile's `gateway-service` directory, pins `HERMES_HOME`
  to the requested profile home, selects the requested profile (`--profile <name>`, and none
  for the default profile), and carries `--force` when the restart was forced. A task that is
  not registered for the requested profile, targets another profile, or lacks `--force` when
  it was requested is refused with return code 1 and no task is started, so a named-profile
  restart never launches another profile's gateway and `--force` is never dropped.
  `verify_ssh_task_handoff(profile_home, force=...)` exposes the same check as a preflight for
  callers that want to verify before stopping the old gateway; it never starts the task.
  This handoff works only when the task is registered, enabled, and an interactive session
  for the task's user exists. On an SSH-only host with no interactive logon (for example after
  a reboot) the task cannot start, and `schtasks /Run` can still exit 0, so a successful
  request is not treated as proof the gateway started: after `schtasks /Run` returns 0,
  `_start_via_gateway_task()` polls for a live gateway for up to
  `GATEWAY_TASK_READY_TIMEOUT_S` (15 s, 0.5 s interval) using the gateway_windows readiness
  poll (`_wait_for_gateway_ready`, scoped to the requested profile home) or its own bounded
  live-PID poll when that helper is absent. If no gateway is up within the timeout, the
  handoff reports failure (`no gateway became ready within 15s`) and the function prints the
  refusal and returns 1. If the task is missing or disabled, or `schtasks` returns non-zero,
  the function also prints the refusal and returns 1. Outside an SSH session, and on Linux
  and macOS even with the opt-in flag (a detached daemon survives logout), the restart keeps
  the old detached spawn path.
- Recovery after a failed restart handoff: log in at the console so the `Hermes_Gateway` task's
  interactive session exists, then run `schtasks /Run /TN Hermes_Gateway` (or start the gateway
  from the desktop session and reconnect). There is no automatic rollback.
- The opt-in flag `HERMES_GATEWAY_SSH_GUARD` accepts `1`, `true`, `yes` or `on`
  (case-insensitive, whitespace trimmed). Set it only on a non-Windows host that already has a
  systemd user unit or launchd agent owning the gateway; otherwise leave it unset, because
  every SSH-launched Hermes client would refuse auto-start and point at that unit.
- Callers of `spawn_unmanaged_gateway()` (`ensure_gateway_runtime`) already catch
  `RuntimeStartError` and surface `reason` and `detail` as the refusal message, so the new
  `ssh_session_refused` reason shows the remedy text cleanly instead of a traceback.
- Base module: the patch and the standalone full file were built against the v1.1.0 NUC2
  payload `hermes_cli/gateway_runtime_start.py` (LF sha256
  `0f8d235ce3558435aac1e9fb2176a5f6563a36469cd9bda408d6495a82b9096f`).
  `gateway_runtime_start.patch` is the authoritative diff; use the standalone full file only
  when the target payload hash matches, never over a newer payload. Verify on the target:
  `python -c "import hashlib,pathlib;print(hashlib.sha256(pathlib.Path('hermes_cli/gateway_runtime_start.py').read_bytes().replace(b'\\r\\n',b'\\n')).hexdigest())"`.
- When the guard is enabled and true, `spawn_unmanaged_gateway()` raises
  `RuntimeStartError("ssh_session_refused", detail=...)` before resolving the daemon command
  or calling `Popen`. On Windows the remedy text tells the caller to start the worker gateway
  from the logged-in desktop session (the `Hermes_Gateway` scheduled task); on non-Windows
  hosts that opted in it points to a detached service (systemd user unit or launchd agent)
  instead, never to the Windows task.
- An interactive user session (no SSH markers, no sshd ancestor) keeps the existing spawn
  path unchanged: detached hidden child with the upstream detach flags, so the gateway
  outlives the client that started it and stays in the logged-in user session.

The patch does not touch SOUL.md, does not edit other jobs' files, and does not change
routing or restart any process.

## Files

- `gateway_runtime_start.py`: patched module (replaces
  `hermes_cli/gateway_runtime_start.py` in a hermes-agent install after review).
- `gateway_runtime_start.patch`: unified diff against the installed NUC2 payload module.
- `test_ssh_session_gateway_guard.py`: stdlib-only regression tests. Stubs the hermes_cli
  imports, proves refusal under each SSH env marker and under an `sshd.exe` ancestor with no
  env markers on Windows, proves the interactive user-session spawn is still allowed with the
  detach flags, proves that on simulated Linux and macOS an SSH login keeps the old spawn
  path (one spawn call, no refusal), proves the non-Windows opt-in flag refuses with the
  POSIX remedy text, proves the restart path over SSH hands off to the `Hermes_Gateway` task
  and fails loudly when the task cannot start while a non-SSH restart still spawns, proves an
  accepted `schtasks /Run` that never starts the gateway returns failure (and that the bounded
  readiness poll times out without a gateway and succeeds when one appears), proves a task
  whose launcher pins another profile home or selects another profile is refused without
  running any task, proves a named profile runs its own `Hermes_Gateway_<profile>` task and
  refuses when only another profile's task is registered, proves a forced restart is refused
  when the task launcher lacks `--force` and runs when it carries `--force`, proves the
  `verify_ssh_task_handoff` preflight, and spawns a real detached child on Windows that must
  still be alive after its launcher process exits.

## Run the tests

From the repo root:

```sh
python -m unittest discover -s patches/hermes-agent/ssh-session-gateway-guard -p "test_*.py" -v
```

The CI workflow file is intentionally not edited here because several open PRs also edit
`.github/workflows/ci.yml`; the command above is the only gate until CI is wired up. Tests
that need Win32 are guarded with `unittest.skipUnless(sys.platform == "win32", ...)` and skip
on Linux and macOS (2 skipped there). The detached-child liveness test polls once after 0.8 s
and kills the child in a `finally` block with a 2 s wait loop.

## Apply to a Hermes install

After review, copy `gateway_runtime_start.py` over
`<hermes-agent>/hermes_cli/gateway_runtime_start.py` in the payload. Do not restart or stop a
running gateway as part of applying the file; the guard takes effect on the next client or
daemon start.

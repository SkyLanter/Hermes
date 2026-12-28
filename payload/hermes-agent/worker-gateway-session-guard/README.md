# Worker gateway ssh/session guard

Fixes the worker Hermes gateway bug where an ssh login into NUC 2 or NUC 3 auto-started a
Hermes gateway in the Windows background logon session (session 0), and every worker job in
the signed-in user's session then died with `gateway_other_session`.

## Root cause

On Windows an administrator OpenSSH login runs in session 0 with a full elevated token whose
`TokenElevationType` is Default (there is no UAC split token: the elevated and filtered tokens
are the same token). `hermes_cli/gateway_runtime_start.py::spawn_unmanaged_gateway` only refused
elevated callers with a split token:

```python
if process_is_elevated() and process_elevation_type() != TOKEN_ELEVATION_TYPE_DEFAULT:
    raise RuntimeStartError("client_elevated", detail=CLIENT_ELEVATED_REMEDY)
```

That check misses an ssh logon because `elevation_type == Default`. When no gateway was alive,
a Hermes client in that ssh session auto-started a detached sessions-only gateway in session 0
(`gateway run --quiet --idle-exit --sessions-only`). That gateway owns the profile control pipe
and its lock/PID records. Every client in the signed-in user's session 1 (the device-router
worker jobs running `hermes -p hermes-slave -z ...`) is then refused by the control pipe with
`gateway_other_session`, and the jobs die.

Live evidence from NUC 2 (2026-12-27 PT):

- `C:\hermes\home\logs\gateway-exit-diag.log`: `11:51:35 PT gateway.elevated_start pid 11104
  shell None outcome "runs elevated: no filtered desktop shell"`, then `gateway.start` argv
  `gateway run --quiet --idle-exit --sessions-only`; again at `14:19:25 PT pid 9376`.
- `C:\hermes\home\profiles\hermes-slave\logs\agent.log` 11:54:57 to 11:55:49 PT:
  `control pipe server PID 11104 refused as gateway_other_session: ... server session 0, own
  session 1`.
- Jobs dispatched at 11:36 and 11:47 PT (`C:\AI\jobs-local\20261227-1136*/err.log`):
  `Error: Gateway inaccessible: gateway_other_session (The running gateway (PID 11104) runs in
  another Windows logon session (session 0...))`.

## Fix

- `gateway_session_guard.py` (new, stdlib only):
  - `in_ssh_session(env, ancestor_probe)`: True for any SSH login, from the OpenSSH session
    environment markers (`SSH_CONNECTION`, `SSH_CLIENT`, `SSH_TTY`) or an `sshd` / `sshd-session`
    ancestor process on Windows.
  - `gateway_spawn_refusal(...)`: refuses any spawn from an SSH login (`ssh_session_refused`)
    and from a Windows background session (`session_id == 0 and elevated`), checked before the
    token-type rule so the admin ssh logon is caught; keeps the existing split-token
    `client_elevated` refusal.
  - `clear_stale_gateway_records(home, ...)`: removes `gateway.pid`, `gateway.lock` and
    `gateway_state.json` only when their owner is provably gone (dead pid, recycled pid from a
    start-time mismatch, invalid/empty record). A live owner is never removed.
  - `assess_gateway_start(home, ...)`: clears stale records, then returns
    `allowed/reason/detail`. A live owner in another logon session is reported as
    `gateway_other_session` (naming PID and session) instead of clearing a held lock or
    spawning a competing gateway.
- `gateway_runtime_start.patch`: applies to the deployed/upstream
  `hermes_cli/gateway_runtime_start.py` and calls `assess_gateway_start(profile_home)` at the top
  of `spawn_unmanaged_gateway`, raising `RuntimeStartError(reason, detail=...)` before any
  spawn. An ssh client with a running user-session gateway still attaches through discovery; it
  only loses the ability to create a background-session gateway.
- `test_gateway_session_guard.py`: 28 stdlib tests covering ssh-triggered start (session 0,
  elevated, type Default; and SSH env markers / sshd ancestors in any session) refused before
  spawn, user-session start (allowed), stale-record recovery (dead, recycled, invalid, bare pid,
  missing), live same-session owner kept, live other-session owner reported not cleared, and the
  existing split-token refusal.
- `ssh_login_repro.py`: manual real-SSH check. Run inside an OpenSSH login (a temp local sshd is
  fine) against an unpatched and patched HERMES_HOME copy; the unpatched module calls Popen for a
  gateway, the patched module raises `ssh_session_refused` with 0 spawn calls (subprocess.Popen
  is replaced by a recorder, so no daemon ever starts).

## Apply (when this change is approved to go live)

From the hermes-agent checkout (or the deployed `C:\hermes\payload\hermes-agent`):

```sh
patch -p1 < gateway_runtime_start.patch
# copy gateway_session_guard.py into hermes_cli/
cp worker-gateway-session-guard/gateway_session_guard.py hermes_cli/gateway_session_guard.py
```

Existing stray session-0 gateways (if any are still alive) are not killed by this change; an
operator stops them once with `hermes gateway stop` from an administrator prompt, and the guard
keeps them from coming back.

## Checks run

```sh
python -m unittest discover -s payload/hermes-agent/worker-gateway-session-guard -p "test_*.py" -v
# Ran 28 tests, OK

git apply --check gateway_runtime_start.patch   # against deployed gateway_runtime_start.py: exit 0
```

Real SSH login proof on NUC 3 (2026-12-27 21:36 PT, see `SSH-LOGIN-PROOF.md`): over a real
OpenSSH login (`SSH_CONNECTION` set, session 1), the unpatched deployed
`spawn_unmanaged_gateway` called `subprocess.Popen` for `gateway run --quiet --idle-exit
--sessions-only` (bug reproduced, recorder only, no daemon started); the patched module raised
`RuntimeStartError("ssh_session_refused")` with 0 Popen calls and no `gateway.pid`. A live
worker-style Hermes job (`hermes_cli.main -p hermes-slave -z ...`) then completed exit 0 with
output `WORKER_JOB_OK_20261227` and no `gateway_other_session`, while the session-1 worker
gateway (PID 8248) stayed up.

Sandbox proof on NUC 2 against the patched `spawn_unmanaged_gateway` (fake spawner, temp home):
ssh-like facts (session 0, elevated, type Default) -> `RuntimeStartError windows_service_session`,
0 spawn calls, stale dead-pid records cleared; user-session facts (session 1, not elevated) ->
1 spawn call.

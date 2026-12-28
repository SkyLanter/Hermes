# Hermes worker gateway: refuse SSH and Windows session-0 auto-start

Root cause of the `gateway_other_session` worker failures on NUC 2 and NUC 3.

## Bug

`hermes_cli/gateway_runtime_start.py::spawn_unmanaged_gateway()` only refused elevated
callers whose token is a UAC split token:

    if process_is_elevated() and process_elevation_type() != TOKEN_ELEVATION_TYPE_DEFAULT:

On Windows an OpenSSH login of an administrator runs in session 0 (the non-interactive
background logon session) with a full elevated token whose `TokenElevationType` is Default
(no split token), so the check missed it. When no gateway was alive, a Hermes client run
over ssh auto-started a detached gateway in session 0
(`gateway run --quiet --idle-exit --sessions-only`). That gateway owns the control pipe and
`gateway.pid` / `gateway.lock`; every client in the signed-in desktop session 1 (the
device-router worker jobs running `hermes -p hermes-slave -z ...`) is then refused with
`gateway_other_session` and the jobs die.

Login shell startup files are not the cause: on NUC 2 `sshd_config` has no ForceCommand, the
default shell is powershell.exe, no PowerShell profile exists under
`OneDrive/Documents/WindowsPowerShell`, no `~/.bashrc`/`~/.bash_profile`/`~/.ssh/rc`/`sshrc`,
and the Hermes_Gateway scheduled task is a logon task for the desktop session (last run
20:16:23 PT, the desktop logon, running in session 1). The auto-start is the Hermes client
itself via `spawn_unmanaged_gateway`.

## Fix

- New `gateway_session_guard.py` (stdlib only, sits next to `hermes_dir_acl.py` at the
  hermes-agent root):
  - `in_ssh_session(env, ancestor_probe)`: true for SSH login env markers
    (`SSH_CONNECTION`, `SSH_CLIENT`, `SSH_TTY`) or an `sshd`/`sshd-session` ancestor process
    on Windows (Win32 Toolhelp snapshot).
  - `windows_session_id(pid)`: `ProcessIdToSessionId` probe.
  - `assess_gateway_start(...)`: on Windows returns `ssh_session_refused` for an SSH login
    and `background_session_refused` for session 0, before any daemon command is resolved or
    spawned. Non-Windows platforms are unchanged.
- `gateway_runtime_start.py` (patched copy of the installed payload module, v1.1.0) calls
  `assess_gateway_start()` at the top of `spawn_unmanaged_gateway()` and raises
  `RuntimeStartError(reason, detail=...)` on refusal. The existing desktop-session spawn
  path and the split-token `client_elevated` refusal are unchanged.
- `gateway_runtime_start.patch`: unified diff against the installed module;
  `patch -p1 --dry-run` applies cleanly.
- `gateway_stop_guard.patch`: stop-side change for `hermes_cli/gateway.py::_cmd_restart`.
  The manual restart path now calls `guarded_stop_then_replace()`, which runs the same
  `assess_gateway_start()` guard BEFORE `stop_profile_gateway()`. A restart refused over
  SSH or in Windows session 0 returns 1 with the current owner still running, so the
  refusal's "attach to that running gateway" advice stays true and the host is not left
  without a gateway. `patch -p1 --dry-run` applies cleanly.
- A headless Windows host reached only through SSH or services no longer auto-starts a
  gateway (and refuses `gateway restart` there before stopping the running one). This is
  intended: start the gateway from the signed-in desktop session via the `Hermes_Gateway`
  logon task or a desktop Hermes window.

Do not restart or stop a running gateway when applying this; the guard takes effect on the
next client or daemon start.

## Files

- `gateway_session_guard.py` (new module, copy to `<hermes-agent>/gateway_session_guard.py`)
- `gateway_runtime_start.py` (patched module, copy to
  `<hermes-agent>/hermes_cli/gateway_runtime_start.py`)
- `gateway_runtime_start.patch` (unified diff for the module)
- `gateway_stop_guard.patch` (unified diff for `hermes_cli/gateway.py`, stop-side guard)
- `test_gateway_session_guard.py` (stdlib regression tests, 11 tests)
- `EVIDENCE-NUC2.md` (real NUC2 command output)

## Run the tests

    python -m unittest discover -s patches/hermes-agent/ssh-session0-gateway-guard -p "test_*.py" -v

On NUC 2 with the payload interpreter: 11 tests, OK (see EVIDENCE-NUC2.md).

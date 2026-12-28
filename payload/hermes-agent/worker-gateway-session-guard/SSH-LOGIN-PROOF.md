# Real SSH login proof (NUC 3, 2026-12-27 ~21:40 PT)

Host: NUC3. Worker session gateway PID 8248, SessionId 1 (unchanged before and after).

## Live ssh login facts on NUC3

The dispatcher on NUC1 logs in over OpenSSH every few seconds (`sshd-session.exe` child of
`sshd.exe` PID 4436). Sampled on NUC3 at 21:25 PT: every `sshd-session` runs in Windows
SessionId 0 and its child `powershell.exe` (the login shell) also runs in SessionId 0:

```
21:25:16 sshd-session 10568 sess=0 -> child 6372 powershell.exe sess=0
21:25:23 sshd-session 9144 sess=0 -> child 15096 powershell.exe sess=0
```

Login shell startup files checked on NUC3: no `~/.bashrc`, `~/.bash_profile`, `~/.profile`,
`~/.ssh/rc`, `/etc/ssh/sshrc`, no custom `/etc/profile.d` scripts, no PowerShell profile
(`$PROFILE` under `OneDrive/Documents/WindowsPowerShell` does not exist), no `ForceCommand`
or `SetEnv` in `sshd_config`, no Hermes hooks in `C:\hermes\home\hooks` or the profile hooks
folder, and no Hermes gateway entry in the Startup folder, Run keys or scheduled tasks.
So the gateway auto-start is not a login script: it is the Hermes client itself, which
auto-starts a gateway through `hermes_cli/gateway_runtime_start.py::spawn_unmanaged_gateway`
when no gateway is alive. On Windows an administrator OpenSSH login is in Session 0, so that
gateway owns the profile control pipe in Session 0 and session-1 worker jobs fail with
`gateway_other_session` (same root cause recorded in the PR body from NUC 2).

## Real OpenSSH login, spawn attempt with subprocess.Popen recorder (no daemon started)

A throwaway OpenSSH server on 127.0.0.1:2223 (key auth, own host/client keys, stopped after the
check) was used for a real ssh login; `SSH_CONNECTION` / `SSH_CLIENT` are set by sshd.

Command run inside the ssh login:

```
$env:PYTHONPATH='<hermes-agent tree>;C:/hermes/payload/venv/Lib/site-packages'
$env:HERMES_HOME='<throwaway home>'
& 'C:/hermes/payload/tools/python-3.14.9+20261021-win32-x64/python.exe' \
  payload/hermes-agent/worker-gateway-session-guard/ssh_login_repro.py
```

UNPATCHED deployed payload (`C:\hermes\payload\hermes-agent`):

```
Warning: Permanently added '[127.0.0.1]:2223' (ED25519) to the list of known hosts.
{"ssh_connection": "127.0.0.1 50307 127.0.0.1 2223", "ssh_client": "127.0.0.1 50307 2223", "module_file": "C:\\hermes\\payload\\hermes-agent\\hermes_cli\\gateway_runtime_start.py", "session_id": 1, "elevated": false, "guard_err": "ModuleNotFoundError", "outcome": "SPAWNED", "spawn_command": ["C:\\hermes\\payload\\tools\\python-3.14.9+20261021-win32-x64\\python.exe", "-m", "hermes_cli.main", "--profile", "default", "gateway", "run", "--quiet", "--idle-exit", "--sessions-only"], "popen_calls": 1, "pid_file_written": false, "home": "C:\\Users\\skyla\\AppData\\Local\\Temp\\gateway_ssh_probe_h169mhe5"}
```

Result: outcome SPAWNED, 1 Popen call for `gateway run --quiet --idle-exit --sessions-only`
(bug reproduced; the real daemon was not started, Popen is a recorder).

PATCHED copy (gateway_runtime_start.patch applied + gateway_session_guard.py in hermes_cli/):

```
{"ssh_connection": "127.0.0.1 50310 127.0.0.1 2223", "ssh_client": "127.0.0.1 50310 2223", "module_file": "C:\\AI\\jobs-local\\20261227-202513-o-edac9955e970-p1s1r3__a1\\work\\patched\\payload\\hermes-agent\\hermes_cli\\gateway_runtime_start.py", "session_id": 1, "elevated": false, "in_ssh": true, "decision": {"allowed": false, "reason": "ssh_session_refused"}, "outcome": "REFUSED", "reason": "ssh_session_refused", "popen_calls": 0, "pid_file_written": false, "home": "C:\\Users\\skyla\\AppData\\Local\\Temp\\gateway_ssh_probe_54vryurp"}
```

Result: outcome REFUSED, reason ssh_session_refused, 0 Popen calls, no gateway.pid.

## Dispatched worker job over the same host

Worker-style Hermes job command (same argv/env the device-router worker uses: profile
hermes-slave, HERMES_HOME=C:/hermes/home, live session-1 gateway PID 8248):

```
python -m hermes_cli.main -p hermes-slave -z "Reply with the single line WORKER_JOB_OK_20261227 and nothing else." --usage-file job_usage.json
EXIT=0
WORKER_JOB_OK_20261227
```

No `gateway_other_session` in output or stderr; the session-1 gateway PID 8248 stayed up.

## Update after review fixes (2026-12-27 PT)

`gateway_runtime_start.patch` now imports the guard as the top-level module `gateway_session_guard`, matching the neighboring `from hermes_dir_acl import ...` line, and `gateway_session_guard.py` is copied next to `hermes_dir_acl.py` at the hermes-agent root instead of into `hermes_cli/`. The guard behavior proven above (SSH login refused, 0 Popen calls) is unchanged. The unpatched/patched run above was recorded before this import-path fix.

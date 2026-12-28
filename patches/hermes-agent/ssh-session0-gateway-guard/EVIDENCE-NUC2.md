# Evidence on NUC2, 2026-12-28 03:20 to 03:50 PT

Host: NUC2. Worker session-1 gateway: PID 13916, SessionId 1. Current clock 03:23 PT.

## Login startup inspection

- `C:\ProgramData\ssh\sshd_config`: default shell is powershell.exe (registry
  `HKLM\SOFTWARE\OpenSSH DefaultShell`), no ForceCommand, no SetEnv.
- No `~/.bashrc`, `~/.bash_profile`, `~/.profile`, `~/.ssh/rc`, `/etc/ssh/sshrc`, no
  PowerShell profile (`OneDrive/Documents/WindowsPowerShell` does not exist).
- Scheduled task `Hermes_Gateway` (LogonTrigger, Delay PT30S, InteractiveToken <redacted-user>) runs
  `wscript.exe //B //Nologo ...\AppData\Local\hermes\gateway-service\Hermes_Gateway.vbs`
  which starts `hermes gateway run` in the desktop logon session. LastRunTime 12/27/2026
  8:16:23 PM PT in SessionId 1, not an ssh login.
- `C:\hermes\home\logs\gateway-exit-diag.log` shows previous auto-starts in session 0:
  19:51:35 UTC pid 11104 and 22:19:25 UTC pid 9376 with argv
  `gateway run --quiet --idle-exit --sessions-only` and outcome
  `runs elevated: no filtered desktop shell`.

## Live sshd sessions are Windows Session 0

Sampled Win32_Process while the NUC1 dispatcher (<redacted-internal-ip>) was logging in every few
seconds:

    sshd.exe pid=4612 session=0
    sshd-session.exe pid=18220 ppid=4612 session=0
    sshd-auth.exe pid=20596 ppid=18220 session=0
    sshd-session.exe pid=7272 ppid=4612 session=0
    powershell.exe pid=18356 ppid=13712 session=0
    powershell.exe pid=8312 ppid=18648 session=0
    powershell.exe pid=18904 ppid=20120 session=0
    gateway pid=13916 session=1

## Real ssh login reproduction (throwaway OpenSSH server on 127.0.0.1:2222)

Throwaway sshd with its own host key and authorized key; real `ssh` client, real OpenSSH
login shell. `ssh_probe.py` calls `spawn_unmanaged_gateway()` with `subprocess.Popen`
replaced by a recorder, so no daemon is started.

UNPATCHED installed payload `C:\hermes\payload\hermes-agent` (bug reproduced):

    {"module_file":"C:\\hermes\\payload\\hermes-agent\\hermes_cli\\gateway_runtime_start.py",
     "ssh_connection":"127.0.0.1 60777 127.0.0.1 2222","in_ssh absent",
     "outcome":"SPAWNED",
     "spawn_command":["...\\python.exe","-m","hermes_cli.main","--profile","default","gateway","run","--quiet","--idle-exit","--sessions-only"],
     "popen_calls":1,"pid_file_written":false}

PATCHED tree (work/patched, same real ssh login):

    {"module_file":"...\\work\\patched\\hermes_cli\\gateway_runtime_start.py",
     "guard_module":"...\\work\\patched\\gateway_session_guard.py",
     "ssh_connection":"127.0.0.1 60890 127.0.0.1 2222",
     "session_id":1,"in_ssh":true,"ancestors_sshd":true,"elevated":false,
     "outcome":"REFUSED","reason":"ssh_session_refused","popen_calls":0,
     "pid_file_written":false}

Note: the throwaway sshd was launched from the desktop session, so its login shell runs in
SessionId 1; the real service sshd logins above are Session 0. The session-0 refusal is
proven by the policy/regression test (`assess_gateway_start(session_id=0)` ->
`background_session_refused`) and the wiring test. The real NUC1 service sshd key is not
available on NUC2 (our key is denied by the administrators authorized_keys) and this shell
is not elevated, so a service-sshd login could not be used from inside this job.

## Dispatched worker job after the ssh attempt (patched tree)

Same Hermes CLI shape the device-router worker uses (`-p hermes-slave -z ... --reasoning
low -t ...`) run in desktop session 1 with the patched tree on PYTHONPATH:

    exit=0 starts_before=26 starts_after=26
    --- stdout
    OK
    --- stderr
    (empty)
    gateway pid: 13916 (session 1, unchanged)
    gateway_other_session occurrences in job_out.txt / job_err.txt: 0 / 0

## Regression tests

    cd patches/hermes-agent/ssh-session0-gateway-guard
    python -m unittest test_gateway_session_guard -v
    Ran 8 tests in 0.010s
    OK

## Fix round 1 (Sonnet review), 2026-12-28 05:20 PT

- Stop-side guard: `gateway_stop_guard.patch` adds `guarded_stop_then_replace()` to
  `gateway_runtime_start.py` and calls it from `hermes_cli/gateway.py::_cmd_restart` so the
  session guard runs BEFORE `stop_profile_gateway()`. A refused restart leaves the running
  owner up and exits 1.
- Regression tests now force `sys.platform = "win32"` with `mock.patch.object`, restore
  `g.windows_session_id` / `sys.modules` stubs with `mock.patch.object` / `mock.patch.dict`,
  and cover a refused restart not stopping the owner (3 new tests, 11 total).
- `patch -p1 --dry-run` applies both `gateway_runtime_start.patch` and
  `gateway_stop_guard.patch` cleanly to the installed payload.
- Test output on NUC2 (Windows) and with `sys.platform` forced to `linux` before import:

    python -m unittest discover -s patches/hermes-agent/ssh-session0-gateway-guard -p "test_*.py"
    Ran 11 tests in 0.016s
    OK
    linux-sim: Ran 11 tests in 0.017s, OK

- Internal IP and local username in this file redacted.

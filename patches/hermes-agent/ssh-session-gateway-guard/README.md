# Hermes worker gateway: refuse SSH-session auto-start

Patch bundle for the worker gateway lifecycle bug on NUC2 and NUC3.

## Bug

When anyone logs into a worker over SSH and runs a Hermes client that asks for the gateway
(`ensure_gateway_runtime` -> `spawn_unmanaged_gateway`), the client detached-starts a second
`gateway run --quiet --idle-exit --sessions-only` daemon inside that SSH login. That daemon
is a background-session gateway: it dies with the SSH session or lingers to race the real
user-session gateway started by the interactive logon task (`Hermes_Gateway`).

Reproduced on NUC2 with the job reproduction script: the unpatched module spawned under
`SSH_CONNECTION` (1 spawn call) and the patched module refused with `ssh_session_refused`
(0 spawn calls). Exact output:
`UPSTREAM: spawn_unmanaged_gateway SPAWNED under SSH env (bug present): calls=1` and
`PATCHED: refused reason='ssh_session_refused' calls=0`.

## Fix

`gateway_runtime_start.py` here is a copy of the installed payload module
`C:\hermes\payload\hermes-agent\hermes_cli\gateway_runtime_start.py` (v1.1.0, which already
carries the worker job breakaway fallback) with one guard added in
`spawn_unmanaged_gateway()` before any process is spawned:

- `in_ssh_session()` is true when any SSH login env marker is set (`SSH_CONNECTION`,
  `SSH_CLIENT`, `SSH_TTY`) or, on Windows, when a parent process in the ancestry chain is
  `sshd.exe` (Win32 Toolhelp snapshot, stdlib only). The SSH check runs before any daemon
  command is resolved or spawned.
- When true, `spawn_unmanaged_gateway()` raises
  `RuntimeStartError("ssh_session_refused", detail=SSH_SESSION_REMEDY)` before resolving the
  daemon command or calling `Popen`. The remedy text tells the caller to start the worker
  gateway from the logged-in desktop session (the `Hermes_Gateway` scheduled task).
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
  env markers, proves the interactive user-session spawn is still allowed with the detach
  flags, and spawns a real detached child on Windows that must still be alive after its
  launcher process exits.

## Run the tests

From the repo root:

```sh
python -m unittest discover -s patches/hermes-agent/ssh-session-gateway-guard -p "test_*.py" -v
```

The CI workflow file is intentionally not edited here because several open PRs also edit
`.github/workflows/ci.yml`; the command above is ready for the owner to add as a step.

## Apply to a Hermes install

After review, copy `gateway_runtime_start.py` over
`<hermes-agent>/hermes_cli/gateway_runtime_start.py` in the payload. Do not restart or stop a
running gateway as part of applying the file; the guard takes effect on the next client or
daemon start.

# Hermes gateway start: Windows breakaway fallback

Patch bundle for the Hermes CLI gateway start blocker on Windows.

## Bug

`hermes_cli/gateway_runtime_start.py` starts the detached gateway daemon with
`subprocess.Popen(..., **windows_detach_popen_kwargs())`. On Windows those kwargs include
`CREATE_BREAKAWAY_FROM_JOB`. When the CLI runs inside a Windows job object that forbids
breakaway (worker jobs under Task Scheduler), CreateProcess fails with
`WinError 5: Access is denied` and the CLI raises
`RuntimeStartError("windows_breakaway_unavailable")`, so the worker job dies because the
gateway never starts.

## Fix

`gateway_runtime_start.py` here is a copy of upstream
`NousResearch/hermes-agent` `hermes_cli/gateway_runtime_start.py` at commit
`f18e4083e53a66f41a38a44b0c93d9fb5cad15dc` (main, 2026-12-27) with a small change in
`spawn_unmanaged_gateway()`:

- On Windows, when the first `Popen` with breakaway flags raises an access-denied
  `OSError` (WinError 5, or "Access is denied" in the detail), retry once with
  `creationflags=windows_detach_flags_without_breakaway()` and
  `_HERMES_GATEWAY_BREAKAWAY=0` in the child env. If the retry succeeds the gateway starts
  inside the parent job and the job continues.
- Any other spawn error (for example WinError 2, a missing interpreter or a bad path) is
  raised at once as `RuntimeStartError("spawn_failed")` with the first error detail. It is
  never retried and never reported as a breakaway denial.
- If a genuine breakaway refusal is followed by another failure, raise
  `RuntimeStartError("windows_breakaway_unavailable")` whose detail names both the first
  breakaway refusal and the retry failure. Non-Windows failures still raise `spawn_failed`.
- `windows_detach_flags_without_breakaway` is loaded defensively with `getattr`. If an
  installed hermes-agent lacks that helper, the module still imports and falls back to
  stripping `CREATE_BREAKAWAY_FROM_JOB` from the normal detach flags locally.
- After a fallback start, a warning says Windows denied job-object breakaway, so the gateway
  is inside the parent's job object and may die when the job ends if the job uses
  kill-on-close. The warning is written to `<profile_home>/logs/gateway-stdio.log` through
  the same handle the child inherits, before the retry `Popen`, so the child's own output
  cannot overwrite it; after the retry succeeds the warning is also printed to stderr. (If
  the retry itself fails, the log line says the start was being attempted and the usual
  `windows_breakaway_unavailable` error is raised.)

## Limitations

The fallback starts the gateway **inside the parent's job object**, because Windows denied
breakaway. If that job object was created with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`, the
newly started gateway is killed when the launching job ends, so the fallback only helps
while the job lives. Task Scheduler, some IDE and agent hosts, and service wrappers create
job objects, and a job with kill-on-close will terminate the gateway at job close.

What to do about it:
- If the worker job is under your control, do not set kill-on-close on it, or set
  `JOB_OBJECT_LIMIT_BREAKAWAY_OK` so the normal breakaway spawn succeeds and the fallback is
  not needed.
- Checked on the NUC 3 worker host on 2026-12-27: the job process is not inside a job object
  (`IsProcessInJob` returned false) and no Hermes/worker scheduled task exists there, so the
  kill-on-close case could not be confirmed on that host. Confirm it on any host that wraps
  the worker in a kill-on-close job before relying on the fallback to outlive that job.
- On a fallback start the warning is written to `logs/gateway-stdio.log` and, after the
  retry succeeds, printed to stderr, so an operator can see the gateway is running inside
  the parent job.

## Files

- `gateway_runtime_start.py`: patched module (replaces
  `hermes_cli/gateway_runtime_start.py` in a hermes-agent install after review).
- `gateway_runtime_start.patch`: unified diff of the change against upstream
  `f18e4083e53a66f41a38a44b0c93d9fb5cad15dc`. Applying it to that upstream file reproduces
  `gateway_runtime_start.py` byte for byte.
- `test_gateway_breakaway_fallback.py`: stdlib-only regression test that stubs the
  hermes_cli imports, simulates WinError 5 breakaway denial, and proves the fallback spawn
  starts the gateway. Also covers double refusal, non-access-denied Windows errors
  (WinError 2 reported as `spawn_failed` with no retry), a missing
  `windows_detach_flags_without_breakaway` helper, the stderr and `gateway-stdio.log`
  warning on the fallback path, a real Windows child process that inherits the log handle
  and writes output without overwriting the warning, and non-Windows behavior.

## Run the tests

From the repo root:

```sh
python -m unittest discover -s patches/hermes-agent/windows-breakaway-fallback -p "test_*.py" -v
```

## Apply to a Hermes install

Upstream base: `NousResearch/hermes-agent` commit
`f18e4083e53a66f41a38a44b0c93d9fb5cad15dc`, file `hermes_cli/gateway_runtime_start.py`.
Do not overwrite an installed file that differs from that base; port the change instead.

After review:
1. Confirm the installed `<hermes-agent>/hermes_cli/gateway_runtime_start.py` matches the
   upstream base: `git -C <hermes-agent> rev-parse HEAD` returns
   `f18e4083e53a66f41a38a44b0c93d9fb5cad15dc`, and
   `git -C <hermes-agent> diff --quiet -- hermes_cli/gateway_runtime_start.py` exits 0.
2. Then either apply the diff from the hermes-agent root,
   `git apply patches/hermes-agent/windows-breakaway-fallback/gateway_runtime_start.patch`,
   or copy `gateway_runtime_start.py` over
   `<hermes-agent>/hermes_cli/gateway_runtime_start.py`.
3. Restart the gateway by the normal approved process.

If the installed file does not match the upstream base, do not copy the whole file.
Re-diff against the installed file and port only the fallback retry, the fallback warning,
the defensive `windows_detach_flags_without_breakaway` lookup, and the docstring update.
The patched file keeps the upstream module layout.

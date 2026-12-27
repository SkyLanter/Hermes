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
`NousResearch/hermes-agent` `hermes_cli/gateway_runtime_start.py` with a small change in
`spawn_unmanaged_gateway()`:

- On Windows, when the first `Popen` with breakaway flags raises `OSError`, retry once
  with `creationflags=windows_detach_flags_without_breakaway()` and
  `_HERMES_GATEWAY_BREAKAWAY=0` in the child env. If the retry succeeds the gateway starts
  inside the parent job and the job continues.
- If the retry also fails, raise `RuntimeStartError("windows_breakaway_unavailable")` with
  the second refusal detail. Non-Windows failures still raise `spawn_failed`.

## Files

- `gateway_runtime_start.py`: patched module (replaces
  `hermes_cli/gateway_runtime_start.py` in a hermes-agent install after review).
- `gateway_runtime_start.patch`: unified diff of the change against upstream main.
- `test_gateway_breakaway_fallback.py`: stdlib-only regression test that stubs the
  hermes_cli imports, simulates WinError 5 breakaway denial, and proves the fallback spawn
  starts the gateway. Also covers double refusal and non-Windows behavior.

## Run the tests

From the repo root:

```sh
python -m unittest discover -s patches/hermes-agent/windows-breakaway-fallback -p "test_*.py" -v
```

## Apply to a Hermes install

After review, copy `gateway_runtime_start.py` over
`<hermes-agent>/hermes_cli/gateway_runtime_start.py` in the payload and restart the
gateway by the normal approved process. The patched file keeps the upstream module layout;
it only adds the fallback retry and the `windows_detach_flags_without_breakaway` import.

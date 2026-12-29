# RAM gate on real readings, and gateway spawn from a non-elevated worker

## What changed

- `dispatcher.py`: `measured_ram_pct()` accepts only a numeric `ram` value from 0 to 100. `can_take()`
  refuses a worker with a missing reading ("RAM reading missing or invalid"), an unusable one such as NaN,
  a bool, a string or an out-of-range number ("RAM reading invalid (...)"), or one at/above
  `RAM_GATE_MAX` (92.0).
  When the worker report carries real free memory (`mem_free_gb`, or `ram_total_gb` to derive it from the
  live `ram` percent), `can_take()` also requires at least `RAM_RESERVE_MIN_GB` (1.2 GB) free, so the
  worker keeps a 1.2 GB cushion. A garbled free/total field fails closed; an older report with only
  `ram` keeps the 92% gate. Estimates, config reserves and per-device gate settings are not consulted.
  The status dashboard shows `?` for a missing reading instead of crashing.
- `gateway_spawn.py` (new): starts the Hermes gateway, with a fallback for job objects that forbid
  breakaway.

The gate is checked before a launch: a reading of 91.9 still takes one piece, which can push the
real reading above 92. Nothing more launches until it drops below 92.

## Why Python

The dispatcher and worker are Python, and the helper has to be importable by them and testable in the
same stdlib unittest harness. There is no Rust component in the device router.

## How the fallback works

1. Windows: start with no window, a new process group and `CREATE_BREAKAWAY_FROM_JOB`.
2. On access denied, retry once without breakaway. The result is `mode: "no_breakaway"` with
   `error: "windows_breakaway_unavailable"`. The gateway is running in this case.
3. Any other error is raised. Non-Windows starts a new session.

Limit: a `no_breakaway` gateway stays inside the worker's job object. If that job is closed with
kill-on-close (for example when the parent session ends), the gateway ends with it.

## Not wired in yet

`worker.py` is not in this repository (it lives at `C:\AI\device-router\worker.py` on the workers).
It has to call `spawn_gateway()` before the fallback has any effect:

```python
from gateway_spawn import gateway_start_argv, spawn_gateway
result = spawn_gateway(gateway_start_argv(hermes_exe, profile))
```

`gateway_spawn.py` must be deployed next to `worker.py`.

## Tests

```
python device-router/tests/test_ram_gate_and_gateway_spawn.py
python -m unittest discover -s device-router/tests -p "test_*.py"
```

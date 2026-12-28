# gateway-state-selfheal

Make gateway startup and the control-socket `identify` answer self-heal when
`gateway_state.json` is missing or corrupt, so the worker CLI attaches instead of hanging.

## Root cause

On NUC 2 / NUC 3 the `hermes-slave` CLI answered instantly on NUC 1 but returned nothing for the
whole startup deadline (about 60 s, the "100 s" hang) when `gateway_state.json` had been deleted
or truncated while the gateway process was still alive.

- `gateway/control_socket.py::build_identify_payload` answered `served_profiles` from
  `gateway_state.json` on disk only. With the file missing or corrupt the identify answer had no
  `served_profiles`.
- A named-profile client (`profiles/hermes-slave`) has no control pipe of its own. Client
  discovery asked the default multiplexer's `identify` for its served set, got none, could not
  match the profile, fell back to the held `profiles/hermes-slave/gateway.lock` state
  `starting`, and `ensure_gateway_runtime` waited out its 60 s deadline instead of attaching.
- The live gateway still held the full runtime snapshot in memory (`gateway.status._runtime_status_state`),
  but only wrote the file back on its next 60 s housekeeping heartbeat.
- At startup, a missing/corrupt file was only rebuilt once the status writer reached the
  "starting" write, and a timed-out write left the file broken for the readers that ran first.

## What changed

All files are under `payload/hermes-agent/gateway-state-selfheal/`:

- `gateway_state_selfheal.py` (new, stdlib only):
  - `classify_state(path)` returns `ok`, `missing` or `corrupt` (empty, whitespace, non-UTF-8,
    invalid JSON, truncated JSON, not an object, missing or ill-typed `pid` / `gateway_state` /
    `hermes_home` / `updated_at`).
  - `ensure_startup_state(home, pid=..., start_time=..., hermes_home=..., argv=...)` rebuilds a
    fresh valid `starting` record atomically when the file is missing or corrupt and leaves a
    valid file untouched.
  - `recover_from_live_owner(home, snapshot=..., live_pid_check=...)` rewrites a missing or
    corrupt file from the live process's in-memory snapshot, but only when the snapshot is
    valid, its recorded home matches and the liveness probe proves that same pid is alive
    (dead pid, recycled pid, home mismatch, probe error and invalid snapshot all return
    `healed: False` and write nothing).
  - `served_profiles_for_identify(home, snapshot=..., live_pid_check=...)` answers the identify
    served set from the valid file, or heals the file from the proven-live snapshot and answers
    from it; also fills a missing `served_profiles` on an otherwise valid file.
- `gateway_state_selfheal.patch`: unified diff for the deployed/upstream `gateway/` tree:
  - `gateway/status.py`: adds `in_memory_runtime_status()` returning the process's own last
    runtime snapshot (deep copy, never re-read from disk).
  - `gateway/control_socket.py`: `build_identify_payload` calls
    `served_profiles_for_identify(...)` instead of reading only the disk file, so the identify
    answer self-heals a missing/corrupt state file before replying.
  - `gateway/run_startup.py`: calls `ensure_startup_state(...)` right before the initial
    "starting" status write, so boot repairs a missing/corrupt file from the process identity.
- `test_gateway_state_selfheal.py`: 31 stdlib tests covering missing and corrupt state files
  (empty, whitespace, truncated JSON, binary garbage, JSON list, missing/ill-typed fields), the
  startup rebuild (missing, corrupt, empty, valid untouched), live-owner recovery (missing,
  corrupt, valid untouched, dead pid, recycled pid, probe error, home mismatch, invalid
  snapshot, corrupt file left alone when owner not live), the identify served-profiles answer
  before/after the fix, and atomic writes leaving no temp files.
- `.github/workflows/ci.yml`: new `gateway-state-selfheal-tests` job.

Rust rule note: this is a patch to the existing Python Hermes gateway (`gateway/*.py`); the fix
has to live in those Python modules, so Python is technically necessary here.

## Apply (when approved to go live)

From the hermes-agent checkout (or the deployed `C:\hermes\payload\hermes-agent`):

```sh
patch -p1 < gateway_state_selfheal.patch
cp gateway-state-selfheal/gateway_state_selfheal.py gateway/gateway_state_selfheal.py
```

## Checks run (NUC3, 2026-12-27)

```sh
python -m unittest discover -s payload/hermes-agent/gateway-state-selfheal -p "test_*.py" -v
# Ran 31 tests, OK

cd patch-check && git apply --check ../hermes-repo/payload/hermes-agent/gateway-state-selfheal/gateway_state_selfheal.patch
# exit 0 against the deployed gateway/status.py, gateway/control_socket.py, gateway/run_startup.py

python .github/scripts/ci_lint.py
python .github/scripts/secret_scan.py
python -m unittest discover -s .github/tests -p "test_*.py"
```

Before/after probe against the deployed hermes-agent (temp HERMES_HOME with no gateway_state.json,
live in-memory snapshot for the patched copy):

```text
deployed  (unpatched): served_profiles in payload: False
patched, missing state: served_profiles in payload: True, served count: 2,
                        state file: ok gateway_state=running self_healed_from=missing
patched, corrupt state: served_profiles in payload: True, served count: 2,
                        state file: ok gateway_state=running self_healed_from=corrupt
```

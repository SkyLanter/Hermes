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

## Files in this PR

- `payload/hermes-agent/gateway/gateway_state_selfheal.py` (new, stdlib only) is the module the
  patched gateway imports as `gateway.gateway_state_selfheal`, committed at the same relative
  path it takes inside a hermes-agent tree:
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
- `payload/hermes-agent/gateway-state-selfheal/gateway_state_selfheal.patch`: unified diff with
  paths relative to the hermes-agent root (`a/gateway/...`, apply with `patch -p1` from the
  hermes-agent tree):
  - `gateway/status.py`: adds `in_memory_runtime_status()` returning the process's own last
    runtime snapshot (deep copy, never re-read from disk).
  - `gateway/control_socket.py`: `build_identify_payload` calls
    `served_profiles_for_identify(...)` instead of reading only the disk file, so the identify
    answer self-heals a missing/corrupt state file before replying. The `served_profiles` parse
    from disk keeps its `contextlib.suppress(Exception)`; the self-heal import and call sit in
    their own `try/except` that logs a one-time `logger.warning` (with `exc_info`) when the
    module is missing, a status helper is missing or the call signature drifts, so a broken
    self-heal never degrades silently back to the old identify hang.
  - `gateway/run_startup.py`: calls `ensure_startup_state(...)` in its own guarded
    `try/except` right before the initial "starting" status write. An import or heal failure
    logs a warning and continues, so the starting status write is never skipped.
- `payload/hermes-agent/gateway-state-selfheal/install_gateway_state_selfheal.py`: one-step
  installer (stdlib Python). `--check` verifies the target tree and patch without changes;
  the real apply requires `--i-have-boss-ok` (Boss OK gate), backs up the touched files, copies
  the module into `gateway/`, applies the patch, compiles the results and rolls back on any
  failure.
- `payload/hermes-agent/gateway-state-selfheal/test_gateway_state_selfheal.py`: 39 stdlib unit
  tests for the module policy.
- `payload/hermes-agent/gateway-state-selfheal/test_gateway_patch_integration.py` (11 stdlib
  tests): applies the patch to a hermes-agent gateway tree in a temp overlay (tree from
  `HERMES_AGENT_ROOT`, the repo payload dir, the deployed `C:\hermes\payload\hermes-agent`,
  or the committed stub tree under `fixtures/gateway-tree` as a last-resort fallback for local
  runs; hosted CI checks out the real upstream hermes-agent tree at a pinned commit and sets
  `HERMES_AGENT_ROOT`, so the tests run against real gateway files and never skip),
  imports the PATCHED `gateway.status` and `gateway.control_socket`, asserts
  `_get_process_hermes_home`, `_live_pid_from_record`, `_build_pid_record` and
  `in_memory_runtime_status` exist with matching call signatures, asserts `served_profiles`
  parsing keeps its `contextlib.suppress` while the self-heal import and call run in their own
  `try/except` that logs one warning, asserts a failing self-heal import or call emits exactly
  one warning across two identify calls, asserts the startup self-heal
  sits in its own guarded try/except that logs and continues before the initial status write,
  and asserts `build_identify_payload()` returns `served_profiles` after a missing state file
  is healed from the live snapshot. Also tests the installer Boss OK gate, a temp-copy
  install, that installer `--check`/`apply` leave no bytecode in the target tree, and that the
  fixture stub tree is picked when no real tree exists.
- `payload/hermes-agent/gateway-state-selfheal/fixtures/gateway-tree/gateway/`: minimal stub of
  `status.py`, `control_socket.py` and `run_startup.py` containing the patch hunk context and
  the functions the patched code and probe import, used only as a local fallback when no real
  hermes-agent tree exists on the host.
- `.github/workflows/ci.yml`: `gateway-state-selfheal-tests` job. It checks out the public
  `NousResearch/hermes-agent` repository at pinned commit
  `c762b1a57d6a37b6cafa0aca3e25be81946ea732`, installs the gateway import dependencies
  (`ruamel.yaml==0.18.16`, `python-dotenv==1.2.4`, `packaging==26.4`), sets
  `HERMES_AGENT_ROOT` to that checkout, and fails the job if any test reports skipped.

Rust rule note: this patches the existing Python Hermes gateway (`gateway/*.py`) and its
deployment helper, so Python is technically necessary here.

## Apply (ONE working directory: the hermes-agent tree)

All commands run from the hermes-agent tree, which is `C:\hermes\payload\hermes-agent` on the
NUCs (or any hermes-agent checkout). The patch paths are `a/gateway/...`, so `-p1` applies from
there.

One step (recommended):

```sh
# from C:\hermes\payload\hermes-agent (or any hermes-agent checkout)
python <repo>\payload\hermes-agent\gateway-state-selfheal\install_gateway_state_selfheal.py --check
python <repo>\payload\hermes-agent\gateway-state-selfheal\install_gateway_state_selfheal.py --i-have-boss-ok
```

The second command refuses to run until Boss ticks the Boss OK checkbox on the PR.

Manual equivalent (also from the hermes-agent tree):

```sh
patch -p1 < <repo>/payload/hermes-agent/gateway-state-selfheal/gateway_state_selfheal.patch
cp <repo>/payload/hermes-agent/gateway/gateway_state_selfheal.py gateway/gateway_state_selfheal.py
```

Nothing restarts automatically; a running gateway picks the change up on its next normal start.

## Checks run

```sh
# with HERMES_AGENT_ROOT pointing at the pinned hermes-agent checkout, as CI does:
HERMES_AGENT_ROOT=<pinned-checkout> python -m unittest discover -s payload/hermes-agent/gateway-state-selfheal -p "test_*.py" -v
  -> Ran 50 tests, OK (0 skipped)
python .github/scripts/ci_lint.py
python .github/scripts/secret_scan.py
python -m unittest discover -s .github/tests -p "test_*.py"
```

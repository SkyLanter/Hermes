# Session-local gateway fallback for gateway_other_session (worker jobs)

## Problem

A worker job runs `hermes -p hermes-slave -z ...`. The one-shot CLI attaches through
`hermes_cli/gateway_client.py::connect_gateway()` -> `ensure_gateway_runtime(profile_home)`.
When the profile's gateway was started in another Windows logon session (for example an
administrator SSH login or a boot task in session 0), the control pipe refuses the client
with `gateway_other_session`, the job dies with
`Gateway inaccessible: gateway_other_session`, and no work is done.

`ensure_gateway_runtime` returns that refusal immediately because the foreign owner holds
`gateway.lock` and the control pipe name is hashed from the profile home path. There is no
path for the job's own session to start a gateway.

## Fix

When the attach path gets `gateway_other_session`, it retries on a per-session mirror of the
Hermes home:

- `gateway_session_isolate.py` builds `<root>.session-homes/session-<id>/...` beside the real
  home. Directories are directory junctions, files are hardlinks, so config, plugins,
  state.db and memory are shared with the real home. Gateway control files
  (`gateway.lock`, `gateway.pid`, `gateway_state.json`, `gateway-connections.json`,
  `gateway-starts.log`) and `*.lock` files are NOT linked, so the mirror owns fresh ones.
  For a root home, each named profile under `profiles/` is mirrored the same way.
- The fallback runs only for `gateway_other_session`, only on Windows, and only when the
  caller has a session id. If the mirror ensure is not attachable, the original refusal is
  returned unchanged (clear error, no worse behaviour).
- The mirror ensure sets `HERMES_SESSION_GATEWAY_MIRROR=1`; the patched
  `gateway_runtime.py` skips the machine's registered gateway service for that one ensure so
  the daemon spawned is the session-local unmanaged one (`gateway run --quiet --idle-exit
  --sessions-only`) instead of the service that pins the original home.
- `gateway_runtime_attach.py` (`attach_gateway`, `hermes gateway attach --start` / recover)
  and `gateway_client.py` (`connect_gateway`, used by `hermes -z`, `-Q`, `hermes chat`) both
  retarget to the effective home returned by `ensure_with_session_fallback`, so the ticket
  is minted from the session gateway.

The foreign-session owner is left running and untouched.

## Files

- `gateway_session_isolate.py` - stdlib module: mirror builder, session probe,
  `ensure_with_session_fallback`.
- `patched/gateway_runtime_attach.py`, `patched/gateway_client.py`,
  `patched/gateway_runtime.py` - full patched files.
- `baseline/` - the unpatched files these diffs were made from.
- `*.patch` - unified diffs against `hermes_cli/`.
- `test_gateway_session_isolate.py` - 11 tests (decision, real mirror builder on Windows,
  baseline-vs-patched `attach_gateway` red/green).
- `EVIDENCE-NUC2.md` - host, commands, outputs.

## Deploy

Copy `gateway_session_isolate.py` into `payload/hermes-agent/hermes_cli/` and apply the three
diffs to `hermes_cli/`. Restarting a running gateway is Boss's call; new clients pick the
patch up immediately and the running gateway keeps serving its own session.

## Test

    python payload/hermes-agent/session-local-gateway/test_gateway_session_isolate.py
    # red: point the patched half at the old file
    ATTEST_TARGET=payload/hermes-agent/session-local-gateway/baseline/gateway_runtime_attach.py \
      python payload/hermes-agent/session-local-gateway/test_gateway_session_isolate.py

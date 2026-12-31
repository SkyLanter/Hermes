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

- `gateway_session_isolate.py` builds one mirrored root per session,
  `<root>.session-homes/session-<id>/<root name>`, beside the real home. Directories are
  directory junctions, files are hardlinks, so config, plugins, state.db and memory are shared
  with the real home. A named profile resolves beneath the same mirrored root
  (`.../<root name>/profiles/<name>`), so a direct profile fallback and a root mirror name the
  same home and the root configuration is present. Gateway control files (`gateway.lock`,
  `gateway.pid`, `gateway_state.json`, `gateway-connections.json`, `gateway-starts.log`) and
  `*.lock` files are NOT linked, so the mirror owns fresh ones.
- SQLite databases share one canonical file set: `state.db` and its `-wal`, `-shm` and
  `-journal` sidecars are all hardlinked to the source home (missing canonical sidecars are
  created empty first), so both gateways lock and write the same files. A database that cannot
  be linked fails the fallback instead of being copied.
- Replaced and deleted source entries are reconciled on every prepare: an atomically replaced
  file is re-linked to the new inode and a deleted credential is removed from the mirror.
- The fallback runs only for `gateway_other_session`, only on Windows, and only when the
  caller has a session id. If the mirror ensure is not attachable, the original refusal is
  returned unchanged (clear error, no worse behaviour).
- The mirror ensure passes explicit per-call options (`sessions_only=True`,
  `unmanaged_spawn=True`) through the patched `gateway_runtime.py`; there is no process-wide
  environment flag, so overlapping ensures never change each other's spawn mode. The mirror
  daemon is always sessions-only (no second full gateway with shared messaging/cron config)
  and unmanaged (never the machine service that pins the original home).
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
- `test_gateway_session_isolate.py` - 19 tests (decision, real mirror builder on Windows,
  SQLite sidecar sharing with concurrent writes, replaced/deleted entry reconciliation,
  consistent named-profile root, baseline-vs-patched `attach_gateway` red/green, named-profile
  `connect_gateway` refusal path, per-call unmanaged spawn option and overlapping ensures).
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

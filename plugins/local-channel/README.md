# local-channel plugin

Registers the `local` platform (the gateway's local CLI / desktop channel) with the
Hermes platform registry so an enabled `platforms.local` entry in `config.yaml` loads
an adapter instead of logging `No adapter available for local` and sitting in
`retrying` with `error_code: adapter_unavailable`.

## Why

Local conversations are served by the runtime-owned `LocalSessionAdapter`
(`gateway/session_local.py`), built lazily by
`gateway/session_local_recovery.local_adapter(authority)`. It is not a bundled or
builtin platform, and `gateway/run_adapters.py: _instantiate_adapter` only checks the
platform registry and the `_BUILTIN_ADAPTERS` table (`api_server`, `webhook`,
`msgraph_webhook`). On Hermes 1.1.0 the full gateway (`gateway run`, not
`--sessions-only`) reconciles every enabled platform, so `local` gets `None`, is
stamped `retrying` / `adapter_unavailable` and retried forever (30s up to 300s).

## What it does

`adapter.py` registers `local` with `ctx.register_platform`. The adapter is a
`LocalSessionAdapter` subclass that resolves the gateway runner's active session
authority on each access, because the registry builds adapters before the session
authority exists. No credentials and no extra dependencies are needed.

## Install (per machine, after the PR is merged and Boss says go live)

1. Copy `plugins/local-channel/` into `%HERMES_HOME%\plugins\local-channel\`.
2. Add `local-channel` to `plugins.enabled` in `config.yaml` (or run
   `hermes plugins enable local-channel`).
3. Keep `platforms.local.enabled: true`.

## Verify

With the Hermes agent package on `sys.path`:

```
python -m unittest discover -s plugins/local-channel/tests -p "test_local_*.py" -v
```

Live check after a gateway start: `gateway_state.json` shows
`platforms.local.state: connected` and `gateway.log` shows `✓ local connected`
instead of `No adapter available for local`.

# cost-footer plugin (Hermes footer on every reply)

Location: `$HERMES_HOME/plugins/cost-footer/` (`__init__.py` in the live plugin dir, `prices.yaml`, `usage*.json`, tests `test_footer_*.py`).

## Current footer shape (Boss preference: plain text, NO emoji or icons)

Six lines, plain labels, top of reply unless configured otherwise. `Today:` sits alone on its own line and the plan limits are split across two lines because a single long plan line wraps on a phone:

```
Cost: $0.0010 · 1 call
In: 69.9k (64.6k cached) · Out: <0.1k
Today: $2.97
OpenKodo · 5h 1% of $37.50
Week 0% of $75 · Month 6% of $250
Context: 70k of 1M (7%)
```

- Line 4 is `<provider served> · <first window> <pct>% of <cap>`; line 5 carries the remaining windows joined with ` · `. `format_simple()` splits the single `limits` string returned by `limits_for()`/`_*_limits()` at the first `" · "` (`limits.split(" · ", 1)`): first part joins the provider, the rest becomes its own line. Keep the split generic so OpenKodo, OpenCode Go and GOAT all follow it.
- The monthly window is labelled **Month** (not Plan).
- Percentages are truncated to whole numbers (`int(pct)`), matching the existing display: 1.52 -> `1%`.
- No emoji or icon characters anywhere in the footer. Alert lines from the router (`⚠️` / `✅`) are a separate mechanism.
- `format_simple()` renders 6 lines; `_N2` regexes in `__init__.py` must stay in sync so `strip_footer()` removes the plain footer from model history. Current layers: L1 Cost, L2 In, L3 Today, L4 provider + first window, L5 `Week ...` line, L6 Context; the optional layers and broad L3/L4 patterns also keep older 5-line and 4-line stored footers strippable.

## Provider plan caps (`PLAN_CAPS` in `__init__.py`)

| Provider | 5h | Week | Month |
|---|---|---|---|
| OpenKodo | `$37.50` | `$75` | `$250` |
| OpenCode Go | `$20` | `$50` | `$100` |
| GOAT | `14` | `35` | `100` |

Limits come from the provider that mainly served the reply (`main_provider(served)` -> `limits_for(label)`). OpenKodo/OpenCode Go read cached usage JSON (`usage-openkodo.json`, `usage-opencode.json`); GOAT reads refusal-router's `usage-state-commandcode.json` and renders `5h`/`Week`/`Month` from `windows` (estimate, `~` prefix) or `real` (`fiveHour`/`weekly`/`monthly`, no `~`). The GOAT monthly number comes from `real.monthly` (written by the router's billing poll, cap 100); when the state file has no monthly window yet, `_goat_limits` shows `Month ~0% of 100` rather than dropping the part. GOAT parts are plain numbers (`of 14`, `of 35`, `of 100`) - no unit word. `SIMPLE_FOOTER = True` uses these; `SIMPLE_FOOTER = False` keeps the legacy two-line footer and `limits_segment()`.

## Workflow for a footer change

1. Re-read `__init__.py` right before editing: other Hermes sessions may be editing the same plugin concurrently (they leave dated `.bak-*` files and can change `format_simple`/regexes between your read and your patch). Check `ls -la __init__.py*` and read the current region; preserve newer edits rather than overwriting.
   - Detect the sibling writer instead of racing it: `/c/hermes/home/cache/pruned/` and `/c/hermes/home/logs/agent.log` show which session id is active; `state.db` (`sessions` / `messages`) shows the other session's user message — in a Slack thread every Retard message can spawn a NEW session, so a newer message may carry a superseding layout (e.g. plan caps, `Month` label, GOAT cap). Read the newest messages for that thread before deciding what the final shape should be.
   - If another session is mid-edit, wait until the file mtime is stable for ~60s and that session's last `agent.log` line is >60s old, then run the tests against ITS final version and only patch what is still wrong. Writing over an active writer just gets your version clobbered and can mix regexes from one version with a renderer from another.
2. Back up: `cp __init__.py __init__.py.bak-$(date +%Y%m%d-%H%M%S)-<topic>`.
3. Patch the limit renderers (`_openkodo_limits`, `_opencode_limits`, `_goat_limits`) via the shared `_limit_part()` helper; keep `format_simple` and `_N2` regexes aligned. For a line-layout change, also update the `len(lines)`/line-index assertions in `test_footer_plan.py` and `test_footer_tokens.py`.
4. Run all tests from the plugin dir: `python test_footer_plan.py test_footer_tokens.py test_footer_peak.py test_footer_limits.py` (each works with plain python, no Hermes needed).
5. Make the change live WITHOUT restarting the gateway (a restart can kill the active turn): call the control socket's `reload-plugins` verb via `query_gateway_control_checked(home, "reload-plugins", params={"home": str(home)})` from `gateway.control_socket`, using the packaged Hermes Python and the agent-payload `hermes-agent` dir on `sys.path` (native `C:/...` form; an MSYS `/c/Program Files/...` path inside `sys.path.insert` raises `ModuleNotFoundError: No module named 'gateway'`). A healthy answer has `reloaded: True` and includes `cost-footer` in `plugins`. `hermes gateway restart` is not needed for plugin code changes when this succeeds.

6. **Plugin code must survive a gateway hot-reload mid-turn.** Any process that triggers plugin re-discovery (another session, a tool, the dashboard, a CLI) replaces the plugin module's globals while a turn is in flight. The turn's held `transform_llm_output` callback still belongs to the OLD module instance, while `post_api_request` runs in the NEW one — so module-level accumulators like `_TURNS`/`_PENDING` end up in two different dicts and the footer silently vanishes (the transform sees an empty accumulator and returns `None`). Keep per-turn state in one process-wide sentinel module stored in `sys.modules` (e.g. `_hermes_cost_footer_shared_state`) and bind `_TURNS`/`_PENDING` to its dicts so old and new module instances share them; this also keeps today's totals from resetting. Verify with a small test that loads the module twice, calls `post_api_request` on the second instance for the same turn, and checks the first instance's `transform_llm_output` still renders a footer.

7. **Test the real reply path, not `hermes chat --oneshot`.** Plain `hermes chat -q "..."` (WITHOUT `--oneshot`) is the canonical client: it goes through the gateway as a `platform=local` session — the same runner path the Desktop/iOS mobile app uses. `--oneshot` runs the agent directly in-process and never exercises the gateway middleware/hooks. Confirm in `logs/gateway.log` that the turn shows `inbound message: platform=local` and `response ready: platform=local`, and take the footer from that printed reply. If the footer is missing there, check the log for a `gateway.run_plugin_rewire: Re-wired plugin handlers` timestamp between inbound and the provider call (or `dashboard-auth... registered password provider` lines) — that is the reload-race signature.
8. Append one short entry to the daily vault note with the verified test/reload result.
9. Only say "a gateway restart is needed" after `reload_gateway_plugins` fails - the control-socket reload makes both cost-footer and refusal-router `__init__.py` edits live without killing the active turn, and telling Boss to restart when the socket call would have worked leaves the change invisible.

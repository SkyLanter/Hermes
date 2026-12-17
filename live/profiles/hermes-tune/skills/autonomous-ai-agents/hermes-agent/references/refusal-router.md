# refusal-router (the "smart router" plugin)

The router that sits in front of the main-agent model calls. Config lives at
`$HERMES_HOME/plugins/refusal-router/router.yaml` (on this host:
`C:\hermes\home\plugins\refusal-router\router.yaml`). Its source is `__init__.py` in the same dir;
log is `refusal-router.log`, per-provider limit state is `limit-state-<name>.json`, usage state
`usage-state-<name>.json`, slot locks `slots-<name>/`, rotation counter `rotate-state.txt`.

## Editing a routing setting safely

1. **Back up first:** `cp router.yaml router.yaml.bak-$(date +%Y%m%d)-<what>` (same for
   `test_openkodo.py` if you change its expectations).
2. **Patch the scalar line only.** router.yaml is hot-reloaded on mtime change, so no gateway
   restart is needed for config edits. Plugin **code** (`__init__.py`) changes are not picked up
   until the plugin reloads: ask the running gateway to re-discover plugins through the control
   socket (`reload_gateway_plugins`, recipe in `references/cost-footer.md`) and check the answer
   lists the plugin as active; a full gateway restart is the fallback after active runs drain —
   avoid code edits for config-class requests.
3. **Verify the file parses and reads back** before trusting the live reload:
   `python -c "import yaml; c=yaml.safe_load(open(r'.../router.yaml')); print(c[...])"`.
4. **Prove the live reload** by grepping the log tail for the `loaded v...` line emitted when the
   config reloads, then confirm subsequent `PRIMARY-OK <provider>` entries.
5. Keep comments, `README.md`, `plugin.yaml` description, and `test_openkodo.py` expectations in
   sync with the value (grep for the old number/word across the folder; the docs often restate
   the cap).

## Making a chain provider the default chat model

To point Hermes's default chat (desktop, gateway, mobile app, CLI) at a provider
that is also in the router chain:

1. In `config.yaml`, add a top-level `providers:` entry for the chain provider
   (`base_url`, `api_mode: chat_completions`, `key_env`, `models: {"<model-id>":
   {context_length: ...}}` — quote the dotted model id; see
   `configuration.md`), set `model.provider: custom:<name>`,
   `model.default: <model-id>`, and keep `model.api_mode: chat_completions`.
2. **Add the model to `trigger_models` in `router.yaml`** (with `host:` of that
   provider if the same model id is served elsewhere). Without the trigger entry
   the router steps aside and Hermes calls that provider directly — no chain
   failover, no all-limited queue.
3. Set the `delegation` `fast` option's `provider`/`model` (line edit — no
   list-index syntax) and `delegation.provider`/`delegation.model` the same way,
   otherwise subagents stay on the old route.
4. Verify end to end: `hermes chat -q "Reply with exactly: ROUTER_OK"` in a new
   process, then grep `refusal-router.log` for the new session id and a line
   `PRIMARY-OK <provider>:<model> served_by=<model>`; the cost footer should name
   the provider. For the delegation route, call `delegate_task` with the `fast`
   option and check the returned `route.provider` / `route.model`.
5. No gateway restart needed for the default-model/provider change (config is
   read per turn/new session and matching cached agents are evicted); `router.yaml` edits
   hot-reload, and plugin code changes go live through the gateway control-socket
   `reload_gateway_plugins` call (or a restart as fallback).

## The knobs that matter

- `chain`: ordered preference list. On this host `[openkodo, opencode_go, commandcode]`; GOAT is
  the `commandcode` provider. **Never add Nebius to the chain** (standing user rule; no provider
  block for it).
- `rotation_mode`: `round_robin` shares load across the chain; `off` = chain order with the
  session_hash split for the tail providers.
- `split_mode: session_hash` + `split_ratio_goat`: with `rotation_mode: off`, the first provider
  in the chain always wins when healthy, and the remaining two (`opencode_go` / `commandcode`)
  are ordered per session by `sha1(session_id) < split_ratio_goat`. `0.7` = 70% of sessions try
  GOAT first (30/70 Go/GOAT); `0.5` is the default. Raising this does NOT move the first provider.
- `providers.<name>.max_concurrent`: cross-process in-flight cap enforced by lock files in
  `slots-<name>/` (stale after `timeout_s + 60` s); a full provider is skipped at once
  (`SKIP-FULL`). Change it when the plan's concurrency allowance changes. A 429 with a code in
  `overflow_codes` (OpenKodo: `concurrency_limit`) is a busy signal, not a limit.
- `goat_guard_5h_pct` / `goat_guard_weekly_pct` / `goat_guard_monthly_min_credits`: if GOAT is
  near a cap, hash-split GOAT-primary sessions start on OpenCode Go instead.
- `providers.commandcode.usage.caps_credits`: `{fiveHour: 14, weekly: 35, monthly: 100}` (GOAT
  plan caps in credits). `_WIN_LEN` / `_CAP_DEFAULT` in `__init__.py` mirror them (monthly = a
  30-day estimate window plus cap 100); add a window in BOTH places, otherwise the estimate is
  recorded but the footer has no cap to show it against. The billing poll
  (`credits.monthlyCredits` = credits LEFT) is stored as `real.monthly = {used: cap - left, cap,
  reset: 0, exceeded}` so the cost-footer's `Month` part reads real numbers when present.
- `fallback_enabled`, `sticky_ttl_s`, `error_to_next_provider`, `all_limited_wait_s`: refusal/
  limit behavior. All-limited waits `all_limited_wait_s` and retries — never falls to Hermes's
  active model.

## Time-boxed routing changes

For a temporary reweighting ("weight X toward Y until the reset, then go back"):

1. Edit the value now with a dated comment saying when it reverts.
2. Create a **one-shot, no-agent cron job** that reverts it: write a small Python script under
   `$HERMES_HOME/scripts/` that regex-replaces the line idempotently
   (`re.sub(r"(?m)^split_ratio_goat:\s*[0-9.]+\s*$", ...)`), asserts the target value is present
   (exit 1 otherwise), and prints one short confirmation line; then
   `cronjob_manage action=create` with `schedule` as an ISO timestamp, `timezone:
   America/Los_Angeles`, `no_agent: true`, `script: <name>.py`, `catch_up: true`, `repeat: 1`,
   `deliver: origin`. With `no_agent`, stdout is delivered verbatim and non-zero exit alerts.
3. Validate the regex against the live file on a copy before scheduling (do not run the revert
   early).

## Changing a provider's plan cap or concurrency limit

1. **Measure the real concurrency ceiling before setting it.** Probe the provider API directly
   (key from `.env`, never printed) with N parallel `POST <base_url>/chat/completions`, tiny
   `max_tokens` (4) and a short prompt; classify each response as `ok` / `concurrency_limit` 429
   / other. Step up (6, 12, 20, 24, 26, 28, 30) and repeat the top value 2-3 times. Live traffic
   from other Hermes sessions and machines shares the same account allowance, so the level that
   runs clean beside live calls is a few slots BELOW the documented account cap (e.g. account cap
   30, clean at 28, 29-30 intermittently returned `concurrency_limit`). Set `max_concurrent` to
   the measured-clean value, not the account cap: slot locks live in local `slots-<name>/` and do
   NOT sync, so each machine's cap must leave headroom for the others.
2. **Update every copy of the number and the dollar caps** (grep the plugin folder for the old
   value, plus the vault): `router.yaml` (`max_concurrent` + its header comments),
   `README.md`, `plugin.yaml` description, `__init__.py` module docstring (comment only — no
   restart needed), `cost-footer/prices.yaml` plan comment, `test_openkodo.py` slot assertions
   (acquire N slots, N+1th refused, "N slots busy" skip), and `HermesVault/Router.md`. The usage
   endpoint `https://api.openkodo.ai/api/plugin/usage` reports the live `plan` name and the
   `window_5h_used_pct` / `window_7d_used_pct` / `plan_used_pct` percentages; the code reads them
   from the endpoint, so caps appear only in comments/docs/tests, never as constants.
3. **Verify on all three machines, not just the NUC.** `plugins/` and the vault sync via
   Syncthing, so the NUC edit usually lands on Acer in seconds — but a machine whose Syncthing is
   not running keeps the old file indefinitely. Check each machine over SSH (`ssh acer` /
   `ssh scar`) by reading the value out of its `router.yaml`, then `scp` the changed plugin files
   and the vault note to any stale machine and confirm with `type <file>`.

## Pinning an exact model build across providers and machines

When asked to pin a specific build of the chat model (e.g. a dated Flash build) everywhere:

1. **Check each provider's live model list before editing.** Read the provider's key(s) from
   `$HERMES_HOME/.env` in code (never print them) and GET `<base_url>/models` for every chain
   provider (OpenKodo `https://api.openkodo.ai/v1/models`, OpenCode Go
   `https://opencode.ai/inference/go/openai/v1/models`, Command Code
   `https://api.commandcode.ai/provider/v1/models`). Print each DeepSeek entry's `id`, `name`,
   `canonical_id`, release/created fields.
2. **Use the explicit dated id when the list has one; never invent one when it does not.** If
   `...-1214` is listed (OpenKodo), set that exact id. If only the plain `deepseek-v4.1-flash`
   (or `deepseek/deepseek-v4.1-flash`) exists (OpenCode Go, GOAT), keep that exact provider id,
   confirm a `-1214` id is rejected with a tiny `max_tokens: 1` chat call (HTTP 400
   `not included` / `unsupported_model`), and report which build the plain id currently serves
   from its list metadata (`canonical_id`, display name, release date) or provider announcement.
   Never substitute an alias on one provider for a different provider's id.
3. **Apply the id to every layer on NUC, Scar and Acer** (see the sync section below): the
   provider block's `model:` in `router.yaml`; Hermes `config.yaml` (`model.provider:
   custom:<name>`, `model.default:`, `delegation.provider`/`delegation.model`, the `fast` option,
   and the top-level `providers.<name>` block with `base_url`, `api_mode: chat_completions`,
   `key_env`, `models: {"<id>": {context_length: ...}}`); and `trigger_models` with that
   provider's `host` so the router intercepts the new default.
4. **Exclusions are hard rules:** never pick `-fast`, `-ultrafast`, or `-uncensored` variants for
   the chain or active model. A disabled fallback stanza that mentions the uncensored model can
   stay (`fallback_enabled: false`), but state that it is off.
5. **Verify per machine:** run `hermes -z "Reply with exactly: OK"` (with `HERMES_HOME` set; on
   Acer use `C:\hermes\payload\venv\Scripts\python.exe -m hermes_cli.main -z ...` with
   `PYTHONPATH=C:\hermes\payload\hermes-agent`, set via a PowerShell script) and grep
   `refusal-router.log` for `PRIMARY-OK <provider>:<id> served_by=<id>`. Also verify each
   laptop's `config.yaml` parses with `yaml.safe_load` and shows the same default/delegation ids;
   config hashes differ legitimately (webapp/slack fields), router.yaml hashes must match.

## Syncing config/router edits across all three machines

When a request says "on all 3 machines" (NUC, `ssh acer`, `ssh scar`):

1. **Back up on every machine before editing.** Local: `cp <file> <file>.bak-$(date +%Y%m%d)-<what>`.
   Remote: `ssh host "cmd /c copy /Y C:\hermes\home\config.yaml C:\hermes\home\config.yaml.bak-<date>-<what>"`
   and the same for `plugins\refusal-router\router.yaml` / `test_openkodo.py`.
2. **Edit each machine's own files, not a Syncthing copy on faith.** Plugins/vault sync, but a
   machine with Syncthing stopped (or a stale conflict copy) keeps old content indefinitely —
   check the actual file over SSH, not mtime alone. A recent mtime does not prove freshness; compare
   the value/hash. For a stale laptop router, sync the whole canonical NUC `router.yaml` with `scp`
   instead of patching the stale copy piecemeal.
3. **List removals in `config.yaml`** (`delegation.backends.model_map.options` entries, etc.) cannot
   use `hermes config set` (it cannot address list elements and rejects container replacement).
   Write an idempotent Python script that reads bytes, regex-deletes the exact block allowing
   `\r?\n` (NUC config is LF; Acer/Scar config is CRLF), asserts exactly one match, rewrites, and
   prints the section. `scp` it to each laptop, run it with an explicit remote Python
   (`C:\hermes\home\tools\python-3.14.9+20261021-win32-x64\python.exe`), then delete the script.
   Verify locally with `HERMES_HOME="C:/hermes/home" hermes config get <path>` and remotely by
   grepping the delegation block for the removed/kept names.
4. **Router.yaml is byte-identical across machines.** Edit NUC, then `scp -q
   plugins/refusal-router/router.yaml host:C:/hermes/home/plugins/refusal-router/router.yaml` to
   Acer and Scar (also `test_openkodo.py` if its fixture changed). Verify with
   `Get-FileHash -Algorithm SHA256` over SSH against local `sha256sum`: all three router hashes
   must match. `config.yaml` hashes legitimately differ per machine (slack/webapp/local settings) —
   verify only the changed block there.
5. **Do not kill or restart anything.** Router config hot-reloads on mtime change; prove it by
   grepping the log for the new `loaded v...` line and a subsequent `PRIMARY-OK`. If a laptop's
   gateway is not running, the edited files are simply read when it next starts.

### SSH to the worker laptops (Acer / Scar)

- The remote shell is PowerShell: `&` command chaining throws `AmpersandNotAllowed` and bash eats
  `$_` inside double-quoted PowerShell snippets. Send ONE simple command per ssh call, or wrap
  cmd builtins as `ssh host "cmd /c del /Q C:\\path\\file"`.
- **For any multi-line or quoting-heavy remote PowerShell, use `-EncodedCommand` with UTF-16LE
  base64.** `B64=$(iconv -f UTF-8 -t UTF-16LE script.ps1 | base64 -w0); ssh host "powershell
  -NoProfile -OutputFormat Text -EncodedCommand $B64" 2>&1 | tr -d '\000' | grep -a -v
  'CLIXML|post-quantum'` — UTF-8 base64 yields CLIXML/empty output; `-OutputFormat Text` plus
  stripping NULs keeps it readable. This avoids all bash/PowerShell quoting problems with `$_`,
  regexes and multi-line scripts.
- **PowerShell double-quoted strings do NOT expand `\r\n`** — they insert the literal four
  characters, which turns a YAML config into one garbage line. Build newline-joined text with
  `@('line1','line2') -join "`r`n"`, or do `.Replace()` against a single-quoted literal block;
  detect the file's newline style (`if ($t.Contains("`r`n"))`) and keep it. After any remote
  edit, read the file back (base64 `[Convert]::ToBase64String([IO.File]::ReadAllBytes('C:\path'))`
  → local `base64 -d`) and parse with `yaml.safe_load` locally; check the exact `model`,
  `delegation`, `providers` sections before claiming success.
- **ssh/EncodedCommand has a command-line size limit** (~8K chars on Windows); pushing an 11 KB
  `router.yaml` through it fails silently. Transfer whole files with
  `MSYS_NO_PATHCONV=1 scp -q <local> host:"C:/hermes/home/..."` after backing up remotely, then
  compare `Get-FileHash -Algorithm SHA256` against local `sha256sum`.
- `findstr` output can look empty or incomplete through PowerShell quoting; verify content with
  `ssh host "type C:\\path\\file"` piped to `grep` locally. `type` output can mangle UTF-8
  punctuation in display (`·` shows as `A�`), so use `Get-FileHash` when byte identity matters and
  `type | grep` only for ASCII keys/values.
- Never restart/sleep a machine over SSH; a stale synced file is fixed by copying the file, not
  by restarting Syncthing or the host.

### Searching and concurrent edits on the NUC

- Do NOT run a recursive grep across all of `C:\hermes\home` — `skills/.curator_ledger.jsonl` is
  tens of MB and one match dumps >50 MB into the result / times out. Use the `search_files` tool
  with a narrowed path (the plugin folder, the vault) or limit to `plugins/refusal-router/*.yaml`.
- Another Hermes session (cron, device worker, or a parallel base job) can edit the same router
  and config files while you work. Before patching, `ls -la --time-style=full-iso` the target
  files; after patching, re-grep to confirm your value survived, and re-read before any second
  edit. The NUC may change again after you already pushed router.yaml to the laptops (new
  `*.bak-*` appears, mtime moves); re-hash all three and re-`scp` if the NUC moved, then re-verify
  the model ids and hashes immediately before replying.

## Tests

Never run `test_router.py` inside the live plugin dir: it writes `route-notes.json`, limit-state
files and `refusal-router.log` relative to the module dir, can rotate the live log, and the long
suite can stall mid-run (seen hanging after the v1.5 quota checks, same on an unmodified copy).
To verify a usage/poll/cap edit, copy `__init__.py` + `router.yaml` to
`$HERMES_HOME/cache/scratch/<dir>/` and drive it with a short inline script: stub
`m._usage_file` to a tempdir, stub `m._http_get_json` to a fake billing payload
(`{"credits": {"monthlyCredits": N}, "windowLimits": {"fiveHour": ..., "weekly": ...}}`), call
`m._usage_poll_exec(...)` and `m.usage_record(...)`, then print the state JSON to confirm
`real.monthly` and the `windows.monthly` cap. Back up before editing and note in the reply when a
suite stall is pre-existing (prove it by running the same test on the pre-change copy).

Run `python test_openkodo.py` in the plugin dir: it covers chain order, the split ratio range
(400 sessions), slot acquire/refuse/reclaim, and the middleware flow. Expect your ratio/slot
edits to require updating its assertions. When removing a model from `trigger_models`, update the
sample `model=` and `base_url=` in the test's `run()` fixture to a remaining trigger (the current
default model/provider) — otherwise the middleware correctly steps aside as non-trigger and every
flow check fails with `CALLS == []` before provider logic is reached. The middleware section
imports the providers' client
library (`openai`); if the shell's Python lacks it those bottom checks fail with
`router-error:ModuleNotFoundError` — that is the local interpreter, not the config change, so
report the config/split/slot results that did pass rather than claiming the whole suite is
green. Likewise, if the slot acquire/refuse/reclaim checks pass but the middleware flow checks
fail with empty recorded calls (`CALLS == []`) while the live log still shows `PRIMARY-OK`, the
test harness has drifted from the current router code — report the slot results and the live
`PRIMARY-OK` evidence, and say the middleware assertions are failing pre-existing, rather than
attributing them to your cap edit.

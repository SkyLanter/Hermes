# Providers & Model Aliases

Set via `hermes model` (picker) or `hermes setup`. 35+ provider profiles ship as
plugins under `plugins/model-providers/`; user plugins of the same name override.
Full docs: https://hermes-agent.nousresearch.com/docs/integrations/providers

### Providers

| Provider | Auth | Key env var(s) |
|----------|------|----------------|
| openrouter | API key | `OPENROUTER_API_KEY` |
| anthropic | API key | `ANTHROPIC_API_KEY` (also `CLAUDE_CODE_OAUTH_TOKEN`) |
| nous | OAuth device code | `hermes auth add nous` (or `NOUS_API_KEY`) |
| openai-codex | OAuth | `hermes auth add openai-codex` |
| qwen-oauth | OAuth (discontinued) | Existing `~/.qwen/oauth_creds.json` only; new users pick `alibaba-token-plan`, `alibaba-coding-plan` or `alibaba` |
| minimax-oauth | OAuth | `hermes auth add minimax-oauth` |
| gemini | API key | `GOOGLE_API_KEY` or `GEMINI_API_KEY` |
| xai | API key | `XAI_API_KEY` (SuperGrok OAuth also supported) |
| deepseek | API key | `DEEPSEEK_API_KEY` |
| zai (GLM) | API key | `GLM_API_KEY` / `ZAI_API_KEY` |
| minimax / minimax-cn | API key | `MINIMAX_API_KEY` / `MINIMAX_CN_API_KEY` |
| kimi-coding / -cn | API key | `KIMI_API_KEY` / `KIMI_CN_API_KEY` |
| alibaba (+coding-plan) | API key | `DASHSCOPE_API_KEY` / `ALIBABA_CODING_PLAN_API_KEY` |
| xiaomi | API key | `XIAOMI_API_KEY` |
| huggingface | Token | `HF_TOKEN` |
| fireworks / novita / nvidia / deepinfra / gmi / arcee / stepfun / upstage / kilocode / ai-gateway / opencode-zen / opencode-go / ollama-cloud | API key | `<NAME>_API_KEY` |
| bedrock / vertex / azure-foundry | Cloud SDK / key | AWS SDK creds / Vertex ADC / `AZURE_FOUNDRY_API_KEY` |
| custom | Config | `model.base_url` + `model.api_key` in config.yaml |

GitHub Copilot (`copilot`, `copilot-acp`) is a labs plugin, not core: `hermes plugins install github-copilot`, then `hermes auth add copilot` (https://github.com/NousResearch/hermes-labs-plugins/tree/main/github-copilot).

Multiple credentials per provider pool and rotate automatically (`hermes auth`).
Fallback chain when the primary fails: `hermes fallback add|remove|list`.

### Rotating an API key in `.env` (safe swap)

The key lives in `$HERMES_HOME/.env`. A running gateway usually re-reads `.env`
into its own `os.environ`, so the swap often lands with **no restart** — but that
is an empirical question, not an assumption: read the live gateway process env
first (step 6). `hermes auth refresh` only refreshes pooled OAuth tokens. Never
echo the value anywhere.

1. **Stage the key, don't type it on a command line.** A key on a shell command
   lands in shell history and in command logs. Write it once to a scratch file
   (`$TMPDIR`), have the test/update script read that file, and delete the file
   at the end. When printing anything about it, print only length and prefix
   (`236 chars, 'v1.'`) — never the value, not even truncated mid-string.
2. **Probe before touching `.env`.** One minimal `POST <base_url>/chat/completions`
   with the target model and `max_tokens` ~8, via `urllib` reading the key from
   the scratch file: a `200` plus the echoed `model` proves auth + model access.
   Also probe the **old** key. If the old key still returns 200, nothing is
   broken yet, so you can report status and defer the restart instead of bouncing
   a live gateway on the spot — that distinction is what keeps an unattended swap safe.
3. **Back up two ways.** Copy the whole file to `.env.bak-keyrotate-<timestamp>`
   and write the raw old value to `.secrets/<provider>_api_key.old`. Do it even
   when `$HERMES_HOME` is not a git repo — the point is a one-command rollback.
4. **Find every alias of the same secret.** The same key is often duplicated
   under a second name (`OPENAI_API_KEY` next to `OPENAI_BASE_URL` pointing at
   the same provider endpoint is the usual offender). Compare values in code and
   update every match; miss one and a fallback/OpenAI-compat path keeps using the
   dead key while the main path looks healthy. List var names only
   (`grep -o -E '^[A-Za-z0-9_]+' .env`), never values.
5. **Rewrite atomically and verify masked.** Edit the lines in Python, write to
   `.env.tmp`, `os.replace` it, then re-read and assert the new value equals what
   you staged plus that the line count is unchanged. `auth.json` holds only a
   `secret_fingerprint` for env-sourced keys — it needs no edit.
6. **Check the LIVE gateway env before you bounce anything.** Cron jobs (`cron`/
   `jobs.json`, e.g. a busy loop job) dispatch inside the gateway process, so they
   only use the new key once that process holds it. Read the running gateway's
   environment directly instead of guessing — this is the ground truth (no psutil
   needed; `NtQueryInformationProcess` + `ReadProcessMemory` on the PEB):

   ```python
   import ctypes, struct
   k32 = ctypes.WinDLL("kernel32"); ntdll = ctypes.WinDLL("ntdll")
   h = k32.OpenProcess(0x0410, False, PID)          # QUERY_INFORMATION|VM_READ
   buf = ctypes.create_string_buffer(48); ret = ctypes.c_ulong()
   ntdll.NtQueryInformationProcess(h, 0, buf, 48, ctypes.byref(ret))   # st==0
   peb = struct.unpack_from("<Q", buf.raw, 8)[0]     # PEB at offset 8, not 0
   # ReadProcessMemory(peb+0x20) -> ProcessParameters; its 0x78 UNICODE_STRING
   # (length:2, buffer:8) points at the env block; decode utf-16-le.
   ```

   Compare the `NEBIUS_API_KEY=` / `OPENAI_API_KEY=` lines against the `.env`
   value in code and print only booleans. `scripts/read-process-env.py [pid]
   [VAR ...]` runs this walk for you (defaults to `gateway.pid`, exit 1 = stale
   key, prints only length + fingerprint) — use it instead of hand-writing the
   ctypes. **Do NOT trust `auth.json`'s
   `secret_fingerprint` as proof** — any CLI process (`hermes gateway status`)
   re-reads `.env` and rewrites that fingerprint, so it looks updated while the
   live gateway may still hold the old key.

   Only if the live env still shows the old key: ask the user with the exact
   command named (`HERMES_HOME=... hermes gateway restart`) rather than bouncing
   it mid-turn — a restart kills the turn that requested it, and a manually-run
   gateway (see `hermes gateway status`) can stop without auto-relaunching and
   take Hermes dark. Verify from a detached helper that survives the restart, or
   accept that the confirmation must come after the relaunch.
7. **Report shape:** which file/vars changed, backup paths, the live probe result
   for both keys, the model string used (and that no cheaper/-fast variant got
   introduced), and whether a restart is still needed (usually: no, per step 6). Never paste the key into Slack, a
   skill, the vault, or a cron prompt — if the user pasted it in chat, tell them
   to rotate it after the swap is confirmed and delete the message.

### Local LM Studio endpoint (alongside a cloud default)

Wire a local model as an *alias* so the cloud default stays untouched:

```yaml
model_aliases:
  local-qwen:
    model: huihui-qwen3.5-9b-abliterated
    provider: lmstudio          # NOT `custom` — the lmstudio profile adds reasoning_effort
    base_url: http://localhost:1234/v1
    key_env: LM_API_KEY         # .env: LM_API_KEY=lm-studio (dummy), LM_BASE_URL=...
```

`hermes config set model_aliases.local-qwen.<field> <value>` works (the setter warns
"not a recognized key — saved anyway"; that warning is cosmetic here).

- **Hermes requires a >=64K context window** (`_enforce_minimum_context` in
  `agent/agent_init.py`); below it agent init raises and the CLI reports the misleading
  "conversation has grown too long". Reload the model at 64K+, not 8K/16K:
  `lms load <model> -c 65536 --parallel 1 --identifier <model> -y` (unload the old
  instance first, or the new one becomes `<model>:2`).
- Only `provider: lmstudio` may run *below* 64K, and then only with an explicit
  `model.context_length` pin — which is global and would clamp the cloud default, so
  raising the server context is the safe fix.
- Hermes sends **no `max_tokens`** for these aliases (agent.max_tokens is None), so a
  thinking model is not capped; confirm in the LM Studio server log request body.
- **The window silently reverts**: the single lever is `~/.lmstudio/settings.json` →
  `"defaultContextLength": {"type": "custom", "value": 65536}`. It ships at **8192** and governs
  every load that passes no explicit `context_length` — including Hermes' own preload
  (`POST /api/v1/models/load {"model": …, "echo_load_config": true}`, which only carries a
  context when `model.context_length` is pinned in config) and JIT loads. Symptom at 8192: a
  desktop turn either raises `_enforce_minimum_context` ("AI service could not complete this
  request") or is blocked client-side with "conversation has grown too long" while the LM Studio
  log shows no `POST /v1/chat/completions` at all — i.e. nothing reached the server.
  Verify with `n_ctx_slot` in the server log after each of: `/api/v1/models/load`, a cold Hermes
  turn, and a direct chat completion with the model unloaded (JIT).
- Do NOT put it in `http-server-config.json` (`defaultContextLength` there is ignored), and a
  hand-written `user-concrete-model-default-config/<publisher>/<model>.json` is not honoured by
  the API load path.
- `lms load … -c 65536` only fixes the instance you start; the next JIT/TTL reload drops back to
  the settings.json default, so fix the setting, not just the load.
- **`lms load` TTL**: `--ttl 0` is rejected ("must be at least 1"); a year works, blank = never.
- `--parallel 1` **does** take effect from the CLI (`lms ps` then shows `PARALLEL 1`) and it is the biggest
  generation-speed lever on an 8 GB card (~2x at 64K): parallel 4 splits the window into four slots and halves
  each reply. The engine logs `kv_unified = true`, so slots share one pool rather than `context/4` each. When the
  column and the server log disagree, trust the log.
- Context is probed from LM Studio's `/api/v1/models` `loaded_instances[].config.context_length`
  with a **30s in-process TTL**, so a freshly reloaded model can still report the old
  window for up to 30s after the reload.
- Verify: `hermes chat -m <alias> -q "..."` and check the LM Studio log for the POST
  (prompt tokens prove the window; a full-toolset prompt is ~14K tokens).

### User-defined model aliases

Work with `/model <name>` in CLI and every gateway platform. Resolved by
`hermes_cli/model_switch.py::resolve_alias()`; user aliases are checked BEFORE
the built-in table, so a user `sonnet`/`grok` shadows the built-in.

```yaml
# Full form
model_aliases:
  fav:
    model: claude-sonnet-4.6
    provider: anthropic
  local-qwen:
    model: qwen3.5:397b
    provider: custom
    base_url: "https://ollama.com/v1"
  theta:
    model: theta-1
    provider: custom
    base_url: "https://theta.example.com/v1"
    key_env: THETA_API_KEY        # or: api_key: "${THETA_API_KEY}"

# Short form ("provider/model"), also via CLI:
#   hermes config set model.aliases.fav openrouter/anthropic/claude-sonnet-4.6
model:
  aliases:
    fav: openrouter/anthropic/claude-sonnet-4.6
```

`/model fav` — session-scoped; add `--global` to persist as default.

An alias with its own `base_url` authenticates with its own credential
(`api_key`, which also accepts a `"${VAR}"` reference, or `key_env`). With
neither set the key is resolved from the alias HOST, never carried over from
the provider that was active before the switch.

Built-in aliases (catalog-resolved against the active provider): `sonnet`,
`opus`, `haiku`, `claude`, `gpt5`, `gpt`, `codex`, `o3`, `o4`, `gemini`,
`deepseek`, `grok`, `llama`, `qwen`, `minimax`, `nemotron`, `kimi`, `glm`,
`step`, `mimo`, `trinity`.

# Configuration, Toolsets & Voice

Edit with `hermes config edit` or `hermes config set section.key value`.
Full reference: https://hermes-agent.nousresearch.com/docs/user-guide/configuration

### Config Sections (most-used keys)

| Section | Key options |
|---------|-------------|
| `model` | `default`, `provider`, `base_url`, `api_key`, `context_length`, `aliases` |
| `agent` | `max_turns` (90), `tool_use_enforcement`, `service_tier`, `verify_on_stop` |
| `terminal` | `backend` (local/docker/ssh/modal/daytona/vercel_sandbox, or a plugin backend like singularity), `cwd`, `timeout` (180) |
| `compression` | `enabled`, `threshold` (0.50), `target_ratio` (0.20) |
| `display` | `skin`, `interface` (cli/tui), `language`, `show_reasoning`, `show_cost`, `pet` |
| `approvals` | `mode` (smart/manual/off), `timeout`, `cron_mode` |
| `stt` | `enabled`, `provider` (local/groq/openai/mistral/elevenlabs/deepinfra) |
| `tts` | `provider` (edge/elevenlabs/openai/minimax/mistral/neutts/gemini/piper/kittentts/deepinfra/xai) |
| `memory` | `memory_enabled`, `user_profile_enabled`, `provider`, `write_approval` |
| `security` | `redact_secrets`, `website_blocklist` |
| `browser` | `headed` (false), `engine` (auto/lightpanda), `executable_path` ("" = auto-detect Chromium), `user_data_dir` ("" = fresh ephemeral profile per session), `chromium_args` ([]), `command_timeout` (Chromium launch timeout floor), `cloud_provider`, `cdp_url`, `use_real_profile` |
| `delegation` | `model`, `provider`, `max_concurrent_children`, `max_iterations` (50), `max_spawn_depth` |
| `checkpoints` | `enabled`, `max_snapshots` (50) |
| `curator` | `enabled`, `consolidate` (false, opt-in aux-model consolidation), `interval_hours`, `stale_after_days` |

`hermes config check` reports sections missing from an older config.

### Changing the default model, provider and delegation routes

```bash
hermes config set model.provider <provider>   # e.g. nebius
hermes config set model.default <model-id>
hermes config get model.default               # read-back IS the verification
```

- The CLI subcommands work while the desktop app holds the single-instance
  lock; only launching a chat surface (`"Hermes Agent.exe" --help`) exits with
  "another Hermes Desktop instance holds the single-instance lock". Do config
  work through `hermes config …`, not the app exe.
- **Children do not ride on `model.default` when `delegation.backend` is
  `model_map`.** Every subagent takes the route named in
  `delegation.backends.model_map.options` (usually `fast`), so switching the
  default alone leaves delegated work on the old model. Change that route's
  `model`, and/or pin `delegation.model` + `delegation.provider` as a
  belt-and-braces override.
- **Dotted model ids break `hermes config set`.** The setter splits the path on
  every `.`, so `hermes config set providers.p.models.deepseek-v4.1-flash-1214.context_length 1000000`
  writes a nested `deepseek-v4: {1-flash-1214: {...}}` entry and reports success.
  Any key path that contains a version-dotted model id must be edited in place
  (backup, then exact line replacement); quote the model id in YAML
  (`"deepseek-v4.1-flash-1214":`). `hermes config set` also rewrites the whole
  file with CRLF line endings, which makes the diff look like every line
  changed — after a CLI set, or if you need a small diff, restore from backup
  and apply the intended lines with a Python line-level script preserving the
  file's original newline. Switching `model.provider` also silently clears
  `model.api_mode` (`Cleared model.api_mode ... belonged to <old provider>`);
  re-add `api_mode: chat_completions` when the new provider needs it.
- **Custom endpoint as the default provider:** add a top-level `providers:`
  mapping entry (`base_url`, `api_mode: chat_completions`, `key_env`, and
  `models: {"<model-id>": {context_length: ...}}`), then set
  `model.provider: custom:<name>` and `model.default: <model-id>`. The same
  `custom:<name>` value works for `delegation.provider` and list-option
  providers.
- **No list-index syntax.** `hermes config set` splits the key on `.` into dict
  keys, so `delegation.backends.model_map.options[0].model` reports success while
  creating a literal `options[0]:` mapping beside the list (visible with
  `config get`). `hermes config unset <that key>` cleans it up; setting the whole
  `options` list trips the container-type guard.
- For that one list element: copy `config.yaml` to
  `config.yaml.bak-<timestamp>`, assert the exact line is unique in the file
  (and sits under the route you mean), then replace just that line in place.
  Match the file's real line ending in the search and replacement string
  (`newline=""` read, `\r\n` on this host) or the match silently fails. Verify
  with `hermes config get <path>` and **do not gate the edit on `yaml.safe_load`**:
  PyYAML is not importable from the interpreters on this host, so a yaml-parsing
  verification aborts after the backup and writes nothing while looking like a
  failed edit. `config get` pretty-prints the list — that read-back is the proof
  the route changed. Never re-dump parsed YAML: it drops formatting you did not
  intend to touch.
- **`HERMES_HOME` must use forward slashes.** `HERMES_HOME=C:\hermes\home`
  makes the CLI resolve a different home: it writes a stray directory (e.g.
  `C:\hermes\home\hermeshome\config.yaml`) and reports "✓ Set ..." while the
  real config is untouched. `HERMES_HOME="C:/hermes/home"` is the form that
  works. After any config CLI call, confirm the change landed in the file you
  expect (read it, or `hermes config get <key>`), and delete any stray
  directory the run created.
- **Prove a model switch with a live subagent, not just a read-back.** Read-back
  shows the file changed; it does not show the routing works. Spawn one
  `delegate_task` on the route you changed and check the reported model id and
  provider — the fast route reports the model it actually ran as. For the chat
  side, one `hermes chat -q "Reply with exactly: LOCAL_OK"` is the cheap
  end-to-end proof: a new CLI process reads the new default and prints a real
  reply, so a local model that is loaded but unroutable fails there instead of
  silently on the user's next turn.
- A model change applies to NEW sessions, cron runs and subagents. A running
  session keeps the model it started with until reset; say that plainly instead
  of implying the current turn swapped. The gateway reads config per turn/new
  session and evicts a cached agent whose model differs from the config, so a
  default-model/provider change needs **no gateway restart**; only plugin code
  or `plugins.enabled` changes do.
- Cron jobs with `"model": null` inherit the new default; jobs pinned to a model
  string keep using it — grep `cron/jobs.json` for `model` before claiming "zero
  calls" of the old model. A long-running loop job that names a model keeps
  running on the OLD model after a default switch, which is the usual reason a
  loop "ignores" the new one.

### Toolsets

Enable/disable via `hermes tools` (interactive) or `hermes tools enable/disable NAME`.
Full enumeration: `TOOLSETS` dict in `tools/toolsets.py` (`_HERMES_CORE_TOOLS` is the default bundle most platforms inherit).

| Toolset | What it provides |
|---------|-----------------|
| `web` / `search` | Web search + extraction / search-only subset |
| `browser` | `browser_exec` (Python CDP helpers), `browser_cdp`, `browser_dialog`, `browser_vault` — local Chromium, a cloud provider, or `/browser connect`. Disable this toolset to turn browsing off |
| `terminal` | Shell commands and process management |
| `file` | File read/write/search/patch |
| `code_execution` | Sandboxed Python execution |
| `coding` | Code-editing helpers (LSP-backed) |
| `computer_use` | Desktop GUI control (cua-driver) |
| `vision` | Image analysis |
| `image_gen` | Image generation and image-to-image editing |
| `video` / `video_gen` | Video analysis / video generation |
| `x_search` | X (Twitter) search (X OAuth or API key) |
| `tts` | Text-to-speech |
| `skills` | Skill browsing and management |
| `memory` | Persistent cross-session memory |
| `session_search` | Search past conversations |
| `context_engine` | Pluggable context-engine hooks |
| `project` | Named multi-folder workspace tools |
| `delegation` | Subagent task delegation |
| `cronjob` | Scheduled task management |
| `clarify` | Ask user clarifying questions |
| `todo` | In-session task planning |
| `kanban` | Multi-agent work-queue tools (gated to workers) |
| `debugging` | Extra introspection tools (off by default) |
| `safe` | Minimal low-risk toolset for locked-down sessions |
| `discord`, `discord_admin` | Service integrations (gated on their credentials). `homeassistant` (`ha_*` tools), `spotify` (`spotify_*` tools), `yuanbao` (`yb_*` tools) and `feishu_doc` / `feishu_drive` (`feishu_*` tools) are not built in: they come from the `homeassistant` / `spotify` / `yuanbao` / `feishu` catalog plugins (`hermes plugins install <name>`) |

Camofox is no longer built in: `hermes plugins install camofox` adds it as the `camofox` toolset with its own browser tools. Existing Camofox setups are migrated automatically on `hermes update`.

Tool changes take effect on `/reset` (new session) — never mid-conversation, to preserve prompt caching.

## Voice

### STT (Voice → Text)

Voice messages from messaging platforms are auto-transcribed.

```yaml
stt:
  enabled: true
  provider: local   # local (faster-whisper, free) | groq | openai | mistral | elevenlabs | deepinfra
  local:
    model: base     # tiny, base, small, medium, large-v3, turbo
```

Auto-detect priority: local faster-whisper (`python -c "import pm; pm.sync_venv(['stt-whisper'], explicit=True)"`) → Groq (`GROQ_API_KEY`, free tier) → OpenAI (`VOICE_TOOLS_OPENAI_KEY`) → Mistral Voxtral (`MISTRAL_API_KEY`).

### TTS (Text → Voice)

| Provider | Env var | Free? |
|----------|---------|-------|
| Edge TTS (default) | None | Yes |
| ElevenLabs | `ELEVENLABS_API_KEY` | Free tier |
| OpenAI | `VOICE_TOOLS_OPENAI_KEY` | Paid |
| MiniMax | `MINIMAX_API_KEY` | Paid |
| Mistral | `MISTRAL_API_KEY` | Paid |
| Gemini | `GOOGLE_API_KEY` | Free tier |
| NeuTTS / Piper / KittenTTS (local) | None | Free |

Voice commands: `/voice on` (voice-to-voice), `/voice tts` (always voice), `/voice off`.

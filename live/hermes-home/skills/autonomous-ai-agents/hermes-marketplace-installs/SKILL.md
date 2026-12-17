---
name: hermes-marketplace-installs
description: "Use when installing Hermes catalog plugins or skills."
version: 1.0.0
metadata:
  hermes:
    tags: [hermes, plugins, skills, catalog, install, verification]
---

# Hermes marketplace installs

Installing catalog plugins and official optional skills, then proving they load.

## Always start by reading current state

```bash
hermes plugins list --plain --no-bundled   # never reinstall what is already enabled
hermes skills list                         # hub-installed vs builtin vs local
```

`hermes plugins list` without `--plain` prints a 137k-char table — always pass
`--plain --no-bundled`.

## Install

```bash
hermes plugins install <catalog-name> -y
hermes skills install official/<category>/<skill-name> --yes
```

Skills go to `$HERMES_HOME/skills/<category>/<name>/`; plugins to
`$HERMES_HOME/plugins/<name>/`. Neither needs a gateway restart: plugins are
wired by `gateway.run_plugin_rewire` on the next message, and skills enter the
index on the next session/turn.

## Discover what is free

- Official optional skills ship on disk inside the installed payload:
  `<agent-payload>/hermes-agent/optional-skills/` — walk it and read each
  `SKILL.md` frontmatter (`description`, `required_environment_variables`,
  `required_commands`) instead of scraping the fixed-width `skills browse` table.
- `hermes skills search "<query>" --source official --limit 200 --json` returns
  clean JSON but caps at 50 results per query; page the query set by category.
- Plugin catalog is cached at `$HERMES_HOME/cache/plugin-catalog.json`
  (`entries[]` with `tier: official|verified|community`); filter descriptions for
  paid/subscription/prepaid to build the cost list for the owner.

## Verify — do not trust the install banner

```bash
hermes plugins doctor <name>       # wants 'OK: ... registration passed'
hermes skills list | grep <name>   # confirm the skill folder landed
```

A missing line in `hermes skills list` is usually a wrapped table row, so also
`ls -d $HERMES_HOME/skills/*/<name>` before concluding an install failed.

## Pitfalls

- **Windows desktop installs live under `C:\Program Files\WindowsApps\...`,
  which is ACL-protected.** `pip install --target` into that venv fails with
  `PermissionError: [WinError 5]`. So a plugin whose manifest declares Python
  deps (e.g. `rehearse` → opencv-python-headless, `hermes-telemetry` → watchdog)
  cannot be satisfied from the CLI; the desktop app must rebuild the artifact.
  Report it — don't fabricate a fix and don't restart the gateway to try.
- `hermes pm repair` claims to fix out-of-sync venvs but the packaged venv's
  `pyvenv.cfg` points at a `C:\runner\_work\...` build path, so it does nothing.
- Plugins that are UI-only (memory-wiki, inbox, mcp-serve, agent-importers) report
  `0 tool(s), 0 hook(s)` and are still fine — that is their real registration surface.
- Portable Agent Plugins v1 packages install **disabled** by default.
- Git-repo plugins whose Hermes manifest lives in `.hermes-plugin/` (obra/superpowers) fail enable on Hermes v1.0.0 with 'unsupported Agent Plugins schema'. Fix: after `hermes plugins install <repo>`, copy `.hermes-plugin/plugin.yaml` + `.hermes-plugin/__init__.py` into the plugin root beside `skills/`, then `hermes plugins enable <name>`; `hermes plugins doctor <name>` should print 'registration passed'.
- Community hub skills with a 'caution' verdict block install (need `--force`); some crash the CLI rendering findings with `rich.errors.MarkupError` (last30days). Fallback: clone the repo and `cp -r <repo>/skills/<name> "$HERMES_HOME/skills/<category>/<name>"`; verify with `hermes skills list` (long names are truncated with `…`).
- `graphify install --platform hermes` hardcodes `%LOCALAPPDATA%\hermes\skills\graphify` on Windows, which is wrong when HERMES_HOME is `C:\hermes\home`; copy the repo's `skills/graphify` folder into `$HERMES_HOME/skills/research/` instead.
- `uv` installed via `py -3.12 -m pip install --user uv`; pip --user scripts land in `%APPDATA%\Python\Python312\Scripts` (not on bash PATH by default). `uv tool install` bins go to `~/.local/bin` (already on PATH). Add extensionless bash shims in `C:\hermes\home\bin` for pip --user CLIs (skillspector, skill-seekers) because bash ignores `.cmd` wrappers unless named with the extension.
- claude-mem: install with `CLAUDE_MEM_ONLINE_OPTIN=false npx claude-mem install --ide hermes --runtime worker` (if npx says 'claude-mem is not recognized', run `node <npm-cache/_npx/*/node_modules/claude-mem>/dist/npx-cli/index.js install ...`). It edits config.yaml (memory.provider: claude-mem + mcp_servers.claude-mem) and starts a Bun worker. `--provider host` fails unless an OpenAI-compatible observer listens on 127.0.0.1:37777/37778; default provider is `claude` (uses the Claude Code CLI).

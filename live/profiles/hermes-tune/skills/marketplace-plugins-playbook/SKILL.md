---
name: marketplace-plugins-playbook
description: "Use when choosing a Hermes plugin for a job."
version: 1.0.0
author: Boss (Tien) via Hermes
tags: [hermes, plugins, market, telemetry, security, wiki, cron]
related_skills: [llm-wiki, hermeswatcher-second-brain, obsidian, hermes-agent]
---

# Marketplace plugins playbook (Hermes, Windows laptop "Tien")

## When to Use

Use this whenever Boss asks which plugin/skill fits a job, or to check/change one of the plugins below. Load it before installing anything from the Hermes Market.

Always set `HERMES_HOME='C:\hermes\home'` before any hermes command (`export HERMES_HOME='C:\hermes\home'` in bash, `$env:HERMES_HOME='C:\hermes\home'` in PowerShell).
Never print .env values, tokens or secrets. Never restart the gateway yourself; if a plugin needs a restart, say "restart needed" in your report.
Free only. Anything paid, a trial, or needing a card: list it for Boss, don't install or buy.
Reports to Retard in #retard-hermes (C0CQTK01328) open with the literal Slack mention `U0CQLRR2GUT` in angle brackets (less-than, @, U0CQLRR2GUT, greater-than, no spaces, first characters). Never type the display name `@Retard` as text — that does not notify him. Boss is `@Tien`.

## What's installed (checked 8:20 PM PT, Dec 8 2026)
Shipped defaults, all enabled: google, hermes-mobile-app-connector, qqbot, weixin. Everything else below was installed on purpose.
| Plugin | Tier | State | Notes |
| --- | --- | --- | --- |
| memory-wiki (catalog id hermes-memory-wiki) | official | enabled | dashboard/Desktop page only, no tools |
| inbox | Nous Labs (community tier) | enabled | read-only CLI + /inbox |
| hermes-security | official | enabled | security toolset, /security |
| mcp-serve | official | enabled | hermes mcp-serve (stdio MCP server) |
| agent-importers | official | enabled | hermes import-agent |
| hermes-telemetry | community (nujovich) | enabled | observe mode (set Dec 8; live gateway still enforces until restart), $5/day, $100/month warnings |
| rehearse | community (flamiinngo) | enabled | /rehearse + tools |
| claude-subscription-directsdk-experimental | official | enabled | model provider option only |
| advanced-delegation | official | enabled | advanced-delegation:model-routing skill (pin model routing) |
| hwiki | community (ottosulin) | enabled | markdown wiki memory; not the same as memory-wiki |
| hermes-monid | git (Adolanium) | not enabled | installed from GitHub, left off |

## 1. Memory Wiki (memory-wiki)
When: Boss wants to browse what Hermes has worked on, or audit what is in MEMORY.md / USER.md.
How: open the Hermes dashboard (hermes dashboard) and use the Memory Wiki tab, or turn on the Desktop page under Capabilities > Plugins > Memory Wiki (it ships off). It builds subject pages and daily logs from state.db and shows memory read-only. No LLM calls, no writes, no tools or hooks, so there is nothing to call in chat.
Windows: works; the Desktop page toggle is separate from the plugin enable switch. A gateway restart mounts the dashboard routes.
Don't confuse it with the community hwiki plugin (a markdown wiki memory) or the LLM Wiki skill (section 9).

## 2. Inbox
When: before reporting status, or when Boss asks "what's running / what failed".
How: run hermes inbox in the terminal, or hermes inbox --json for scripts; /inbox in chat shows the same view.
Sections: Needs attention (failed or paused cron, stalled delegations, orphaned processes, blocked kanban), In progress, Finished but not delivered, Scheduled (next cron runs), Open surfaces. Pending approvals are not shown.
Read-only: never writes, repairs or prunes. Works with or without the gateway.

## 3. hermes-security
When: a security review of a local repo, e.g. SkyLanter/Sassy-closet. Review only; it never applies patches.
How: ask "scan <repo path> for security issues", or use the Desktop Security page, or the CLI:
  python -m hermes_security start --path <repo> [--mode diff|deep] [--tests] [--context "..."]
/security status | authorize-validation <scan> <origin> | revoke <grant> | help.
Modes: standard reads production code; deep makes several full passes; diff reviews only changes vs the default branch.
Caveats: the first scan downloads osv-scanner (~55 MB, hash-checked) and sends package names/versions to api.osv.dev, api.deps.dev and endoflife.date (HERMES_SECURITY_DEPENDENCY_CHECK=off disables). The model provider receives the code. "Run tests to confirm" runs repo code as the user in a temp copy: not a sandbox, so only on trusted code. Don't turn on allow_gateway_injection. Only Boss can authorize testing a running app.
Data: $HERMES_HOME\plugin-data\agent-plugin-hermes-security-974429e7. Exports: Markdown, JSON, CSV, SARIF.

## 4. mcp-serve
When: Claude Code (on the laptop) should read Hermes chats or use Hermes web/vision/skills tools.
How: add to the MCP client config:
  { "mcpServers": { "hermes": { "command": "C:\\hermes\\home\\bin\\hermes.exe", "args": ["mcp-serve"] } } }
Bridge tools: conversations_list, conversation_get, messages_read, attachments_fetch, events_poll, events_wait, messages_send, channels_list, permissions_list_open, permissions_respond.
--tools adds web_search, web_extract, vision_analyze, image_generate, skill_view, skills_list, text_to_speech (can spend provider credits). --tools-only exposes those without the bridge.
Rules: leave --tools off unless Boss asks. messages_send and permissions_respond act as Boss's accounts, so never send or approve through them without Boss. Terminal, file and kanban tools are never exposed.

## 5. agent-importers
When: bring Claude Code / Codex / Cursor / OpenClaw / Grok Bot setup (instructions, skills, MCP servers) into Hermes.
How: always preview first:
  hermes import-agent claude-code --dry-run
  hermes import-agent cursor --dry-run
  hermes import-agent --sync --dry-run     (re-check registered sources)
Applying needs a confirmation; don't pass --yes or --overwrite unless Boss asked. API keys and credentials are never imported (except OpenClaw allowlisted secrets with --migrate-secrets; don't use it).
Windows: sources are %USERPROFILE%\.claude, .codex, .cursor.

## 6. hermes-telemetry (community)
When: see token/cost/latency per session or cron job: /stats (also /stats models, /stats providers), /budget.
Caveat: it ships ENABLED in default enforce mode. C:\hermes\home\telemetry\budget.yaml sets global daily_usd 5.0 and monthly_usd 100.0; a hard breach blocks every tool call and pauses cron jobs. Subscription or flat-rate usage may be estimated from list prices.
Current state (Boss's call, Dec 8 2026): switched to observe so it records and warns without blocking.
  hermes config set plugins.entries.hermes-telemetry.settings.mode observe
  (verify with hermes config get plugins.entries.hermes-telemetry.settings.mode)
The $5/day and $100/month caps stay in budget.yaml as warnings. Raise caps with /budget set global daily <amount>. Don't change mode or caps without telling Boss; report it.
Note: the config key only exists after it is set — an unset key means the default (enforce).
CLI: `hermes telemetry stats` and `hermes telemetry budget` work without the gateway (both read-only; budget prints `MODE: observe`). Dep: `watchdog` lives in the plugin's own env (`$HERMES_HOME/installs/<hash>/environments/<id>/venv`), not in the app venv — where it belongs. The gateway log shows `hermes_plugins.hermes_telemetry.budget: Budget file watcher started`, so file-watch collection is live. Judge a plugin dep by its own env and by a real load line in `logs/gateway.log`, never by importing it with the shell python (see Pitfalls).

## 7. rehearse (community)
When: Boss practises job interviews out loud (job search), presentations or pitches.
How: in chat /rehearse job <role>, /rehearse history; answer by text or voice note. The full camera experience is the Rehearse page in Hermes Desktop (Capabilities > Plugins > Rehearse, off by default).
Settings: plugins.entries.rehearse.settings whisper_model (tiny|base|small), language, keep_recordings.
Windows x64: full analysis. Speech-to-text and eye contact run locally; only the transcript goes to the model. One-time model downloads (faster-whisper ~150 MB, YuNet 230 KB). Data in HERMES_HOME\plugin-data\rehearse.
Deps: `faster-whisper`, `av` and `opencv-python-headless` are all present in the plugin's own env (under `$HERMES_HOME/installs/<hash>/environments/<id>/venv`), so face/eye-contact scoring works. Confirm by calling `rehearse_progress` — a read-only tool that returns real state — instead of trusting the plugins table or grepping site-packages.

## 8. Claude Subscription (claude-subscription-directsdk-experimental)
When: Boss wants some turns on his Claude Pro/Max plan instead of API billing.
How: provider id claude-subscription-directsdk-experimental, shown as "Claude Code (subscription)". One-off: hermes --provider claude-subscription-directsdk-experimental -m sonnet. Claude Code CLI 2.1.339 is installed.
Rules: DeepSeek (nebius) stays the default. Option only; don't set model.provider to it. Each turn counts against Boss's Claude subscription allowance; turn off extra usage in the Claude account to avoid overage. The plugin never reads or prints Claude credential files.

## 9. LLM Wiki (official skill) inside the existing vault
Install id: official/research/llm-wiki (official, MIT, Windows supported).
Companion: "hermeswatcher-second-brain" by HermesWatcher (free, MIT), a fan channel, not Nous. Source: https://hermeswatcher.com/downloads/second-brain/hermeswatcher-second-brain-skill.zip (page https://hermeswatcher.com/youtube, video https://www.youtube.com/watch?v=wDsyATosjhk). It adds shared-vault setup, YouTube notes and the daily ingest + weekly health-check prompts.
Folder note: the starter vault and the official skill use raw/{inbox,articles,papers,transcripts,assets}, entities, concepts, comparisons, queries, summaries, my-notes, plus SCHEMA.md, index.md and log.md. Use these, not other folder names.
Setup (no gateway restart; Boss's rule):
1. hermes skills install official/research/llm-wiki
2. Put the companion SKILL.md in C:\hermes\home\skills\hermeswatcher-second-brain\SKILL.md
3. Create C:\Users\skyla\Documents\HermesVault\07-WIKI\ with the folders above and SCHEMA.md, index.md, log.md (starter vault layout).
   Don't touch 00-INBOX..06-SYSTEM or .obsidian.
4. Set WIKI_PATH=C:\Users\skyla\Documents\HermesVault\07-WIKI in C:\hermes\home\.env (name-only check). Leave OBSIDIAN_VAULT_PATH as the vault root. The companion wants both equal; don't, because that would move the whole vault.
5. Wikilinks: in Obsidian, links resolve from the vault root. Use [[07-WIKI/concepts/slug]] (path form, with or without .md). Each content page ends with a ## Sources section linking its raw files.
6. SCHEMA.md: Domain = Boss's interests (Sassy Closet shop, job search, Hermes/AI tools, health). Add the companion rules: never edit my-notes; ## Sources on every page; ask before changing 10+ existing pages (the two scheduled jobs are exempt but must list changes).
7. Existing daily notes (01-DAILY) and projects (02-PROJECTS) can be read and linked, never copied into raw or changed.
Crons (Pacific, DeepSeek pinned; don't duplicate vault-morning-brief 6 AM or vault-weekly-review Sun 6 PM):
  hermes cron create "0 2 * * *" "Use the llm-wiki skill on C:\Users\skyla\Documents\HermesVault\07-WIKI to ingest anything new in raw/inbox. Skip the takeaway discussion, go ahead even if 10 or more pages change, list every change. If raw/inbox is empty, do nothing and stay silent." --name wiki-inbox-ingest --skill llm-wiki --provider nebius --model deepseek-ai/DeepSeek-V4.1-Flash-1017 --timezone America/Los_Angeles --deliver local
  hermes cron create "0 3 * * 0" "Use the llm-wiki skill to health-check and repair C:\Users\skyla\Documents\HermesVault\07-WIKI: fix orphan pages, broken wikilinks and off-list tags, update index and log, go ahead even if 10 or more pages change, report what you fixed. Never touch my-notes or folders outside 07-WIKI." --name wiki-health-check --skill llm-wiki --provider nebius --model deepseek-ai/DeepSeek-V4.1-Flash-1017 --timezone America/Los_Angeles --deliver local
Check: hermes cron list. If a new WIKI_PATH isn't visible to cron, report "restart needed" instead of restarting.
YouTube: save with defuddle parse "<url>" --json, else yt-dlp auto-subs, else oEmbed metadata; store in 07-WIKI/raw/transcripts/. Ask before installing defuddle or yt-dlp.

## 10. Top 10 free official optional skills worth installing
1. official/research/llm-wiki: Karpathy LLM wiki in Obsidian (section 9).
2. official/creative/social-media-content-calendar: plan Facebook/Instagram campaigns for Sassy Closet.
3. official/devops/watchers: poll RSS, JSON APIs and GitHub with dedupe (shop/competitor/job watches).
4. official/research/blogwatcher: monitor blogs and RSS feeds.
5. official/software-development/subagent-driven-development: run plans through delegate_task subagents with 2-stage review.
6. official/software-development/grill-me: adversarial plan interview before coding.
7. official/software-development/code-wiki: wiki docs + Mermaid diagrams for the Sassy-closet repo.
8. official/software-development/ast-grep: structural code search and rewrite.
9. official/communication/one-three-one-rule: 1-3-1 decision briefs for Boss.
10. official/research/qmd: hybrid local search over notes and docs (needs the qmd tool).
Already installed: official/autonomous-ai-agents/antigravity-cli. Skip official/security/godmode and web-pentest.

## 11. hwiki (community, ottosulin)
What: markdown wiki used as Hermes long-term memory (Obsidian-compatible, git-versionable, local SQLite FTS5 search, optional qmd backend, no network). Tools `wiki_memory_search` / `wiki_memory_read` / `wiki_memory_write` / `wiki_memory_status` are served by the memory-provider interface, not by the plugin loader.
When: Boss wants the agent to accrue durable notes in a folder that he also edits by hand (a second brain), or wants searchable recall over a wiki instead of MEMORY.md.
How: write `$HERMES_HOME/hwiki.json` with `wiki_path` (only required key; `backend` fts5|qmd, `memory_dir` default `wiki/memory`, `untrusted_dirs` default `["raw"]`, `prefetch_limit` 4, `prefetch_max_chars` 1400, `auto_recall` true). Then `hermes memory setup` and pick hwiki, and confirm with `hermes memory status`. After that: `hermes hwiki status|search "..."|index|lint|config|migrate --dry-run`. Env overrides `HWIKI_PATH`, `HWIKI_BACKEND`, `HWIKI_MEMORY_DIR`, `HWIKI_QMD_BINARY`.
Gotcha (verified Dec 8 2026): the plugin is enabled but the provider is **not** active (`hermes memory status` → "Provider: (none — built-in only)"), and in that state `hermes hwiki ...` is not even a command ("`hwiki` is not a `hermes` command"). Enabling the plugin alone does nothing; and once activated it becomes the only external provider and starts injecting excerpts every turn.

## 12. advanced-delegation (official)
What: two extra `delegate_task` backends — model routes (`delegation.backend: model_map`, pick a named model per subagent) and profile routes (`profile_routes`, run a subagent as another Hermes profile). Bundles the `model-routing` skill (cheapest route that passes, local outcome ledger).
When: work splits into 3+ independent parts and Boss cares which model each part burns, or a subagent must run under a different profile.
How: `hermes delegation config` (interactive), `hermes delegation config --show` (read-only, used here), `hermes delegation preset`, `/delegation` in chat to switch mode.
Current setup (Dec 8 2026): Model routes, default `fast` — fast = nebius DeepSeek-V4.1-Flash-1017, deep = xai grok-4.7, gemini = gemini-flash-latest.
Gotcha: in `model_map` mode `delegation.model` / `delegation.provider` are **inactive**, so setting them does nothing; and only route names plus descriptions reach the model, so the one-line descriptions are the routing prompt — write them as criteria, not labels. Needs Hermes >= 0.22.5.

## 13. Study pass, Dec 8 2026

Full notes (what each of the 10 plugins and 26 marketplace skills does, how to call it, one gotcha, and what ran clean) live in `references/study-2026-12-08.md`. Open that file before installing anything new from the same batch.

Short version of what is broken on this laptop:
- Every `hermes` command warns `install out of sync (venv: out of sync with uv.lock)`. This is an **artifact stamp** problem, not a missing package: the payload venv is not pm-stamped, so `pm.install.drift()` reports it. Only a Microsoft Store rebuild fixes it (see `references/desktop-install-and-plugin-health.md`).
- `rehearse` and `hermes-telemetry`: both load and work. Their deps (`opencv-python-headless`, `watchdog`) live in per-plugin envs, so "missing" was a wrong-python artefact.
- `ast-grep`: `sg` binary not installed (`install.ps1` available, not run).
- `blogwatcher`: no Windows binary — use `rss-feeds` here.
- Inert on Windows (`platforms` excludes it): python-debugpy, watchers, qmd, web-pentest, memento-flashcards.
- `hwiki`: enabled but not the active memory provider, so its CLI is not registered (section 11).

## 14. hermes-monid (git, Adolanium, 0.9.4) — not enabled, and why
State: installed under `plugins/hermes-monid`, absent from `plugins.enabled` in `config.yaml`. Git/desktop-installed plugins ship **off**; nothing is broken, it was simply never switched on in Capabilities > Plugins.
Needs: a Monid account + API key from `app.monid.ai/access/api-keys`, added by Boss himself with `monid keys add` (the `@monid-ai/cli` npm package is not installed — no `monid` on PATH, no `~/.monid`), **or** MCP transport (`mcp.monid.ai/v1` + `hermes mcp login monid`, OAuth, no local key). Desktop views require the CLI path.
Cost: discovery, schema inspect and quoting/planning are free; Reddit/TikTok/YouTube/Instagram reads are $0-per-call (soft cap ~50/hour, 200/day); every other run is pay-per-call from a **prepaid** Monid balance, no subscription. Budgets and run caps at app.monid.ai.
Safe to enable? Yes, and costless by itself: with no key the paid tools just fail, and its three tools (`monid_quote`, `monid_plan`, `monid_social`) can only price things or make $0 reads. `pre_tool_call` spend guard blocks any unquoted `monid run`, and per-chat allowances cap at $5/24h. Two things to state: it is a community plugin, unaffiliated with Nous, and its guard blocks **any** terminal command whose text contains `monid run`, including unrelated ones. Real spend starts only after a key + funded balance.
How to answer "why is plugin X off / what does it need / is it safe": read `plugin.yaml` (`provides_tools`, `provides_hooks`, `requires_env`, `requires_hermes`), then the README's pricing/privacy section, then probe for the transport (binary on PATH, key dir, MCP entry in config) — a missing `plugin-data/<plugin>` dir means it has never run.

## Paid or cost-bearing
- ElevenLabs music and sound effects plugins: pay per use.
- Spotify control: needs Spotify Premium.
- Obsidian Sync (only for headless sync): paid Obsidian plan; not needed locally.
- Claude Subscription: no new bill, but uses Boss's Claude plan allowance.
- Security scans, rehearse feedback and wiki crons spend model tokens on whichever provider runs them.

## Install and verify
  export HERMES_HOME='C:\hermes\home'   (PowerShell: $env:HERMES_HOME='C:\hermes\home')
  hermes plugins list --plain --no-bundled
  hermes plugins install <catalog-name> --enable      (only if missing)
  hermes inbox
  hermes import-agent claude-code --dry-run
  hermes skills search llm-wiki
  hermes skills install official/research/llm-wiki
  hermes cron list
Report one line per item: installed and working / failed / skipped, plus paid options and "restart needed" if any.

## Install and plugin health checks
Did the Store update land, is the `uv.lock` warning real, is plugin X actually loading, why is plugin Y off — use `references/desktop-install-and-plugin-health.md` (paths, the drift mechanism, per-plugin env layout, log greps). Never "fix" the warning from bash and never force-install a dep to silence it.

## Full inventory reports ("list everything installed", "what's enabled")
Build it from files, never from recall or from the table above alone. Three sources:
1. `hermes plugins list --plain` — the only place plugin **version**, source tag (`catalog:official@<sha>`, `catalog:community@<sha>`, `git`) and live enable state appear together.
2. `$HERMES_HOME/plugins/.install-metadata.json` — source repo + pinned sha per plugin. Group the report by repo so a dozen plugins need only a handful of links; community plugins carry their own repo (nujovich/hermes-telemetry, flamiinngo/rehearse, ottosulin/hwiki, Adolanium/hermes-monid-plugin).
3. `$HERMES_HOME/skills/.hub/lock.json` — `installed_at`, `identifier`, `scan_verdict` for every hub skill; the version lives in each SKILL.md frontmatter. `scripts/inventory.py` prints the whole skill side (hub + local, with `platforms:`) in one shot.
Shape: bullets, never a table (Slack drops tables). Group plugins / marketplace skills / local skills; one line per item with version and enabled state; close with totals and the one open item that needs Boss's call.

## Pitfalls learned on the laptop (Windows, bash tool)
- Every `hermes` command prints `⚠ install out of sync (venv: out of sync with uv.lock) — this desktop-app-managed install must rebuild the artifact to fix`. Both `C:\hermes\venv\pyvenv.cfg` and the app payload's `venv\Scripts\python.exe` point at interpreters that do not exist (`...\AppData\Local\hermes\tools\...`, `C:\runner\_work\...`). Consequence: the shell's `python` is NOT the runtime python, so importing a package proves nothing about a plugin. Plugin deps install into per-plugin envs under `$HERMES_HOME\installs\<hash>\environments\<id>\venv\Scripts\python.exe` — probe there (`import cv2, watchdog`), or just call one read-only tool from the plugin. `hermes update` inside the Store install fails `[WinError 5] Access is denied` (`logs/update_receipts/latest.json` → `outcome: failed`); that is expected. Only the desktop app can rebuild the artifact — report it, don't try to fix it from bash.
- `hermes-telemetry` reads its `mode` **once**, in the plugin's `register()` at process start (`budget._enforcement_mode` is in-memory truth). Setting observe in config fixes the file and every new CLI/cron process, but a gateway already running keeps enforcing until it restarts. Check with `grep "hermes-telemetry mode=" $HERMES_HOME/telemetry/telemetry.log` and compare the timestamp to `gateway.pid`'s `start_time`; report "restart needed" rather than restarting.
- Writing a Windows path into `.env` from bash: `printf '...\\Users\\...'` mangles `\\U` into a BEL char. Use a small Python script or single quotes with no escape processing, then `sed -n '<n>p' .env | od -c` to confirm no control characters.
- The gateway's own process env is frozen at start, so a newly added `WIKI_PATH` only becomes visible to tools/cron after a restart. Cron prompts that carry the absolute wiki path still work — prefer explicit paths over the env var.
- `hermes skills install <id>` prompts; add `--yes` for scripted installs.
- Put wikilink examples in a page as ``[[` + `07-WIKI/concepts/<slug>` + `]]``; an example path inside backticks still trips orphan/broken-link checks.
- `hermes skills list` only shows skills the loader accepts for this host. A skill whose SKILL.md says `platforms: [linux, macos]` sits in `skills/` and in `.hub/lock.json` but never appears in the table, so "N hub-installed" under-counts. Check `platforms:` before calling one missing; report it as "installed, inert on this host" (python-debugpy, watchers, qmd, web-pentest, memento-flashcards are in that bucket).
- The `hermes skills list` table truncates long names with `...`; take exact names from `skills/.hub/lock.json` or the directory names.
- Bash heredoc + python: backslashes in a replacement string are eaten before python sees them (`SyntaxError: unterminated string literal`). Write the probe to `$HERMES_HOME/cache/scratch/x.py` with write_file and run `python "C:/hermes/home/cache/scratch/x.py"` — native python also rejects `/c/...` paths.
- Slack user ID changes (app reinstall): the new ID is the sender prefix on the current message — the only verified source; "my ID is @Name" is a display name, not an ID. Then grep `skills/` and `memories/` for the old ID, replace it everywhere, and keep exactly one "old ID is dead" note for context.

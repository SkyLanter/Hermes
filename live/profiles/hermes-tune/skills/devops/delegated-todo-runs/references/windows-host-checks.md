# Windows Host Checks

Read-only probes plus the few writes a maintenance todo is allowed to make.
Bash here is MSYS: POSIX syntax, but native programs (`git`, `node`, `python`)
need `C:/...`-style paths.

## Health check (read-only)

```bash
hermes --version
hermes gateway status                    # prints the live PID
cat /c/hermes/home/gateway.lock          # {"pid": N, "kind": "hermes-gateway", ...}
ls -la /c/hermes/home/*.lock
ls -la /c/hermes/home/*restart* 2>/dev/null     # leftover restart files = abandoned update
hermes doctor                            # last lines: issues to address
```

Process chain (one gateway = a parent/child chain, not one PID):

```bash
powershell.exe -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { \$_.Name -eq 'python.exe' -and \$_.CommandLine -match 'gateway' } | ForEach-Object { '{0} <- {1} :: {2}' -f \$_.ProcessId, \$_.ParentProcessId, \$_.CommandLine.Substring(0,[Math]::Min(120,\$_.CommandLine.Length)) }"
```

A launcher PID whose child re-execs the real interpreter yields 2–3 PIDs for one
gateway. Report the chain plus the lock PID; never count command lines and call it
a duplicate gateway. Runtime lock files (`gateway.lock`, `auth.lock`) are normal;
`*.db.lock` / `*.db-wal` beside `state.db` are SQLite, also normal.

## Inspecting and killing a process

`psutil` is not always importable from the interpreter a tool call lands in
(`ModuleNotFoundError: No module named 'psutil'`) — that is a missing package,
not proof the process is gone. Enumerate with WMIC/CIM, kill with taskkill.

**MSYS rewrites leading-slash arguments.** `taskkill //PID 123` and
`tasklist //FI "..."` fail with `Invalid argument/option - '//PID'` because the
`//`-escaped form is not what the tool expects. Export the opt-out and pass the
native flags:

```bash
MSYS2_ARG_CONV_EXCL='*' tasklist /FI "IMAGENAME eq python.exe"
MSYS2_ARG_CONV_EXCL='*' taskkill /F /PID 12345
MSYS2_ARG_CONV_EXCL='*' wmic process where "name='claude.exe'" get ProcessId,ParentProcessId,CommandLine /format:csv
```

`wmic ... /format:csv | cut -c1-200` is the cheapest way to attribute a worker
to its owner: the command line names the worktree or prompt file, and
`ParentProcessId` names the session that spawned it. **Killing a parent leaves
its children running** — kill the leaf (`claude.exe`) as well as the driver,
or it keeps writing to the worktree after the job looks stopped. Clear the
job's own lock file afterwards; a dead PID's lock survives it.

## Slack event check (read-only)

```bash
cd /c/hermes/home && hermes slack manifest --agent-view --write
for p in message.channels message.groups message.im message.mpim channels:history im:history; do
  printf '%s: %s\n' "$p" "$(grep -c "$p" slack-manifest.json)"
done
grep -n "allow_bots\|Socket Mode connected\|mpim" logs/gateway.log | tail -5
grep -n "inbound message" logs/gateway.log | tail -3
```

The generated manifest describes the ideal app, not the installed one — diff its
findings against the adapter warnings at startup (e.g. a missing `mpim:history`
means multi-person DMs stay dark while 1:1 DMs work). Accept receipt of a bot post
when the log shows `inbound message: ... reply_to_id=<thread ts>`.

## Env / vault setup

```bash
# append one non-secret line, safely, with backup
cd /c/hermes/home && cp .env ".env.bak-<tag>-$(date +%Y%m%d-%H%M%S)"
cat >> .env <<'EOF'
OBSIDIAN_VAULT_PATH="C:\Users\skyla\Documents\HermesVault"
EOF
grep -c '^OBSIDIAN_VAULT_PATH=' .env        # 1 = present, name-only check

export OBSIDIAN_VAULT_PATH="C:/Users/skyla/Documents/HermesVault"   # usable this session
mkdir -p "$OBSIDIAN_VAULT_PATH"/{00-INBOX,01-DAILY,02-PROJECTS,03-NOTES,04-RESOURCES,06-SYSTEM/templates}
mkdir -p "$OBSIDIAN_VAULT_PATH/05-HERMES-OUTPUTS"/{briefings,inbox,reviews,research}
find "$OBSIDIAN_VAULT_PATH" -maxdepth 1 -type d | sort
wc -l "$OBSIDIAN_VAULT_PATH/06-SYSTEM/HERMES.md"     # guard: kept short on purpose
```

Exporting the variable makes it usable for this session immediately, but the
running gateway only picks `.env` up on restart — say
`restart needed to load: OBSIDIAN_VAULT_PATH` instead of restarting.

### Post-restart: prove the gateway actually loaded it

Your own tool subprocess does NOT inherit the gateway's env (a code-exec
`os.environ.get('OBSIDIAN_VAULT_PATH')` returns `None` even when the gateway has
it), so never report "not loaded" from that. Read the live gateway's env by PID:

```python
import json, psutil
pid = json.load(open(r"C:\hermes\home\gateway.lock"))["pid"]
print(psutil.Process(pid).environ().get("OBSIDIAN_VAULT_PATH"))
```

That is the authoritative check. Then confirm the path is readable (line count of
`06-SYSTEM\HERMES.md`).

## Settings that are defaults, not config lines

Check effective values with `hermes config get <dotted.key>` (`hermes config get
prompt_caching` prints the whole block). Keys such as `prompt_caching.cache_ttl:
auto` may not exist in `config.yaml` at all — grepping the file and reporting
"absent" is wrong; the value is the built-in default.

## Plugin updates

```bash
hermes plugins update --help      # --yes works ONLY with no plugin name
hermes plugins update             # no name: lists every pending pin, needs --yes or a TTY
```

`hermes plugins update <name> --yes` errors out (`--yes only applies ... with no
name`). To update one plugin only, run `hermes plugins update <name>` as a
background PTY and `process_manage(action='submit', data='y')` at the `[y/N]:`
prompt — a bare `write` with a newline does not submit on Windows PTYs. A plugin
already current answers `already at catalog pin <sha>`, so nothing changed. After a
successful update the gateway hot-reloads hooks (`active in the running gateway
now`) and defers tools to the next session — report "no restart needed" rather
than asking Boss to restart.

## Skills / curator

```bash
hermes skills list | tail -2          # "N builtin, M local — X enabled"
hermes curator pin <skill-name>       # reports "unmanaged" for locally authored skills; that is fine
hermes curator status | grep -A1 <skill-name>
hermes plugins list | grep -i obsidian
hermes mcp list
```

Record the enabled-skill count before and after a vault/plugin task: an unchanged
count plus the one new skill is the proof that no plugin bundle of extra skills was
installed.

## Memory files

```bash
cat /c/hermes/home/memories/USER.md      # §-separated entries
cat /c/hermes/home/memories/MEMORY.md
grep -c "here on his behalf" /c/hermes/home/memories/USER.md
```

Edit through the `memory` tool (`target: user|memory`, `action: remove|patch`), with
the exact entry text as `old_text`; a hand-rewrite can desync the store and the lock
files beside them.

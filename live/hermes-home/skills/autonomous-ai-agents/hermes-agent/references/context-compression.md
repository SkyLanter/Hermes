# Context Compression, Tail Mode, and Per-Job Hook Enforcement

## Config keys (all live in `compression:` of `config.yaml`)

- `threshold_tokens`: absolute compaction threshold (e.g. 128000 or 256000), clamped to the
  model window. It is a single global scalar — there is no per-session or per-job key.
- `threshold`: fractional threshold (default 0.50) used when `threshold_tokens` is null.
- `tail_mode`: only `lean` or `legacy` exist. There is no `normal`; unknown values fall back
  to `lean`. `legacy` is the mode that keeps recent turns verbatim (~`target_ratio` 0.20 of
  the threshold) — map a request for "recent turns stay whole / normal" to `legacy`.
- `protect_last_n`: default 20 messages. Compaction cannot commit a session with fewer
  compressible messages than this allows — short test sessions silently skip even when over
  threshold (summary call may dispatch, then no committed compaction).
- Set keys only with `hermes config set compression.threshold_tokens <n>` (or
  `hermes -p <profile> config set ...`), then read back with `config get`; never hand-edit
  `config.yaml`.
- Do not change `auxiliary.compression` provider/model when changing thresholds.

## Per-job / per-session overrides: use a Hermes profile, not env

`hermes -z` one-shot runs and chat go **through the gateway**, and the gateway session
contract sanitizes client env (`HERMES_*` is stripped). A managed-scope overlay selected by
`HERMES_MANAGED_DIR` reads back correctly in `hermes config get` but the gateway session
still uses the gateway's own config. Do not rely on it for per-job behavior.

Working recipe (per profile, machine-local):

```bash
hermes profile create hard --clone --no-alias      # copies config.yaml, .env, SOUL.md, skills
hermes -p hard config set compression.threshold_tokens 256000
hermes -p hard config set compression.tail_mode legacy
hermes -p hard config get compression.threshold_tokens
hermes -p hard -z 'Reply OK' --usage-file probe.json   # verify it launches
```

- Clone leaves messaging tokens behind (won't duplicate a bot connection) but carries API
  keys and skills. Mirror any custom plugin files into `profiles/<name>/plugins/<plugin>/`
  and keep the clone's `plugins.enabled` list if jobs depend on plugins.
- Launch per-profile work as `hermes -p <profile> -z ...` (flag before `-z`; the device
  router's `worker.py` builds `hermes_cmd + ['-p', 'hard'] + ['-z', ...]`).
- Verify a run really used the profile via `<profile home>/state.db`:
  `select id, profile_name, cwd from sessions order by started_at desc` — `profile_name`
  is `hard` and `HERMES_HOME` inside the job is `C:\hermes\home\profiles\hard`.
- On this Windows host the Hermes CLI executable is under the WindowsApps payload; on the
  Acer host there is no `hermes` alias — invoke
  `C:\hermes\payload\venv\Scripts\python.exe -m hermes_cli.main` with
  `PYTHONPATH=C:\hermes\payload\hermes-agent`.

Pitfall (PowerShell): never pipe `hermes profile create ...` through
`Select-Object -First N`; PowerShell closes the pipe and aborts the native process partway,
leaving no profile but exit 0. Redirect output to a file (`*> log`) and inspect the log.

## Post-compression reread plugin (hook pattern that works)

Hermes hooks: `post_compaction` fires once per committed compaction on every path;
`pre_tool_call` can block a tool call (return the block message/decision shape the hook
expects); `pre_llm_call` can inject context on the next LLM call. A useful enforcement
plugin:

1. On `post_compaction(session_id, ...)`: arm the session (ignore old session ids), log
   `ARMED session=... old=... kind=... reason=... job=<bool>`.
2. On `pre_tool_call(tool_name, args, session_id, ...)`: if armed AND the session is a job,
   block until the args/paths show a state read (`progress.md`, or `brief.md`/`result.md`) and
   a lessons read (`*lessons*`, e.g. `GAME-QUALITY-LESSONS.md`), then log
   `READ-STATE`, `READ-LESSONS`, `REREAD-COMPLETE` and let calls through. Chat sessions are
   never blocked — `pre_llm_call` injects the reread instruction instead.
3. Classify job vs chat from session cwd read out of `state.db` rows
   (`sessions.cwd`): job workdirs are `C:\AI\jobs-local\<job-key>\work` (older runs:
   `\AI\shared\jobs\...`). Do not rely on `HERMES_DEVICE_ROUTER_JOB` in gateway hooks — the
   gateway strips `HERMES_*` client env. In a multiplexed gateway the plugin process may have
   `HERMES_HOME=C:\hermes\home` while a profile session's row lives in
   `C:\hermes\home\profiles\<name>\state.db`; search `state.db` in the current home, its
   parent, and `profiles/*/state.db` (fallback hardcoded profile path) using a read-only
   sqlite connection.
4. Log to a plain file under `logs/` in addition to the Hermes logger so proof lines are easy
   to grep.

Live reload of plugin code: `hermes plugins disable <name>` then
`hermes plugins enable <name>` on the default home reloads hooks into the running gateway
("Gateway reloaded plugins — active in the running gateway now: hooks."). A non-default
`hermes -p <profile> plugins ...` command can block waiting on that profile's runtime — wrap
profile CLI probes in `timeout 30` and do not restart the default gateway that serves the
live Slack session. Copy the edited plugin file into every profile's `plugins/` dir too (a
profile whose gateway starts lazily loads from its own home).

## Forcing a real compaction to test the hook

- A short 6-8 call job rarely commits compression: `protect_last_n: 20` leaves too few
  messages to summarize. Use >= 25-30 messages (e.g. 14-18 unique large tool outputs) so the
  protected tail leaves older content to compress; or in a scratch test profile set
  `compression.protect_last_n: 4` temporarily and restore 20 afterward.
- Make each tool result unique (different `seq` ranges). Identical commands/results get a
  short duplicate-result note, so the context never grows.
- `-z` output footer shows `Context: Nk of 1M (P%)`; the gateway log line shows the live
  threshold when compaction dispatches. Watch `<home>/logs/post-compression-reread.log` or
  the agent/gateway log tail for `ARMED`/`BLOCK`/`REREAD-COMPLETE`.
- Restore production threshold (`256000` for hard profile, `128000` default) and
  `protect_last_n: 20` immediately after the test; verify with `config get`.

## Device-router worker restart notes

- Worker launch on Windows: kill PID from `worker.pid`, relaunch detached via
  `Invoke-CimMethod -ClassName Win32_Process -MethodName Create` (`pythonw.exe
  C:\AI\device-router\worker.py`, cwd `C:\AI\device-router`) — `Start-Process` over ssh can
  fail to keep the process. The new worker logs `ADOPT <job-key> pid=<pid>` for running
  children and keeps them alive; restart only loads new worker code, it does not kill jobs.
- Worker START log line should carry the routing evidence: `difficulty=hard profile=hard
  compression_threshold_tokens=256000` vs `difficulty=easy profile=default
  compression_threshold_tokens=128000`.

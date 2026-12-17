# Platform Home Channel (`/sethome`)

The home channel is a platform's default destination for cron jobs and
notifications (`deliver: telegram`, etc., with no chat id). It is stored
canonically in `config.yaml` under `platforms.<platform>.home_channel`
(`platform`, `chat_id`, `name`, optional `thread_id`), and mirrored to the
legacy env vars `<PLATFORM>_HOME_CHANNEL` and `<PLATFORM>_HOME_CHANNEL_THREAD_ID`.

## Trigger forms

- In chat: `/sethome` sets the current chat as that platform's home. On Slack
the command routes through the parent command, so it is `/hermes sethome`.
- **`sethome` is not a `hermes` CLI subcommand.** When a user types
"Hermes sethome" as plain text and the gateway hands it to the agent instead of
the slash router, perform the handler logic yourself (below) rather than
running `hermes sethome`.

## Procedure

1. **Resolve the target from the session.** The session key
`agent:main:<platform>:<chat_type>:<team>:<channel_id>:<thread_ts>` gives
`chat_id` = the channel id; the trailing ts is the thread id. For a DM use the
DM channel id and the user's display name as `name`.
2. **Drop a synthetic thread id.** On Slack, a top-level message's own ts is
stamped as `thread_id` (a session key, not a location); persisting it pins
home to an ephemeral thread. Keep a thread id only when it differs from the
message's own id — i.e. the message is a reply inside a real thread. Same
rule as `_home_thread_from_source` in `gateway/slash_commands.py`.
3. **Back up** `config.yaml` to `config.yaml.bak-sethome-<timestamp>`.
4. **Persist via the gateway's own function** (keeps the authenticated-target
provenance the CLI setter would lose):

```python
from gateway.config import HomeChannel, persist_home_channel
from gateway.platforms.base import Platform
from hermes_cli.config import save_env_value
h = HomeChannel(platform=Platform.SLACK, chat_id='<channel_id>', name='<name>')
persist_home_channel(h, enabled_if_new=False)   # False: do not flip enabled on
save_env_value('SLACK_HOME_CHANNEL', '<channel_id>')
save_env_value('SLACK_HOME_CHANNEL_THREAD_ID', '')   # only when thread_id is None
```

5. **Verify** with `hermes config get platforms.slack.home_channel` (run with
`HERMES_HOME` in forward-slash form, e.g. `HERMES_HOME="C:/hermes/home"`).
6. **Say what is live.** The running gateway keeps its in-memory config until
restart/reload; the persisted file is read on next start. If the env var
already pointed at the chat, delivery works immediately; otherwise it takes
effect after restart.

## Running the gateway source from the packaged Windows desktop app

The desktop-app install ships the source under
`<WindowsApps>/…/app/resources/agent-payload/hermes-agent/` and a venv whose
`pyvenv.cfg` still points at the CI build path, so `venv/Scripts/python.exe`
fails with "did not find executable". Run the packaged interpreter instead and
point it at the venv's site-packages:

```bash
P="<…>/app/resources/agent-payload"
cd "$P/hermes-agent"
HERMES_HOME="C:/hermes/home" \
PYTHONPATH="$P/venv/Lib/site-packages" \
  "$P/tools/python-3.14.9+20261021-win32-x64/python.exe" -c '...'
```

Use this for any one-off import of `gateway.*` / `hermes_cli.*` when the CLI
has no subcommand for the change.

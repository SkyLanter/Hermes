# Desktop-install and plugin health diagnosis (Windows, Microsoft Store Hermes)

Use for: "did the update land?", "is the uv.lock warning real?", "is plugin X actually
loading?", "why is plugin Y not enabled?". Read-only — never force-install a dependency
to quiet a warning.

## Where the install actually lives

A Store-installed Hermes runs from the package, not from `$HERMES_HOME`:

```
C:\Program Files\WindowsApps\NousResearchInc.HermesAgent_<build>_x64__<id>\app\resources\agent-payload\
  hermes-agent\    source tree (read-only; uv.lock here)
  venv\            shared runtime venv (site-packages only; its python.exe is broken)
  tools\python-*\  the python that actually runs Hermes
  bin\hermes.exe   launcher
```

`hermes --version` prints the banner, install directory, install method and Python
version — that plus the package directory's mtime is how you confirm which build is
live. `logs/update_receipts/latest.json` records `pre_update` / `post_update`
(`sha`, `version`, `source`) and `outcome`; `logs/update.log` has the human trace.

## The `install out of sync (venv: out of sync with uv.lock)` warning

It is an **artifact stamp** complaint, not a missing package. `pm/install.py:drift()`
reports `venv` when `venv_is_current()` is false, which happens when the payload has no
recorded venv fact (`agent-payload/tools/facts.json` has no `venv` key) or the venv
cannot be validated. The shipped `venv/pyvenv.cfg` carries
`home = C:\runner\_work\...` — the build machine — so the venv's `python.exe` will not
even start here. Hermes still runs because the launcher uses `tools/python-*`.

Consequences to state plainly:

- Only a rebuild of the Store artifact clears the warning; `hermes update` from inside
the install fails `[WinError 5] Access is denied` because `C:\Program Files\WindowsApps`
is read-only. That failure is expected, not a bug and not something to retry.
- It is cosmetic for normal use. Do not `pip install` anything to silence it.
- The shell `python` is NOT the runtime python, so importing a package proves nothing.

## Where plugin dependencies live

Per-plugin environments, not the app venv:

```
$HERMES_HOME\installs\<install-hash>\environments\<env-id>\venv\Scripts\python.exe
```

Several env-ids exist (one per plugin member set). Probe with `find` then import with
the matching env python:

```bash
find /c/hermes/home/installs -maxdepth 8 -name cv2 -type d
./<env-id>/venv/Scripts/python.exe -c "import cv2; print(cv2.__version__)"
```

`plugin-data/<plugin>` absent means the plugin has never executed anything.

## Is a plugin loading?

Four independent checks, cheapest first:

1. `hermes doctor` → **Tool Availability** lists every registered tool; a plugin's tool
   appearing there means it registered.
2. Call one **read-only** tool from the plugin (e.g. `rehearse_progress`) — real output
   proves the plugin env resolves, not just that the table says "enabled".
3. `grep -i "<plugin>" $HERMES_HOME/logs/gateway.log` — plugins log under
   `hermes_plugins.<name>.*` (telemetry: `Budget file watcher started`,
   `pricing_refresh`). A plugin with no log line is silent, not necessarily broken.
4. `hermes plugins list --json` for status/version/source. Write it to a file and parse
   in Python; piping through `head` truncates the JSON and the parse fails.

## Why a plugin shows "not enabled"

Enable state is the `plugins.enabled` list in `$HERMES_HOME/config.yaml`. A plugin
installed from git or from Desktop defaults to **off** and stays off until it is in that
list — that is the whole reason for a `git`-sourced "not enabled" row. Check that list
before hunting for a fault, then check the transport the plugin needs (binary on PATH,
key dir, MCP entry in config.yaml).

# Editing Hermes plugins across synced machines

Use when a job changes a Hermes plugin/config under `C:/hermes/home` that is shared by several machines (NUC, Acer, Scar) through Syncthing.

## Procedure

1. **Back up first on every machine** with one timestamped suffix (for example `*.bak-<YYYYMMDD-HHMMSS>-<label>`), then edit. If the user says "don't restart mid-job", do not restart the gateway; plugin changes load on the next natural reload/restart.
2. **Verify the change reached every machine by hash**, not by assuming sync. `sha256sum` locally and `(Get-FileHash -Algorithm SHA256 <file>).Hash` over SSH. Syncthing here has a known topology gap: NUC and Scar reach each other only through Acer, and Scar's Syncthing can be stopped while NUC/Acer sync normally. When Scar is stale, push the changed files directly with `scp -o BatchMode=yes <file> scar:C:/hermes/home/plugins/<plugin>/<file>` and re-check the hash.
3. **Check for concurrent sessions working the same shared file.** Each inbound Slack message can spawn its own Hermes session, so follow-up updates from Boss/Retard may be handled by a different session than yours and never appear in your context. Shared files can change under you mid-patch (mixed regex/format, alternating mtimes). Before editing and before replying, query recent user messages in the canonical store:

```bash
python - <<'PY'
import sqlite3
c = sqlite3.connect('file:C:/hermes/home/state.db?mode=ro', uri=True)
rows = c.execute("select session_id, substr(content,1,1500), timestamp from messages "
                 "where role='user' and timestamp > ? order by timestamp", (SINCE_EPOCH,)).fetchall()
for sid, txt, ts in rows:
    if not txt.startswith('[CONTEXT COMPACTION'):
        print('---', sid, ts); print(txt)
PY
```

Ignore `local-*` headless job briefs and compaction markers. Take the **latest** owner/relay message about the job as the authoritative spec (later updates supersede the original, e.g. plain text replacing emoji icons or adding per-window caps). If another session is also editing, do not loop overwriting it: inspect the current file state, align it to the newest spec, wait until its mtime/hash is stable, then validate and push to any lagging machine.
4. **Run the plugin's tests** (`python test_footer_*.py`) and render a real sample by calling the plugin code with live cached data, not by hand-typing the layout. Run the same tests on every synced machine via SSH, not only locally.
5. **When reporting a synced change**, give the live test output plus the `sha256sum` of the changed plugin file for every machine (NUC/Scar/Acer), showing they match; back up each machine with the same suffix before copying over SSH.
6. **SSH into the Windows boxes from git-bash**: send PowerShell through `powershell -NoProfile -Command "..."` without bash `||`/`&&` (the remote parser rejects them), and run Hermes via its full executable path through `cmd /c "C:\Users\skyla\AppData\Local\Microsoft\WindowsApps\hermes.exe" gateway status` when the interactive shell alias is not on the SSH PATH.

## Testing a plugin without corrupting live usage

Point the module at a temp copy of `usage.json` and a temp `HERMES_HOME` so counters aren't mutated:

```python
import importlib.util, sys, tempfile, pathlib, shutil
spec = importlib.util.spec_from_file_location('cf', '__init__.py')
cf = importlib.util.module_from_spec(spec); sys.modules['cf'] = cf; spec.loader.exec_module(cf)
tmp = pathlib.Path(tempfile.mkdtemp()) / 'usage.json'
shutil.copy(cf.USAGE_FILE, tmp); cf.USAGE_FILE = tmp
cf.post_api_request(session_id='sample', turn_id='t',
    usage={'input_tokens': 7397, 'output_tokens': 2678, 'cache_read_tokens': 87185},
    context_length=1_000_000, model='...', provider='custom', base_url='https://api.openkodo.ai/v1')
out = cf.transform_llm_output(response_text='Sample reply', session_id='sample', turn_id='t')
print(out.split('\n\nSample reply')[0])
```

Pitfall: the plugin's usage parser reads `input_tokens` (uncached prompt tokens), `cache_read_tokens`, and `output_tokens`. Passing OpenAI-style `prompt_tokens`/`completion_tokens` leaves output at 0 (and `input_tokens` including cached tokens double-counts); use the three field names above.

## Footer-stripping compatibility

When changing an output format used in stored history (like cost footers), add a regex for the new multi-line shape and keep the old patterns in the alternation so older stored replies are still stripped before being sent back to a model. Test: new footer renders, `strip_footer`, bottom-of-message strip, middleware strip, old two-line and old one-line footers still strip, ordinary emoji/dollar text untouched.

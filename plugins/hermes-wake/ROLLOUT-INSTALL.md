# hermes-wake rollout (STAGED ONLY, NOT APPLIED)

NOT APPLIED. This document is a plan. Nothing live was changed: no plugin installed, no core file
patched, no vault note created, no config key set, no cron changed. Staged on NUC3.

## Package inventory

See `rollout-manifest.json` (applied false) and `rollout-files.sha256`.
Verify from the staging root:
    cd staged && sha256sum -c hermes-wake/rollout-files.sha256

`staged-diff.patch` is the complete unified diff of what gets installed: 11 core seam files
(hidden flag end to end) plus every new `plugins/hermes-wake/` file (plugin code, collector,
tests, docs). Apply it with `patch -p1` from the hermes-agent folder.

## Install steps (all NOT done, require Boss OK)

1. Verify hashes (command above).
2. Apply the staged patch from the hermes-agent folder:
   patch --binary -p1 --dry-run < staged-diff.patch   (must pass)
   patch --binary -p1 < staged-diff.patch             (11 core files updated, plugins/hermes-wake/ created)
3. Copy the runtime files from hermes-agent/plugins/hermes-wake/ into the target profile
   plugins/hermes-wake/: plugin.yaml, __init__.py, wake_engine.py, wake_note.py, settings.yaml,
   collector/. (The patch copy also carries tests and docs for audit.)
4. Build the collector: cd plugins/hermes-wake/collector && cargo build --release --offline.
   Set collector_bin in settings to the built wake-collector.exe.
5. Set plugins.entries.hermes-wake.settings values (paths, session_key, quiet hours 22-7).
   Confirm ONE wake note path is used everywhere (see open note below).
6. Restart of Hermes is a Boss decision; never done by a worker.

## Verify after install

- python -m unittest discover -s tests -p "test_wake_*.py" -v      (70 tests)
- python -m unittest discover -s tests -p "test_wake_core_seam.py" -v  (core seam tests; needs
  the hermes-agent tree and its venv site-packages on PYTHONPATH)
- cd collector && cargo test --offline                              (8 Rust tests + checklist)
- grep -c "hidden plugin wake" gateway/response_filters.py          (0 before, >0 after apply)
- one real timer tick produces a hidden turn and no visible user/system line
- wake note exists at the configured path with the four sections

## Rollback

- git checkout -- the 11 core files in hermes-agent (or reverse-apply staged-diff.patch)
- remove plugins/hermes-wake/ from the hermes-agent tree and the profile
- nothing else to undo (no cron, no note, no vault file was written by staging)

## Guardrails

- Never touch SOUL.md or C:/AI/orchestrator/orchestrator_brain.py.
- Never install or apply from a worker job: needs Boss OK.
- Open decision for the lead: the plugin default wake note is
  C:/Users/skyla/Documents/HermesVault/03-NOTES/HERMES-WAKE-NOTE.md while another contract doc
  named 06-SYSTEM/HERMES-WAKE.md. Settle ONE path before rollout.

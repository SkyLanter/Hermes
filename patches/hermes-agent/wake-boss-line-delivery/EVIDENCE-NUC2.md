# EVIDENCE (NUC2), 2026-12-28 PT

Worker host: NUC2. Branch: fix/wake-boss-line-delivery (off main 518fd62).

## Core patch check against a copy of the installed module (read-only on the live install)

    cd work/tmp/dryrun   # gateway/run_turn_persistence.py copied from C:/hermes/payload/hermes-agent
    patch -p1 --dry-run < .../gateway_turn_persistence.patch
    checking file gateway/run_turn_persistence.py
    PATCH_DRY_EXIT=0

    python -m py_compile patchbuild/b/gateway/run_turn_persistence.py
    COMPILE_OK

## Guard tests

    python -m unittest discover -s patches/hermes-agent/wake-boss-line-delivery -p "test_*.py"
    Ran 12 tests in 0.001s
    OK

## Wake plugin suite on the branch

    python -m unittest discover -s plugins/hermes-wake/tests -p "test_wake*.py"
    Ran 208 tests in 29.471s
    OK (skipped=31)

    python -m unittest plugins.hermes-wake.tests.test_wake_event_report -v
    Ran 14 tests in 2.200s
    OK   (test_1 to test_9 event phrases/markers; test_10 silent [SILENT] reply still sends the
          line once; test_11 unchanged state sends nothing; test_12 non-timer path does not
          repeat the line; test_13 real SmartFilter snapshot producer + second PR 110 merge;
          test_14 silence on a no-line wake is silent)

## Full repo test suite

Current main, before these changes (commit 518fd62):
    python -m unittest discover -s tests
    Ran 341 tests in 171.150s
    OK
    EXIT=0

Branch (after these changes, commit cf7e430):
    python -m unittest discover -s tests
    Ran 341 tests in 180.812s
    OK
    EXIT=0

## Repo lint and secret scan on the branch (after the LF fix)

    python .github/scripts/ci_lint.py .
    lint ok: 107 python files compiled, 10 yaml files parsed, 217 tracked files checked
    python .github/scripts/secret_scan.py
    secret scan ok: 217 tracked files, 217 text files scanned, 0 hits

## Installed plugin state (read-only check on this worker host, 2026-12-28 PT)

C:/hermes/home/plugins is a Syncthing shared folder on this host (path in syncthing config.xml).
    C:/hermes/home/plugins/hermes-wake/plugin.yaml -> version: "0.2.1"
    sha256 wake_engine.py -> 38365d00ae6b49c0...
    sha256 __init__.py    -> 3e8de60bcd14bc09...
    grep -c "boss_event_line|WAKE_BOSS_LINE" wake_engine.py -> 0
Repo main (PR #110) for comparison:
    version: "0.3.0"
    sha256 wake_engine.py -> e3cca97067e3ba45...
    sha256 __init__.py    -> 46c4d53df80b85ef...
So the PR #110 event code is NOT installed in the shared plugin folder; deployment is pending.
Live host NUC1 gateway could not be read from this worker; no reload was performed or observed.
Installed core C:/hermes/payload/hermes-agent has no hidden keyword on inject_message
(hermes_cli/plugins_context.py:694-697), which is why the plugin-side fallback is part of this
branch.

# Evidence on NUC2 (2026-12-28, PT)

Host: NUC2 (hostname NUC2, Windows 11). Worker job
20261228-014509-o-bee023dba43c-p1s1r1, kind coding.

## Host facts (read this turn)

- `hostname` -> NUC2
- Live gateway on NUC2: PID 13916 `python -m hermes_cli.main gateway run`, SessionId 1
  (same session as this worker). A boot/SSH session-0 gateway was not present during this
  run; the refusal path was exercised through the real attach code with the refusal receipt
  and the real mirror gateway was started end to end (below).

## Red then green (new tests on old code, then with the fix)

Command A (old attach file, pointed at by ATTEST_TARGET):
`python test_gateway_session_isolate.py` with
`ATTEST_TARGET=.../baseline/gateway_runtime_attach.py`
Result: exit 1, `Ran 11 tests`, `FAILED (failures=1)` - assertion
`patched.receipt.state` was `inaccessible` instead of `ready` and no ticket was minted
(the old attach_gateway returns the gateway_other_session refusal to the job).

Command B (default, patched attach file):
`python test_gateway_session_isolate.py`
Result: exit 0, `Ran 11 tests`, `OK`.

## Real worker-shape job with the patched tree

Command: `python -m hermes_cli.main -p hermes-slave -z "Reply with exactly: E2E_OK"
--reasoning low`, HERMES_HOME=C:\hermes\home, PYTHONPATH=patched shadow tree
(job `work/patched-tree`, live tree not modified; the shadow's hermes_cli has the three
patched files and gateway_session_isolate.py).
Result: exit 0, elapsed 188.5 s, stdout `E2E_OK`, stderr empty,
`gateway_other_session` in output: false. Full log: `e2e-real-job.txt`.

## Real session-local gateway on the mirror

The fallback target was exercised for real: `prepare_mirror(C:\hermes\home, 1)` built
`C:\hermes\home.session-homes\session-1\home` (profiles/hermes-slave with fresh gateway
control files, config.yaml and state.db hardlinked/shared). A one-shot job then ran with
HERMES_HOME at that mirror and the patched tree (that earlier round used the env flag
`HERMES_SESSION_GATEWAY_MIRROR=1`, since replaced by the per-call `unmanaged_spawn` option).
Result: exit 0, elapsed 72.5 s, stdout `MIRROR_OK`, stderr empty. A session-1 gateway
PID 944 (`gateway run --quiet --idle-exit --sessions-only`) was started on the mirror and
served the job; it was stopped after the test (not a fleet service; the live gateway PID
13916 stayed up). Full log: `e2e-mirror-job.txt`.

## Patch check

`git apply --check -p1` on the three baseline files in a scratch dir: all three `patch-ok`.

## Round 1 fix evidence (2026-12-28, PT, NUC2)

Host: NUC2. Job 20261228-152236-o-dae2bb45c3da-p1s1, PR 121 fix round 1.

- `python payload/hermes-agent/session-local-gateway/test_gateway_session_isolate.py`
  -> exit 0, `Ran 19 tests`, `OK` (new: SQLite sidecar sharing with concurrent writes,
  replaced/deleted entry reconciliation, consistent named-profile root, named-profile
  `connect_gateway` refusal path, per-call unmanaged spawn option, overlapping ensures).
- Red run with `ATTEST_TARGET=.../baseline/gateway_runtime_attach.py` -> exit 1,
  `FAILED (failures=1)` (old attach_gateway still refuses).
- CI python-tests steps: `ci_lint.py` exit 0, `.github/tests` exit 0, `secret_scan.py`
  self-test and scan exit 0, `plugins/hermes-wake/tests` exit 0, `orchestrator/tests`
  `test_pr_review_loop.py` exit 0.
- Other CI jobs: `tests/test_dispatcher_never_idle.py` exit 0, device-router tests exit 0,
  `tests.test_orch_loop` exit 0, `tests/test_review_signature_workflow.py` exit 0,
  `review_signature_gate.js` self-test 18 cases passed.
- `git apply --check` on the three baseline files: all three apply cleanly.

## Limit

A real process in another Windows logon session (session 0) could not be created from this
non-elevated job (starting a task in session 0 needs administrator rights). The refusal
branch is proven by the red/green test over the real `attach_gateway` code; the mirror
gateway start and job completion are proven live above.

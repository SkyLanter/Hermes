# worker-patch-from-R1-C (R1-C C2 decision record)

Status: **no `worker.py` change is required from REWORK1 C.** `worker.py` and `resolve_job_profile` were NOT edited
by job REWORK1 C (owned by REWORK1 B / C5).

- C1 (size-aware, verified result transfers) and C4 (hard jobs never on the Acer) are dispatcher + tools + docs only.
- C2 is delivered as a merge-time script on the laptops (`laptop-profile/setup-laptop-slave-profile.ps1`): it clones
  the existing `HARD` profile to `profiles\hermes-slave`, writes `"job_profile": "hermes-slave"` into the laptop
  `worker.json` (all other keys kept), and can roll back byte-for-byte from a backup.
- Evidence (2026-12-17, read-only): both laptops run `worker.py` sha256 `021c3a474675` (27,870 B, identical to the
  NUC live `C:\AI\device-router\worker.py`); that file has 0 hits for `job_profile`, launches hard jobs with
  `-p hard` and easy jobs with no `-p`, and only the `HARD` profile exists on either laptop.
- Therefore `job_profile: hermes-slave` on the laptops takes effect only once the REWORK1 B reconciled `worker.py`
  (the same change as `proposed-live/slave-jobs/worker.py.patch`) is deployed to the laptops. Merge order: deploy
  that worker, run `setup-laptop-slave-profile.ps1 -Apply` on Scar and Acer, smoke-test `hermes profile list` /
  `worker.py --print-cmd`, then unpause. No separate R1-C worker patch is needed or provided.

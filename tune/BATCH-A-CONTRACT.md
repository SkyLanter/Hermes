# Batch A contract (written by Retard; all Batch A jobs follow it)

Test copy only. Source of truth = repo C:\AI\shared\hermes-tuning\repo, branch tune, folder tune\.
Deploy to the TEST locations only with: powershell -NoProfile -ExecutionPolicy Bypass -File C:\AI\shared\hermes-tuning\repo\tools\deploy-test.ps1 -Part <dispatcher|skills|templates|tools|all>

| repo folder | deployed to (test only) |
|---|---|
| tune\test-dispatcher\ | C:\AI\shared\hermes-tuning\test-dispatcher\ |
| tune\skills\<name>\ | C:\hermes\home\profiles\hermes-tune\skills\tuning\<name>\ |
| tune\templates\ | C:\AI\shared\hermes-tuning\templates\ |
| tune\tools\ | C:\AI\shared\hermes-tuning\tools\ |
| tune\reviews\, tune\proposed-live\ | not deployed (applied only at merge, after approvals) |

## done.json (every job writes it in its job root, next to result.md)
Paths are relative to the job root. After delivery the same relative paths exist in the shared job folder.

    {
      "schema": "hermes-done/1",
      "job_id": "<shared job id>",
      "kind": "game-design|game-build|game-polish|game-packaging|writing|research|coding|review",
      "status": "complete|incomplete|blocked",
      "result_md": "result.md",
      "self_score": 9.5,
      "loops": 5,
      "loop_scores": [6, 7, 8, 9, 9.5],
      "ledger_ok": true,
      "processes_stopped": true,
      "build_dir": "build/<slug>",
      "upload_zip": "upload/game.zip",
      "qa": {
        "selfreview_json": "qa/selfreview.json",
        "viewports_passed": 5,
        "console_errors": 0,
        "ad_break_ok": true,
        "ad_fail_ok": true,
        "vision_checked": 5,
        "vision_fail": 0
      },
      "commits": ["<hash> <message>"],
      "open_items": []
    }

- ledger_ok: numbers ledger + one fresh full re-read of result.md for contradictions and math, done after the last change.
- processes_stopped: no servers, browsers or node processes started by the job are left running.
- build_dir, upload_zip, qa: required for game kinds (see gate); null otherwise.

## Gate (dispatcher, at review)
Pass (-> ready-for-qa) only when ALL hold:
1. done.json exists and is valid JSON with schema hermes-done/1 and status complete.
2. self_score >= review.pass_score (9) and loops >= review.min_loops (5).
3. ledger_ok and processes_stopped are true.
4. result.md exists and its self-score line equals done.json self_score (result.md and status.json must agree).
5. Game kinds (game-build, game-polish, game-packaging): build_dir exists with index.html; qa.selfreview_json exists; viewports_passed >= 5; console_errors == 0; ad_break_ok and ad_fail_ok true; vision_checked >= 5 and vision_fail == 0. game-build and game-packaging also need upload_zip to exist.
6. game-design: a design doc file listed in done.json "files" exists.
Fail -> job goes back to Hermes with the exact missing list appended to brief.md (fix loop, up to review.max_loops), then parked.
The dispatcher writes gate.json in the shared job folder and copies self_score, self_loops, gate_pass, gate_missing into status.json.

## Delivery
On collect, copy from the jobs-local attempt folder to the shared job folder: build\, upload\, qa\, progress.md, done.json, result.md, output.txt, usage.json, err.log. Skip node_modules and .git. Cap 400 MB per job (log when skipped).

## result.md ending (every job)
A loop table (Loop | what was tested | score | fixed), then exactly these two lines:
Self-score: X/10
Completed N loops

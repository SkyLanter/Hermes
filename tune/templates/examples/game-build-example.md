## 1. Header
title: test-dummy - tiny Phaser arcade tap game (example brief)
difficulty: hard
review: yes
notify: no
kind: game-build
game: test-dummy

## 2. Goal
Build test-dummy: tap the drifting block 10 times in 20 s, 3 lives (lost only from level 2), daily seed challenge, one-more-try card; 13+ tone, original art and names.

## 3. Inputs
- Brief: brief.md (this filled example of tune/templates/game-build.md)
- Design doc: design.md in the job root
- Rules: C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md (read first, obey R1-R9); starter kit: none

## 4. Required skills
- `job-runbook` - start and end every dispatched job
- `phaser-arcade-build` - Phaser 3 arcade build conventions
- `game-self-review` - headless harness and vision QA
- `portal-ads-and-upload-kit` - portal ads adapter and upload kit
- `self-check-before-submit` - prove it before submitting

## 5. Acceptance tests
- Loop plays start -> run -> game over -> one more try; rules R1-R9 pass: text >= 13 px wide screens, no overlap, ?debug=1, first action < 5 s, original art, 13+ tone, daily challenge, one-more-try card, level 1 cannot be lost.
- Run the harness from the job root:
  NODE=/c/hermes/home/tools/node-26.12.1-win32-x64/node.exe
  "$NODE" C:/AI/shared/hermes-tuning/tools/game-selfreview/selfreview.js --build build/test-dummy --out qa --config selfreview.config.json --seconds 20
  Must print SELFREVIEW PASS: 5 viewports passed, 0 console errors, ad break ok, failed ad ok.
- Vision: judge 5+ screenshots (one per viewport) with vision_analyze (DeepSeek V4.1 Flash 1214 only); record each with `node vision-merge.js --qa qa --add <png> --verdict pass|fail --issues "..."`; then `node done-qa.js --qa qa` exits 0.

### Portal ads (Boss's rule)
- One ads.js adapter owns every CrazyGames SDK v3 and Poki SDK call.
- Ad breaks only at natural pauses (run end, level end), never mid-action.
- Rewarded ads optional; the normal continue button always works without them.
- Audio muted when the ad starts and during the ad; game pauses and resumes after.
- If ads fail or the SDK is missing, the game keeps running with no stuck flag and no error.

### Upload kit
- upload/game.zip: build/test-dummy/ contents zipped with index.html at zip root
- upload/covers/: icon 512x512, cover 1280x720, 1:1 and 16:9 sizes
- upload/gameplay.mp4: short gameplay video (or its link in upload/descriptions.md)
- upload/descriptions.md: short and long descriptions, 13+ tone, no banned claims
- upload/checklist.md: submission checklist, one line per portal requirement

## 6. Self-check
- Numbers ledger in progress.md: every count, size, score and time in result.md comes from a command or file; re-add all totals.
- One fresh full re-read of result.md and done.json after the last change: no contradictions, math checks out.
- Real playtest: run the harness and open the screenshots; play the loop yourself.
- At least 5 loops: test, honest score /10, fix the weakest point, commit; self-score >= 9 only when proven.

## 7. done.json (job root)
{
  "schema": "hermes-done/1", "job_id": "example-test-dummy-a1", "kind": "game-build", "status": "complete", "result_md": "result.md",
  "self_score": 9.0, "loops": 5, "loop_scores": [6, 7, 8, 9, 9.0], "ledger_ok": true, "processes_stopped": true,
  "build_dir": "build/test-dummy", "upload_zip": "upload/game.zip",
  "qa": {"selfreview_json": "qa/selfreview.json", "viewports_passed": 5, "console_errors": 0,
         "ad_break_ok": true, "ad_fail_ok": true, "vision_checked": 5, "vision_fail": 0},
  "files": ["build/test-dummy/index.html", "upload/game.zip", "qa/selfreview.json"], "commits": ["abc1234 test-dummy a1 build"], "open_items": []
}

## 8. Output locations
- Job root: result.md, done.json, progress.md, build/test-dummy/, upload/, qa/ (deliver in the job root, not only work/).
- result.md ends with the loop table, then exactly:
  Self-score: X/10
  Completed N loops

## 9. Stop conditions
- Stop and report status "blocked" instead of guessing: missing input, Boss login/payment/upload needed, provider limits or tool outage.
- Never Nebius or uncensored models; no portal uploads, no Slack unless the brief says so, no secrets in files; stop your own servers/browsers/node (processes_stopped: true).

## Swarm by default
If this job has 2+ independent parts, write swarm.json per the swarm-planner skill before working; otherwise work as one job.
- Planner handoff: write swarm.json in the job root, then done.json with "status" and "outcome" set to "swarm-planned" (no self-check) and stop; the router validates the plan and fans out, and the reassemble job writes the parent's result.md + done.json. Child outputs are collected across devices into <SHARED>/<parent_id>/children/<child job id>/out/ and dependents and reassemble read the absolute input paths in their briefs.
- One sub-job per file, area or defect: no two sub-jobs own the same output path, depends_on only for a real handoff, and a reassemble step with the self-check closes the parent job. Label each sub-job easy or hard; Unreal work gets "unreal": true (NUC first, Scar next, Acer only when both are unavailable or over RAM). Providers: OpenKodo first, then OpenCode Go / GOAT; never Nebius; DeepSeek V4.1 Flash 1214 only.
- Lint swarm.json (job root, schema hermes-swarm/1) with swarm-plan-lint.py (see the swarm-planner skill) before working; small jobs that cannot be split safely run as one job.

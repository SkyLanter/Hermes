## 1. Header
title: <game name - design doc>
difficulty: easy
review: no
notify: no
kind: game-design
game: <game-slug>

## 2. Goal
Write the design doc for <game-name> in build/<slug>/design.md: core loop, numbers, screens, R1-R9 answers.
<1-2 lines: genre, hook, 13+ audience, scope>.

## 3. Inputs
- Brief: <job-root>/brief.md
- Reference or research: <path or none>
- Rules: C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md (read first, obey R1-R9)

## 4. Required skills
- `job-runbook` - start and end every dispatched job
- `game-design-doc` - design doc template and checks
- `game-self-review` - harness and vision QA when a prototype is built
- `self-check-before-submit` - prove it before submitting

## 5. Acceptance tests
- Design doc exists at build/<slug>/design.md and is listed in done.json "files".
- Every mechanic number has a formula or table; pacing, currency and star gates add up (checker output saved in work/).
- Rules answered in the doc: R1 text sizes, R2 overlap, R3 ?debug=1, R4 first action < 5 s, R5 original, R6 13+, R7 daily challenge + one-more-try card, R8 level 1 cannot be lost, R9 QA gate.
- If a playable prototype is in scope, run the harness from the job root:
  NODE=/c/hermes/home/tools/node-26.12.1-win32-x64/node.exe
  "$NODE" C:/AI/shared/hermes-tuning/tools/game-selfreview/selfreview.js --build <build-dir> --out qa --config selfreview.config.json --seconds 20
  Needs 5 viewports passed, 0 console errors, ad break ok, failed ad ok, and 5+ screenshots vision-checked with vision_analyze (DeepSeek V4.1 Flash 1214 only).

### Portal ads (Boss's rule)
- One ads.js adapter owns every CrazyGames SDK v3 and Poki SDK call.
- Ad breaks only at natural pauses, never mid-action; rewarded ads optional.
- Audio muted during ads; safe if ads fail (game keeps running, no stuck flag).

## 6. Self-check
- Numbers ledger in progress.md: every count, size, score and time in result.md comes from a command or file; re-add all totals.
- One fresh full re-read of result.md, design.md and done.json after the last change: no contradictions, math checks out.
- Real playtest when a prototype is in scope: run the harness and play the loop start -> run -> game over -> one more try.
- At least 5 loops: test, honest score /10, fix the weakest point, commit; self-score >= 9 only when proven.

## 7. done.json (job root)
{
  "schema": "hermes-done/1", "job_id": "<job-id>", "kind": "game-design",
  "status": "complete", "result_md": "result.md",
  "self_score": 9.0, "loops": 5, "loop_scores": [6, 7, 8, 9, 9.0],
  "ledger_ok": true, "processes_stopped": true,
  "build_dir": null, "upload_zip": null, "qa": null,
  "files": ["build/<slug>/design.md"],
  "commits": ["<hash> <message>"], "open_items": []
}

## 8. Output locations
- Job root: result.md, done.json, progress.md, build/<slug>/design.md (deliver in the job root, not only work/).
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

## 1. Header
title: <artifact - review>
difficulty: easy
review: no
notify: no
kind: review

## 2. Goal
Review <artifact path or build> against <brief criteria> and write the verdict in <report>.
<1-2 lines: pass/fail bar, what evidence counts, read-only unless the brief says fix>.

## 3. Inputs
- Brief: <job-root>/brief.md
- Artifact or diff: <path>
- Rules: <rules file path>

## 4. Required skills
- `job-runbook` - start and end every dispatched job
- `requesting-code-review` - review checklist and severity scale
- `code-review-loop` - write/review loop when fixes are in scope
- `self-check-before-submit` - prove it before submitting

## 5. Acceptance tests
- Report exists at <output path> and is listed in done.json "files".
- Every finding has file:line (or screenshot name), severity, and evidence copied from the real file or command.
- Each finding re-checked against the current version before writing (no stale findings).
- Verdict is PASS/FAIL per brief criterion with a score /10 and the reason.
- If fixes are in scope: tests or harness re-run after the last edit and output pasted.

## 6. Self-check
- Numbers ledger in progress.md: every count, size, score and time in result.md comes from a command or file; re-add all totals.
- One fresh full re-read of result.md and done.json after the last change: no contradictions, math checks out.
- At least 5 loops: test, honest score /10, fix the weakest point, commit; self-score >= 9 only when proven.

## 7. done.json (job root)
{
  "schema": "hermes-done/1", "job_id": "<job-id>", "kind": "review",
  "status": "complete", "result_md": "result.md",
  "self_score": 9.0, "loops": 5, "loop_scores": [6, 7, 8, 9, 9.0],
  "ledger_ok": true, "processes_stopped": true,
  "build_dir": null, "upload_zip": null, "qa": null,
  "files": ["<report path>"],
  "commits": ["<hash> <message>"], "open_items": []
}

## 8. Output locations
- Job root: result.md, done.json, progress.md, and the report <output path> (deliver in the job root, not only work/).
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

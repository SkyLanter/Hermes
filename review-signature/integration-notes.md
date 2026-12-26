# Integration notes: wiring the review signature into the reviewer flow

The reviewer runner is `C:/AI/orchestrator/review_runner.py` on NUC 1 (not present on the
worker that landed PR #4; plan key names must be checked there before wiring). In `run()`,
inside the per-reviewer loop, immediately after the verdict for one reviewer is computed and
`verdicts[rv["name"]] = {"verdict": verdict, ...}` is set, call:

```python
if verdict in ("pass", "fix"):
    publish_review({
        "reviewer_name": rv["name"],
        "reviewer_model": rv.get("model") or "unknown",
        "verdict": "OK" if verdict == "pass" else "FAIL",
        "repo": plan["repo"],
        "pr_number": plan.get("pr_number"),
        "commit_sha": plan["commit_sha"],
    }, dry_run=True)          # dry_run=True writes nothing; payloads are returned
```

`limit` and `error` outcomes are not reviews and are not published. One call per reviewer
gives one ledger line, one trailer, one PR comment block and one JOBS.md line per reviewer.
`publish_review` defaults to `dry_run=True`, so the call above is safe until a Boss-approved
live run flips `dry_run=False`; then enable only the writers that run is allowed to touch
(`post_comment=True`, `amend_trailer=True` with `repo_dir=` to add a review marker commit, `jobs_md=`), and read
`body["errors"]` for failures. Repository, PR number and sha come from the review plan JSON.

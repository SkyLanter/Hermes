#!/usr/bin/env python3
"""Real end-to-end proof of the automatic ready-for-qa chain, no human step.

Runs on a real local git pair (bare origin + working clone) with real commits,
real subprocess reviewer and fixer scripts, and the real state machine
(orchestrator/ready_for_qa_pipeline.py drive + evaluate) plus the real
review_loop.ReviewLoop in --auto-chain mode.

Scenarios:
  1. clean piece: ready-for-qa -> DeepSeek 1214 PASS -> Sonnet 5.6 PASS same SHA -> merged
  2. failing piece: DeepSeek FIX -> new SHA -> DeepSeek PASS -> Sonnet FIX -> new SHA
     -> DeepSeek PASS -> Sonnet PASS -> merged
  3. conflicting piece: both reviewers PASS -> merge conflict -> fix -> new SHA
     -> DeepSeek PASS -> Sonnet PASS -> merged

Usage: python tests/e2e_ready_for_qa_chain.py [--log-file PATH] [--json-file PATH]
Exit 0 only when all three scenarios end merged with the expected step sequence.
"""
import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
ORCH = REPO / "orchestrator"
sys.path.insert(0, str(ORCH))

import review_loop as rl  # noqa: E402
import ready_for_qa_pipeline as rqp  # noqa: E402
import workflow_auto as wf  # noqa: E402

REVIEWER_SCRIPT = r"""
import sys
from pathlib import Path
prompt = Path(sys.argv[1]).read_text(encoding="utf-8")
who = sys.argv[2]
body = prompt.split("----------", 1)[1] if "----------" in prompt else prompt
findings = []
tokens = {line.strip().lstrip("+-").strip() for line in body.splitlines()}
if "NEEDS_FIX" in tokens:
    findings.append("remove the NEEDS_FIX marker")
if who == "sonnet-5.6" and "SONNET_NEEDS_FIX" in tokens:
    findings.append("remove the SONNET_NEEDS_FIX marker")
if findings:
    print("\n".join("FIX: " + f for f in findings))
    print("REVIEW: FIX")
else:
    print("no problems found")
    print("REVIEW: PASS")
"""

FIXER_SCRIPT = r"""
import subprocess
import sys
from pathlib import Path
target = Path(sys.argv[1])
mode = sys.argv[2]
text = target.read_text(encoding="utf-8")
findings = sys.argv[3] if len(sys.argv) > 3 else ""
if mode == "conflict":
    # main and this branch changed the same line: merge origin/main and resolve it.
    subprocess.run(["git", "merge", "origin/main", "--no-edit"], check=False,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    text = "conflict resolved by the fixer\nclean after conflict\n"
    target.write_text(text, encoding="utf-8")
else:
    lines = text.splitlines()
    out = []
    if "sonnet" in findings.lower():
        for line in lines:
            out.append("sonnet fixed" if line.strip() == "SONNET_NEEDS_FIX" else line)
    else:
        for line in lines:
            out.append("fixed" if line.strip() == "NEEDS_FIX" else line)
    target.write_text("\n".join(out) + "\n", encoding="utf-8")
"""


def git(cwd, *args, check=True):
    proc = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise RuntimeError("git %s failed: out=%s err=%s" % (" ".join(args), proc.stdout.strip()[:200], proc.stderr.strip()[:300]))
    return proc.stdout.strip()


def setup_repo(tmp: Path):
    origin = tmp / "origin.git"
    git(tmp, "init", "--bare", str(origin))
    seed = tmp / "seed"
    seed.mkdir()
    git(seed, "init", "-b", "main")
    git(seed, "config", "user.name", "E2E Bot")
    git(seed, "config", "user.email", "e2e@local")
    (seed / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    git(seed, "add", "-A")
    git(seed, "commit", "-m", "main base")
    git(seed, "remote", "add", "origin", str(origin))
    git(seed, "push", "origin", "main")
    return origin


def new_piece(tmp: Path, name: str, content: str):
    work = tmp / ("work-" + name)
    git(tmp, "clone", "--branch", "main", str(tmp / "origin.git"), str(work))
    git(work, "config", "user.name", "E2E Bot")
    git(work, "config", "user.email", "e2e@local")
    git(work, "checkout", "-b", "feat/" + name)
    (work / "piece.txt").write_text(content, encoding="utf-8")
    git(work, "add", "-A")
    git(work, "commit", "-m", "piece %s" % name)
    git(work, "push", "origin", "feat/" + name)
    return work


def pt_now():
    now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=-8)))
    return now.strftime("%Y-%m-%d %H:%M PT")


def make_ops(work: Path, tmp: Path, pr: dict, log, reviewer_script: Path, fixer_script: Path):
    origin = tmp / "origin.git"
    branch = pr["branch"]

    def head():
        return git(work, "rev-parse", "HEAD")

    def conflict_check():
        proc = subprocess.run(["git", "merge-tree", "--write-tree", "origin/main", "HEAD"],
                              cwd=str(work), capture_output=True, text=True)
        return "MERGEABLE" if proc.returncode == 0 else "CONFLICTING"

    class Ops:
        def review(self, number, sha, reviewer):
            live = git(work, "rev-parse", "HEAD")
            if live != sha:
                raise RuntimeError("checkout %s != reviewed sha %s" % (live[:12], sha[:12]))
            diff = git(work, "diff", "origin/main...HEAD")
            prompt = tmp / ("prompt-%s.md" % reviewer)
            prompt.write_text("Review the diff at head SHA %s\n----------\n%s" % (sha, diff),
                              encoding="utf-8")
            who = "sonnet-5.6" if reviewer == "sonnet" else reviewer
            proc = subprocess.run([sys.executable, str(reviewer_script), str(prompt), who],
                                  capture_output=True, text=True)
            last = [x for x in proc.stdout.strip().splitlines() if x.strip()][-1]
            verdict = "PASS" if last.strip() == "REVIEW: PASS" else "FAIL"
            log("  reviewer %s on %s -> %s" % (reviewer, sha[:12], verdict))
            if verdict == "PASS":
                model = "deepseek-v4.1-flash-1214" if reviewer == "deepseek" else "claude-sonnet-5-6"
                reviewer_name = "deepseek-1214" if reviewer == "deepseek" else "sonnet-5.6"
            else:
                model = "deepseek-v4.1-flash-1214" if reviewer == "deepseek" else "claude-sonnet-5-6"
                reviewer_name = "deepseek-1214" if reviewer == "deepseek" else "sonnet-5.6"
            sig_text = ("Reviewer: %s\nModel: %s\nCommit reviewed: %s\nDate (PT): %s\n"
                        "Verdict: %s\nSigned-off: %s\n"
                        % (reviewer_name, model, sha, pt_now(), verdict, reviewer_name))
            return wf.parse_signature(sig_text)

        def fix(self, number, sha, findings):
            mode = "conflict" if any("conflict" in f for f in findings) else "normal"
            proc = subprocess.run([sys.executable, str(fixer_script), str(work / "piece.txt"), mode,
                                   " ".join(str(f) for f in findings)],
                                  cwd=str(work), capture_output=True, text=True)
            if mode == "conflict":
                git(work, "add", "piece.txt")
                git(work, "commit", "--no-edit")
            else:
                git(work, "add", "-A")
                git(work, "commit", "-m", "fixer: apply review findings")
            git(work, "push", "origin", branch)
            new_sha = git(work, "rev-parse", "HEAD")
            pr["headRefOid"] = new_sha
            pr["boss_ok_sha"] = new_sha
            pr["mergeable"] = conflict_check()
            pr["mergeStateStatus"] = "CLEAN" if pr["mergeable"] == "MERGEABLE" else "DIRTY"
            log("  fixer (%s) -> new head %s (mergeable=%s)" % (mode, new_sha[:12], pr["mergeable"]))
            return new_sha

        def merge(self, number, sha):
            git(work, "fetch", "origin")
            git(work, "checkout", "main")
            git(work, "reset", "--hard", "origin/main")
            proc = subprocess.run(["git", "merge", "--no-ff", sha, "-m", "merge PR #%d" % number],
                                  cwd=str(work), capture_output=True, text=True)
            if proc.returncode != 0:
                git(work, "merge", "--abort", check=False)
                git(work, "checkout", branch)
                return {"merged": False, "reason": "merge conflict: " + proc.stderr.strip()[:120]}
            merged_sha = git(work, "rev-parse", "HEAD")
            git(work, "push", "origin", "main")
            git(work, "checkout", branch)
            self.merged = True
            pr["mergeCommit"] = merged_sha
            log("  merge gate merged %s into main -> %s" % (sha[:12], merged_sha[:12]))
            return {"merged": True, "merged_sha": merged_sha}

        def get_pr(self, number):
            if getattr(self, "merged", False):
                return {"state": "MERGED", "merged": True, "mergeCommit": pr.get("mergeCommit")}
            return {"state": "OPEN", "merged": False, "isDraft": False, "baseRefName": "main",
                    "headRefOid": pr.get("headRefOid"), "mergeable": pr.get("mergeable"),
                    "mergeStateStatus": pr.get("mergeStateStatus"),
                    "boss_ok": pr.get("boss_ok"), "boss_ok_sha": pr.get("boss_ok_sha"),
                    "files": ["piece.txt"]}

    return Ops(), conflict_check


def run_scenario(tmp: Path, name: str, content: str, main_extra: str, log):
    origin = new_piece(tmp, name, content)
    work = origin
    if main_extra:
        # advance origin/main with a conflicting change to the same file
        bare = tmp / "origin.git"
        tmp2 = tmp / ("main-" + name)
        git(tmp, "clone", str(bare), str(tmp2))
        git(tmp2, "config", "user.name", "E2E Bot")
        git(tmp2, "config", "user.email", "e2e@local")
        git(tmp2, "checkout", "main")
        (tmp2 / "piece.txt").write_text(main_extra, encoding="utf-8")
        git(tmp2, "add", "-A")
        git(tmp2, "commit", "-m", "main conflicts with piece " + name)
        git(tmp2, "push", "origin", "main")
        git(work, "fetch", "origin")
    sha = git(work, "rev-parse", "HEAD")
    branch = "feat/" + name
    pr = {"number": 1 if name == "clean" else (2 if name == "fail" else 3),
          "state": "OPEN", "isDraft": False, "baseRefName": "main",
          "headRefOid": sha, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
          "boss_ok": True, "boss_ok_sha": sha, "files": ["piece.txt"], "branch": branch}
    reviewer_script = tmp / "reviewer.py"
    fixer_script = tmp / "fixer.py"
    reviewer_script.write_text(REVIEWER_SCRIPT, encoding="utf-8")
    fixer_script.write_text(FIXER_SCRIPT, encoding="utf-8")
    ops, conflict_check = make_ops(work, tmp, pr, log, reviewer_script, fixer_script)
    pr["mergeable"] = conflict_check()
    pr["mergeStateStatus"] = "CLEAN" if pr["mergeable"] == "MERGEABLE" else "DIRTY"
    log("scenario %s: ready-for-qa piece at %s (mergeable=%s)" % (name, sha[:12], pr["mergeable"]))
    sigs = {}
    piece = {"piece_state": "ready-for-qa", "pr_number": pr["number"]}
    result = rqp.drive(piece, pr, sigs, ops, checks_for=lambda n, s: [{"conclusion": "SUCCESS"}],
                       log=log, max_steps=20)
    log("scenario %s result: status=%s merged=%s steps=%d final_sha=%s" % (
        name, result["status"], result["merged"], len(result["steps"]),
        str(result.get("head_sha") or "")[:12]))
    return result, pr, sigs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--log-file", default="")
    ap.add_argument("--json-file", default="")
    args = ap.parse_args()
    lines = []

    def log(msg):
        lines.append(msg)

    tmp = Path(tempfile.mkdtemp(prefix="e2e-rfq-"))
    summary = {"schema": "hermes-rfq-e2e/1", "scenarios": {}}
    ok = True
    try:
        setup_repo(tmp)
        # 1. clean pass chain
        res, pr, sigs = run_scenario(tmp, "clean", "good piece work\n", "", log)
        seq = [(s.get("action"), s.get("reviewer")) for s in res["steps"]]
        expected = [("review", "deepseek"), ("review", "sonnet"), ("merge", None), ("merged", None)]
        good = res["merged"] is True and res["status"] == "merged" and seq == expected
        summary["scenarios"]["clean"] = {"merged": res["merged"], "status": res["status"],
                                         "steps": seq, "final_sha": res.get("head_sha"),
                                         "merged_sha": res.get("merged_sha"),
                                         "pass": good}
        ok = ok and good

        # 2. FAIL bounce-back (DeepSeek FIX, then Sonnet FIX), re-review each time
        res2, pr2, sigs2 = run_scenario(tmp, "fail", "work\nNEEDS_FIX\nSONNET_NEEDS_FIX\n", "", log)
        seq2 = [(s.get("action"), s.get("reviewer")) for s in res2["steps"]]
        reviews2 = [s for s in res2["steps"] if s.get("action") == "review"]
        fixes2 = [s for s in res2["steps"] if s.get("action") == "fix"]
        order2 = [r["reviewer"] for r in reviews2]
        good2 = (res2["merged"] is True and len(fixes2) == 2 and len(reviews2) == 5
                 and order2 == ["deepseek", "deepseek", "sonnet", "deepseek", "sonnet"])
        summary["scenarios"]["fail"] = {"merged": res2["merged"], "status": res2["status"],
                                        "steps": seq2, "fixes": len(fixes2), "reviews": len(reviews2),
                                        "final_sha": res2.get("head_sha"), "pass": good2}
        ok = ok and good2

        # 3. merge conflict bounce-back: both reviews PASS, conflict -> fix -> re-review
        res3, pr3, sigs3 = run_scenario(tmp, "conflict", "shared line from piece\n",
                                        "shared line from main\n", log)
        seq3 = [(s.get("action"), s.get("reviewer")) for s in res3["steps"]]
        reviews3 = [s for s in res3["steps"] if s.get("action") == "review"]
        fixes3 = [s for s in res3["steps"] if s.get("action") == "fix"]
        good3 = (res3["merged"] is True and len(fixes3) == 1 and len(reviews3) == 2
                 and reviews3[0]["reviewer"] == "deepseek" and reviews3[1]["reviewer"] == "sonnet"
                 and any("merge conflict" in (s.get("reason") or "") for s in res3["steps"]))
        summary["scenarios"]["conflict"] = {"merged": res3["merged"], "status": res3["status"],
                                            "steps": seq3, "fixes": len(fixes3),
                                            "reviews": len(reviews3), "final_sha": res3.get("head_sha"),
                                            "pass": good3}
        ok = ok and good3

        # 4. ReviewLoop auto-chain unit proof (no Boss OK, Sonnet 5.6 second, same SHA)
        calls = []
        def fake_resolve(pr):
            return "b" * 40
        def fake_reviewer(name, pr, sha, rnd):
            calls.append(("review", name, sha))
            return rl.ReviewOutcome(rl.PASS, ())
        def fake_fix(*a):
            raise AssertionError("no fix expected")
        def fake_merge(pr, sha):
            calls.append(("merge", sha))
            return rl.MergeOutcome(True, "c" * 40, "")
        loop = rl.ReviewLoop(pr=99, resolve_head=fake_resolve, run_reviewer=fake_reviewer,
                             apply_fix=fake_fix, merge=fake_merge, reviewers=rl.AUTO_REVIEWERS,
                             auto_chain=True, conflict_reason_fn=lambda pr, sha: None)
        lr = loop.run()
        good4 = (lr.status == "merged" and [c[1] for c in calls if c[0] == "review"] ==
                 ["deepseek-1214", "sonnet-5.6"] and calls[-1][0] == "merge"
                 and rl.REVIEWERS == ("deepseek-1214", "opus-5.6"))
        summary["scenarios"]["review_loop_auto_chain"] = {"status": lr.status, "calls": calls,
                                                          "pass": good4}
        ok = ok and good4
        summary["all_pass"] = ok
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    text = "\n".join(lines)
    print(text)
    print("E2E " + ("PASS" if ok else "FAIL"))
    if args.log_file:
        Path(args.log_file).write_text(text + "\nE2E " + ("PASS" if ok else "FAIL") + "\n", encoding="utf-8")
    if args.json_file:
        Path(args.json_file).write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

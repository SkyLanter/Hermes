#!/usr/bin/env python
"""gate-check.py <job folder> [--json]

Runs the dispatcher's done.json gate (dispatcher.gate_check, the same function the review step uses) on any job
folder and prints PASS or FAIL plus the exact missing list. Exit code 0 = pass, 1 = fail, 2 = usage/import error.

Deployed copy (deploy-test.ps1 -Part tools): C:\\AI\\shared\\hermes-tuning\\tools\\gate-check.py
It loads dispatcher.py from the test dispatcher folder (HERMES_TEST_DISPATCHER env var overrides the search).
"""
import json
import os
import sys
from pathlib import Path


def find_dispatcher():
    here = Path(__file__).resolve().parent
    cands = []
    env = os.environ.get("HERMES_TEST_DISPATCHER")
    if env:
        cands.append(Path(env))
    cands += [
        here.parent / "test-dispatcher",                              # deployed tools/ next to test-dispatcher/
        here / "test-dispatcher",
        Path(r"C:\AI\shared\hermes-tuning\test-dispatcher"),         # deployed test dispatcher
        Path(r"C:\AI\shared\hermes-tuning\repo\tune\test-dispatcher"),  # repo source
    ]
    for c in cands:
        if (c / "dispatcher.py").is_file():
            return c
    return None


def main(argv):
    args = [a for a in argv[1:] if not a.startswith("--")]
    if not args:
        print("usage: gate-check.py <job folder> [--json]")
        return 2
    d = Path(args[0])
    if not d.is_dir():
        print(f"ERROR: not a folder: {d}")
        return 2
    ddir = find_dispatcher()
    if ddir is None:
        print("ERROR: dispatcher.py not found (set HERMES_TEST_DISPATCHER)")
        return 2
    sys.path.insert(0, str(ddir))
    try:
        import dispatcher as disp
    except Exception as e:
        print(f"ERROR: could not import dispatcher.py from {ddir}: {e!r}")
        return 2
    rc = (disp.cfg().get("review") or {})
    res = disp.gate_check(d, rc)
    if "--json" in argv:
        print(json.dumps(res, indent=1))
        return 0 if res.get("pass") else 1
    print("PASS" if res.get("pass") else "FAIL")
    print(f"job: {d.name}")
    print(f"self_score: {res.get('self_score')}  self_loops: {res.get('self_loops')}  score_source: {res.get('score_source')}")
    if res.get("missing"):
        print("missing:")
        for m in res["missing"]:
            print(f"- {m}")
    return 0 if res.get("pass") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))

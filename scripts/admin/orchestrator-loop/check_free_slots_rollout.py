#!/usr/bin/env python3
"""Rollout check for PR #85: live free-slot dispatch change and next-tick pickup.

Merging the branch to main is not activation. The check has to run on the orchestrator
host (NUC 1) AFTER the merged orchestrator and device-router files are copied there:

    python scripts/admin/orchestrator-loop/check_free_slots_rollout.py
    python scripts/admin/orchestrator-loop/check_free_slots_rollout.py --root C:\\AI\\orchestrator-home --dispatcher-dir C:\\AI\\device-router

It is read-only. It checks the live files on the host (not this repo copy), imports the
live hyper_proactive.py in a subprocess to prove the shared QUEUE_SETTLE_S loads, and reads
the orch-loop heartbeat to prove a tick finished with rc 0 after the live file was updated.

Exit codes:
  0  ROLLOUT: LIVE      every check passed on this host
  1  ROLLOUT: NOT LIVE  one or more checks failed (see the FAIL lines)
  2  NOT ON ORCHESTRATOR HOST  the orchestrator root is missing here; run on NUC 1

Language note: Python on purpose. The file checks the live Python modules by importing
them in place; a compiled helper would still have to call this interpreter and could not
verify the deployed source any better.
"""
import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

DEFAULT_ROOT = r"C:\AI\orchestrator-home"
DEFAULT_DISPATCHER_DIR = r"C:\AI\device-router"
HEARTBEAT_MAX_AGE_S = 30.0  # same stale threshold as orch_loop.py loop_status()
# Expected free_slots_for() answers from the live hyper_proactive.py (14 job cap, 92% RAM gate).
EXPECTED_SLOTS = [
    ("50.9% RAM, 12 jobs", 2),
    ("50.9% RAM, 14 jobs", 0),
    ("40.0% RAM, 0 jobs", 14),
    ("92.0% RAM, 0 jobs", 0),
    ("92.1% RAM, 3 jobs", 0),
]
IMPORT_SNIPPET = (
    "import json, sys; sys.path.insert(0, sys.argv[1]); "
    "import hyper_proactive as h; "
    "vals = [h.free_slots_for(t) for t in json.loads(sys.argv[2])]; "
    "print(json.dumps({'settle': h.QUEUE_SETTLE_S, 'slots': vals}))"
)


def result(ok_lines, fail_lines, line, ok):
    (ok_lines if ok else fail_lines).append(line)
    print(("OK: " if ok else "FAIL: ") + line)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Rollout check: live free-slot dispatch + next-tick pickup")
    ap.add_argument("--root", default=DEFAULT_ROOT, help=f"orchestrator root on this host (default {DEFAULT_ROOT})")
    ap.add_argument("--dispatcher-dir", default=DEFAULT_DISPATCHER_DIR,
                    help=f"live device-router folder on this host (default {DEFAULT_DISPATCHER_DIR})")
    ap.add_argument("--python", default=sys.executable, help="interpreter that runs the live orchestrator")
    ap.add_argument("--now", type=float, default=None, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    now = time.time() if args.now is None else float(args.now)

    root = Path(args.root)
    orch_dir = root / "orchestrator"
    dispatch_dir = Path(args.dispatcher_dir)
    hp_path = orch_dir / "hyper_proactive.py"
    hb_path = orch_dir / "orch-loop-heartbeat.json"
    log_path = orch_dir / "orch-loop.log"

    if not orch_dir.is_dir() or not hp_path.is_file():
        print(f"NOT ON ORCHESTRATOR HOST: {hp_path} not found on this host")
        print("Run this check on NUC 1 (the orchestrator host) after the merged files are copied there.")
        print("ROLLOUT: UNKNOWN (must be checked on the target machine; not live until it passes there)")
        return 2

    ok_lines, fail_lines = [], []
    print(f"host: {os.environ.get('COMPUTERNAME') or os.uname().nodename}  root: {root}  dispatcher: {dispatch_dir}")

    # 1. Live orchestrator file carries the new free-slot code.
    text = hp_path.read_text(encoding="utf-8", errors="replace")
    result(ok_lines, fail_lines,
           f"live hyper_proactive.py has free_slots_for and the shared QUEUE_SETTLE_S import ({hp_path})",
           "def free_slots_for" in text and "queue_settle" in text and "QUEUE_SETTLE_S" in text)

    # 2. Live module imports and answers the slot math. The live file resolves the shared constant
    #    as <parents[1]>/device-router/queue_settle.py, so this also proves that path exists here.
    settle_src = hp_path.resolve().parents[1] / "device-router" / "queue_settle.py"
    result(ok_lines, fail_lines,
           f"shared constant file resolves beside the live orchestrator tree ({settle_src})",
           settle_src.is_file())
    live_settle = None
    try:
        cp = subprocess.run(
            [args.python, "-c", IMPORT_SNIPPET, str(orch_dir), json.dumps([t for t, _ in EXPECTED_SLOTS])],
            capture_output=True, text=True, timeout=30)
        if cp.returncode != 0:
            err = (cp.stderr or cp.stdout or "").strip().splitlines()
            result(ok_lines, fail_lines,
                   f"live hyper_proactive.py imports cleanly: {err[-1] if err else 'exit ' + str(cp.returncode)}", False)
        else:
            data = json.loads(cp.stdout.strip().splitlines()[-1])
            live_settle = data.get("settle")
            slots = data.get("slots")
            want = [v for _, v in EXPECTED_SLOTS]
            result(ok_lines, fail_lines,
                   f"live free_slots_for matches the 14-slot/92% gate math: got {slots}, want {want}", slots == want)
    except Exception as e:  # noqa: BLE001 - report the real failure, never crash the check
        result(ok_lines, fail_lines, f"live hyper_proactive.py import probe failed: {type(e).__name__}: {e}", False)

    # 3. Dispatcher side: same shared constant, and the dispatcher imports it rather than a local copy.
    disp_settle_file = dispatch_dir / "queue_settle.py"
    disp_py = dispatch_dir / "dispatcher.py"
    disp_settle = None
    if disp_settle_file.is_file():
        ns = {}
        try:
            exec(compile(disp_settle_file.read_text(encoding="utf-8"), str(disp_settle_file), "exec"), ns)
            disp_settle = ns.get("QUEUE_SETTLE_S")
        except Exception as e:  # noqa: BLE001
            result(ok_lines, fail_lines, f"live dispatcher queue_settle.py unreadable: {e}", False)
    result(ok_lines, fail_lines,
           f"live dispatcher has the shared constant file with QUEUE_SETTLE_S ({disp_settle_file}: {disp_settle})",
           isinstance(disp_settle, (int, float)))
    if disp_py.is_file():
        dtext = disp_py.read_text(encoding="utf-8", errors="replace")
        result(ok_lines, fail_lines,
               f"live dispatcher.py imports QUEUE_SETTLE_S from queue_settle ({disp_py})",
               "from queue_settle import QUEUE_SETTLE_S" in dtext)
    else:
        result(ok_lines, fail_lines, f"live dispatcher.py present ({disp_py})", False)
    if live_settle is not None and disp_settle is not None:
        result(ok_lines, fail_lines,
               f"orchestrator and dispatcher settle thresholds agree: {live_settle} == {disp_settle}",
               float(live_settle) == float(disp_settle))

    # 4. Next-tick pickup: a tick finished rc 0 after the live file was last written, heartbeat fresh.
    hp_mtime = hp_path.stat().st_mtime
    if not hb_path.is_file():
        result(ok_lines, fail_lines, f"loop heartbeat present ({hb_path})", False)
    else:
        try:
            hb = json.loads(hb_path.read_text(encoding="utf-8"))
        except Exception as e:  # noqa: BLE001
            hb = {}
            result(ok_lines, fail_lines, f"loop heartbeat readable: {e}", False)
        updated = hb.get("updated")
        finished = hb.get("last_tick_finished")
        rc = hb.get("last_tick_rc")
        ticks = hb.get("ticks")
        age = (now - float(updated)) if isinstance(updated, (int, float)) else None
        result(ok_lines, fail_lines,
               f"loop heartbeat is fresh: age {age if age is None else round(age, 1)} s (<= {HEARTBEAT_MAX_AGE_S:g} s), "
               f"state {hb.get('state')!r}, ticks {ticks}, last_tick_rc {rc}",
               age is not None and 0 <= age <= HEARTBEAT_MAX_AGE_S and rc == 0 and (ticks or 0) >= 1)
        result(ok_lines, fail_lines,
               f"next tick picked up the updated file: last_tick_finished {finished} > hyper_proactive.py mtime "
               f"{round(hp_mtime, 1)} (delta {None if not isinstance(finished, (int, float)) else round(finished - hp_mtime, 1)} s)",
               isinstance(finished, (int, float)) and finished > hp_mtime)
    result(ok_lines, fail_lines, f"loop log present ({log_path})", log_path.is_file())

    if fail_lines:
        print(f"ROLLOUT: NOT LIVE ({len(fail_lines)} check(s) failed on this host)")
        return 1
    print("ROLLOUT: LIVE (live files updated and a tick picked them up with rc 0 on this host)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

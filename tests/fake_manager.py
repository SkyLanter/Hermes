#!/usr/bin/env python3
"""Fake manager CLI for planner/retry tests. Deterministic plan, optional delay and failure.

Usage: python fake_manager.py --calls FILE --delay SEC [--fail-substr TEXT] --prompt PROMPT_FILE

Each call appends START/END lines to --calls with a timestamp so tests can compute wall time
and peak concurrency. The plan only depends on the instruction JSON in the prompt, so
sequential and parallel planning produce identical plans.
"""
import argparse, json, os, sys, time


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--calls", required=True)
    ap.add_argument("--delay", type=float, default=0.0)
    ap.add_argument("--fail-substr", default="")
    ap.add_argument("--prompt", required=True)
    a = ap.parse_args()
    text = ""
    try:
        with open(a.prompt, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        pass
    goal, wid = "", ""
    try:
        block = text.split("INSTRUCTION:\n", 1)[1].split("\n\nOPEN AND RECENT WORK:", 1)[0]
        ins = json.loads(block)
        goal = str(ins.get("goal") or "")
        wid = str(ins.get("id") or "")
    except Exception:
        pass
    pid = os.getpid()

    def note(line):
        # Cross-process lock around the append so concurrent manager processes never lose a line.
        lock = open(a.calls + ".lock", "a+")
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX)
            fd = os.open(a.calls, os.O_WRONLY | os.O_CREAT | os.O_APPEND)
            try:
                os.write(fd, (line + "\n").encode("utf-8"))
            finally:
                os.close(fd)
        finally:
            try:
                if os.name == "nt":
                    lock.seek(0)
                    import msvcrt
                    msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(lock, fcntl.LOCK_UN)
            except OSError:
                pass
            lock.close()

    note(f"START\t{wid}\t{time.time():.6f}\t{pid}\t{a.prompt}")
    if a.fail_substr and a.fail_substr in goal:
        if a.delay:
            time.sleep(a.delay)
        note(f"FAIL\t{wid}\t{time.time():.6f}\t{pid}")
        print("fake manager failure", file=sys.stderr)
        return 3
    if a.delay:
        time.sleep(a.delay)
    plan = {"already_done": False, "reason": f"fake atomic plan for {wid or 'job'}", "atomic": True,
            "subagents": [{"piece": f"do: {goal}", "done_means": "proof", "kind": "coding", "phase": 1,
                           "owns": ["work.md"]},
                          {"piece": "check the work with real tests", "done_means": "Verdict line",
                           "kind": "review", "phase": 2, "needs": [1], "check": True,
                           "owns": ["qa/check/"]}]}
    note(f"END\t{wid}\t{time.time():.6f}\t{pid}")
    print(json.dumps(plan))
    return 0


if __name__ == "__main__":
    sys.exit(main())

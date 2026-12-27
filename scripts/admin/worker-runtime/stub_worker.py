"""Sandbox stub of the device-router worker intake for startup/readiness tests."""
import argparse, ctypes, json, os, time
from datetime import datetime, timezone
from pathlib import Path


def is_elevated():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    a = ap.parse_args()
    rd = Path(a.dir); inbox = rd / "inbox"; state = rd / "state"
    inbox.mkdir(parents=True, exist_ok=True); state.mkdir(parents=True, exist_ok=True)
    pid = os.getpid()
    (rd / "worker.pid").write_text(str(pid), encoding="utf-8")
    (rd / "worker_started.json").write_text(json.dumps({"pid": pid, "elevated": is_elevated()}), encoding="utf-8")
    while True:
        (rd / "heartbeat.json").write_text(json.dumps({"pid": pid, "at": time.time()}), encoding="utf-8")
        for f in sorted(inbox.glob("*.md")):
            try:
                body = f.read_text(encoding="utf-8")
                stem = f.stem
                (state / (stem + ".json")).write_text(json.dumps({
                    "accepted": True, "bytes": len(body), "pid": pid,
                    "at": datetime.now(timezone.utc).isoformat()}), encoding="utf-8")
                f.unlink()
            except Exception:
                pass
        time.sleep(0.5)


if __name__ == "__main__":
    main()

"""Sandbox stub of the Hermes gateway for worker startup tests (writes same signals as the real one)."""
import argparse, ctypes, json, os, sys, threading, time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path


def is_elevated():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return None


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/api/status":
            body = json.dumps({"status": "running", "pid": os.getpid()}).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        else:
            self.send_response(404); self.end_headers()
    def log_message(self, *a):
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--home", required=True)
    ap.add_argument("--port", type=int, required=True)
    a = ap.parse_args()
    home = Path(a.home); home.mkdir(parents=True, exist_ok=True)
    pid = os.getpid()
    (home / "gateway.pid").write_text(json.dumps({"pid": pid, "kind": "hermes-gateway"}), encoding="utf-8")
    (home / "gateway.lock").write_text(json.dumps({"pid": pid}), encoding="utf-8")
    (home / "gateway_started.json").write_text(json.dumps({"pid": pid, "elevated": is_elevated()}), encoding="utf-8")
    srv = HTTPServer(("127.0.0.1", a.port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    while True:
        (home / "gateway_state.json").write_text(json.dumps({
            "pid": pid, "gateway_state": "running",
            "updated_at": datetime.now(timezone.utc).isoformat()}), encoding="utf-8")
        time.sleep(1.0)


if __name__ == "__main__":
    main()

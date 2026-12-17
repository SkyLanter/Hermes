#!/usr/bin/env python3
"""Print /api/profiles display names from the local running Hermes gateway."""
import json
import subprocess
import sys
import urllib.error
import urllib.request


def mint(exe: str) -> str:
    p = subprocess.run(
        [exe, "gateway", "tickets", "--serve"],
        input=json.dumps({"id": 1, "purpose": "native-http"}) + "\n",
        capture_output=True,
        text=True,
        timeout=30,
    )
    lines = [line for line in p.stdout.splitlines() if line.strip()]
    if not lines:
        raise SystemExit(f"ticket mint failed rc={p.returncode}: {p.stderr[:200]}")
    return json.loads(lines[-1])["ticket"]


def main() -> None:
    exe = sys.argv[1] if len(sys.argv) > 1 else "hermes"
    req = urllib.request.Request(
        "http://127.0.0.1:9120/api/profiles",
        headers={"x-hermes-gateway-ticket": mint(exe)},
    )
    try:
        data = json.loads(urllib.request.urlopen(req, timeout=15).read().decode())
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"GET /api/profiles -> {exc.code}: {exc.read().decode()[:200]}")
    rows = [
        {k: p.get(k) for k in ("name", "display_name", "is_default")}
        for p in data.get("profiles", [])
    ]
    print(json.dumps(rows))


if __name__ == "__main__":
    main()

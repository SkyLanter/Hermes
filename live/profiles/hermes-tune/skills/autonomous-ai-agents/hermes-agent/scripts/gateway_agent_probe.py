#!/usr/bin/env python3
"""Probe the local Hermes gateway over its WebSocket: profile roster + one fresh chat turn.

Run on the target machine (gateway on 127.0.0.1:9120):
    python gateway_agent_probe.py [hermes_exe] [--prompt TEXT]

Reads hermes_cmd/env from C:\\AI\\device-router\\worker.json when present (so the same
script works on NUC, Scar and Acer when piped over SSH). Prints profiles.list rows
(name/display_name/ui_meta/model/provider/path), then creates a fresh session and prints
the completed assistant text (including the cost footer).
"""
import argparse
import asyncio
import json
import os
import socket
import subprocess
import sys
import uuid
from pathlib import Path

import websockets

DEFAULT_PROMPT = (
    "Run the shell command `hostname` with your terminal tool. Then reply with exactly the "
    "hostname on the first line and the words \"agent ready\" on the second line. "
    "No other text, no code fences."
)


def resolve_command(exe: str | None):
    env = os.environ.copy()
    worker_json = Path(r"C:\AI\device-router\worker.json")
    worker_env = {}
    if exe:
        cmd = [exe]
    elif worker_json.exists():
        data = json.loads(worker_json.read_text(encoding="utf-8-sig"))
        cmd = list(data.get("hermes_cmd") or ["hermes"])
        worker_env = data.get("env") or {}
    else:
        cmd = ["hermes"]
    for key, value in worker_env.items():
        if key.upper().startswith(("PYTHONPATH", "HERMES_", "PYTHONUTF8")):
            env[key] = value
    home = Path(r"C:\hermes\home")
    if home.exists() and "HERMES_HOME" not in env:
        env["HERMES_HOME"] = str(home)
    return cmd, env


def mint_ticket(cmd, env):
    proc = subprocess.Popen(
        cmd + ["gateway", "tickets", "--serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        env=env,
    )
    try:
        first = proc.stdout.readline()
        if not first.strip():
            raise SystemExit("ticket mint failed: no greeting line")
        json.loads(first)
        proc.stdin.write(json.dumps({"id": 1, "purpose": "interactive"}) + "\n")
        proc.stdin.flush()
        reply = proc.stdout.readline()
        if not reply.strip():
            raise SystemExit("ticket mint failed: no ticket line")
        ticket = json.loads(reply).get("ticket")
        if not ticket:
            raise SystemExit("ticket mint failed: missing ticket field")
        return ticket
    finally:
        proc.terminate()


def event_payload(message: dict) -> dict:
    payload = message.get("payload") or (message.get("params") or {}).get("payload") or message.get("result") or {}
    return payload if isinstance(payload, dict) else {"text": str(payload)}


def event_type(message: dict):
    return (
        message.get("type")
        or message.get("event")
        or (message.get("params") or {}).get("event")
        or (message.get("params") or {}).get("type")
    )


def event_session(message: dict):
    return message.get("session_id") or (message.get("params") or {}).get("session_id")


async def probe(ticket: str, prompt: str):
    uri = "ws://127.0.0.1:9120/api/ws"
    headers = {"subprotocol": ["hermes-gateway-v1", "hermes-gateway-ticket." + ticket]}
    async with websockets.connect(uri, subprotocols=headers["subprotocol"], open_timeout=10, max_size=8 * 1024 * 1024) as ws:
        await ws.send(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "profiles.list", "params": {}}))
        while True:
            message = json.loads(await asyncio.wait_for(ws.recv(), 20))
            if message.get("id") == 1:
                if message.get("error"):
                    raise SystemExit(f"profiles.list error: {message['error']}")
                for profile in message.get("result", {}).get("profiles", []):
                    row = {k: profile.get(k) for k in ("name", "display_name", "ui_meta", "model", "provider", "path")}
                    print("PROFILE", json.dumps(row, ensure_ascii=False))
                break

        await ws.send(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "session.create", "params": {"source": "gui"}}))
        while True:
            message = json.loads(await asyncio.wait_for(ws.recv(), 30))
            if message.get("id") == 2:
                if message.get("error"):
                    raise SystemExit(f"session.create error: {message['error']}")
                session_id = message["result"].get("session_id")
                break
        print("SESSION", session_id)

        await ws.send(json.dumps({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "prompt.submit",
            "params": {"session_id": session_id, "text": prompt, "submission_id": str(uuid.uuid4())},
        }))
        while True:
            message = json.loads(await asyncio.wait_for(ws.recv(), 240))
            if message.get("id") == 3 and message.get("error"):
                raise SystemExit(f"prompt.submit error: {message['error']}")
            if event_session(message) == session_id and event_type(message) == "message.complete":
                payload = event_payload(message)
                print("COMPLETE", payload.get("text") or payload.get("content") or json.dumps(payload, ensure_ascii=False))
                return


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hermes_exe", nargs="?", help="hermes executable; defaults to worker.json hermes_cmd")
    parser.add_argument("--prompt", default=DEFAULT_PROMPT)
    args = parser.parse_args()
    cmd, env = resolve_command(args.hermes_exe)
    print("HOST", socket.gethostname(), "CMD", json.dumps(cmd))
    asyncio.run(probe(mint_ticket(cmd, env), args.prompt))


if __name__ == "__main__":
    main()

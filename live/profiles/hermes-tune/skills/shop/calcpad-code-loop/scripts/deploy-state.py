#!/usr/bin/env python
"""Which build is production actually serving, and where did it come from?

Prints the recent production deployments newest-first with local time, id, and
`SHA` or `NO-SHA-DIRTY` (a CLI deploy of a dirty working tree, no git metadata),
then the deployment that currently holds the calcpad-mu alias.

Requires `vercel` on PATH, e.g.
    export PATH="/c/hermes/home/tools/node-26.12.1-win32-x64:$PATH"

Usage: python scripts/deploy-state.py [--project calcpad] [--alias calcpad-mu.vercel.app] [--limit 8]
"""
import argparse
import datetime
import json
import subprocess
import sys


def vercel_json(*args):
    out = subprocess.run(["vercel", *args, "--json"], capture_output=True, text=True)
    if out.returncode != 0:
        sys.exit("vercel failed: " + (out.stderr or out.stdout).strip()[:400])
    text = out.stdout.strip()
    start = text.find("{")
    if start < 0:
        sys.exit("vercel returned no JSON: " + text[:200])
    return json.loads(text[start:])


def stamp(ms):
    return datetime.datetime.fromtimestamp(ms / 1000).strftime("%H:%M:%S")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", default="calcpad")
    ap.add_argument("--alias", default="calcpad-mu.vercel.app")
    ap.add_argument("--limit", type=int, default=8)
    args = ap.parse_args()

    listing = vercel_json("ls", args.project, "--environment", "production")
    rows = listing.get("deployments") or []
    print("recent production deployments (newest first)")
    for d in rows[: args.limit]:
        meta = d.get("meta") or {}
        sha = meta.get("gitCommitSha")
        label = sha[:7] if sha else "NO-SHA-DIRTY"
        msg = (meta.get("gitCommitMessage") or "")[:50]
        print(f"  {stamp(d['createdAt'])}  {label:<13} {d['id']}  {d.get('state','')[:7]:<7} {msg}")

    current = vercel_json("inspect", args.alias)
    aliases = current.get("aliases") or []
    meta = current.get("meta") or {}
    sha = meta.get("gitCommitSha")
    print("\nalias holder")
    print(
        f"  {args.alias} -> {current.get('id')} {current.get('url')} "
        f"{stamp(current['createdAt'])} {current.get('readyState')} "
        f"{'SHA=' + sha[:7] if sha else 'NO-SHA (dirty tree or CLI deploy)'}"
    )
    print(f"  aliases on it: {aliases}")
    if not sha:
        print(
            "\nWARNING: production is serving a deployment with no commit metadata.\n"
            "That is a CLI deploy of a working tree, not a merge — redeploy from a clean\n"
            "worktree at origin/main before judging any regression against it."
        )


if __name__ == "__main__":
    main()

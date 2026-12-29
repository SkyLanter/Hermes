"""Review signature system: record, ledger, visible signatures and re-review queue.

Python is a deliberate exception to the Rust default: this is git, gh, JSONL and
JOBS.md glue with no service or performance need.
"""
import argparse, json, os, re, socket, subprocess, sys, tempfile, time
from datetime import datetime, timedelta, timezone
from pathlib import Path

LEDGER_PATH = "C:/AI/shared/review-ledger.jsonl"
SCHEMA = "review-sig/1"
REQ = ("reviewer_name", "reviewer_model", "verdict", "repo", "commit_sha", "reviewed_at", "source")
FIELDS = ("schema", "reviewer_name", "reviewer_model", "verdict", "repo", "pr_number",
          "commit_sha", "sha12", "reviewed_at", "source", "notes", "pr_url", "dedupe_key")
_SHA = re.compile(r"^[0-9a-f]{40}$")
_TRAILER = re.compile(r"^Reviewed-by: (?P<reviewer>.+?) (?P<model>\S+) "
                      r"(?P<at>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:[+-]\d{2}:\d{2}|Z)) "
                      r"sha=(?P<sha12>[0-9a-f]{12}) verdict=(?P<verdict>OK|FAIL)$")
_TRAILER_KEY = re.compile(r"^([A-Za-z][A-Za-z0-9-]*): .+$")
_TK = ("fixes", "closes", "refs", "change-id")


def parse_ts(s):
    """One-line ISO 8601 with UTC offset. Naive or multi-line input raises."""
    if not isinstance(s, str) or not s.strip() or "\n" in s or "\r" in s:
        raise ValueError("reviewed_at must be one-line ISO 8601 with offset")
    t = s.strip()
    dt = datetime.fromisoformat(t[:-1] + "+00:00" if t[-1:] in "Zz" else t)
    if dt.tzinfo is None:
        raise ValueError("reviewed_at needs a UTC offset: %r" % (s,))
    if dt.utcoffset().total_seconds() % 60:
        raise ValueError("reviewed_at offset must be whole minutes: %r" % (s,))
    return dt


def _pacific(dt):
    """US Pacific (post-2007 DST rules) for any aware datetime, no tzdata needed."""
    d = dt.astimezone(timezone.utc)
    f = datetime(d.year, 3, 1, tzinfo=timezone.utc)
    mar = f + timedelta(days=(6 - f.weekday()) % 7 + 7) + timedelta(hours=10)
    f = datetime(d.year, 11, 1, tzinfo=timezone.utc)
    nov = f + timedelta(days=(6 - f.weekday()) % 7) + timedelta(hours=9)
    return d.astimezone(timezone(timedelta(hours=-7 if mar <= d < nov else -8)))


def format_pacific(s):
    dt = parse_ts(s) if isinstance(s, str) else s
    return _pacific(dt).strftime("%Y-%m-%d %H:%M:%S PT")


def validate(r):
    """Return a normalized review-sig/1 record or raise ValueError."""
    if not isinstance(r, dict):
        raise ValueError("record must be a dict")
    miss = [k for k in REQ if not isinstance(r.get(k), str) or not r[k].strip()]
    if miss:
        raise ValueError("missing required field(s): " + ", ".join(miss))
    if r["verdict"] not in ("OK", "FAIL"):
        raise ValueError("invalid verdict %r, want OK or FAIL" % (r["verdict"],))
    sha = r["commit_sha"]
    if not _SHA.match(sha):
        raise ValueError("commit_sha must be 40 lowercase hex: %r" % (sha,))
    if "sha12" in r and r["sha12"] != sha[:12]:
        raise ValueError("sha12 mismatch: %r" % (r["sha12"],))
    if "schema" in r and r["schema"] != SCHEMA:
        raise ValueError("schema mismatch: %r" % (r["schema"],))
    pr = r.get("pr_number")
    if pr is not None and (isinstance(pr, bool) or not isinstance(pr, int) or pr < 1):
        raise ValueError("pr_number must be an int >= 1 or null")
    for k in ("notes", "pr_url"):
        v = r.get(k)
        if v is not None and not isinstance(v, str):
            raise ValueError("%s must be a string or null" % k)
        if isinstance(v, str) and ("\n" in v or "\r" in v):
            raise ValueError("%s must be one line" % k)
    out = {}
    for k in REQ:
        v = r[k] if k in ("verdict", "commit_sha") else r[k].strip()
        if "\n" in v or "\r" in v:
            raise ValueError("%s must be one line" % k)
        out[k] = v
    if not re.fullmatch(r"\S+", out["reviewer_model"]):
        raise ValueError("reviewer_model must be one token without whitespace")
    if out["reviewer_name"] != " ".join(out["reviewer_name"].split()):
        raise ValueError("reviewer_name must use single spaces")
    for k in ("repo", "reviewer_name", "reviewer_model"):
        if "|" in out[k]:
            raise ValueError("%s must not contain '|'" % k)
    out["reviewed_at"] = parse_ts(out["reviewed_at"]).isoformat(timespec="seconds")
    out.update(schema=SCHEMA, pr_number=pr, sha12=sha[:12], notes=r.get("notes"), pr_url=r.get("pr_url"),
               dedupe_key="%s|%s|%s|%s|%s|%s" % (out["repo"], sha[:12], out["reviewer_name"], out["reviewer_model"], out["verdict"], out["reviewed_at"]))
    return {k: out[k] for k in FIELDS}


def record(reviewer_name, reviewer_model, verdict, repo, pr_number, commit_sha,
           reviewed_at=None, source=None, notes=None, pr_url=None):
    """Build and validate one record. Pure, no I/O."""
    return validate({
        "reviewer_name": reviewer_name, "reviewer_model": reviewer_model, "verdict": verdict,
        "repo": repo, "pr_number": pr_number, "commit_sha": commit_sha,
        "reviewed_at": reviewed_at if reviewed_at is not None else datetime.now().astimezone().isoformat(timespec="seconds"),
        "source": source if source is not None else socket.gethostname(),
        "notes": notes, "pr_url": pr_url})


def _pid_alive(pid):
    if os.name == "nt":
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
        if not h:
            return ctypes.windll.kernel32.GetLastError() == 5
        ctypes.windll.kernel32.CloseHandle(h)
        return True
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _lock_expired(lock, stale):
    try:
        parts = Path(lock).read_text(encoding="utf-8", errors="replace").split()
        host = parts[0] if parts else ""
        pid = int(parts[1]) if len(parts) > 1 else 0
        if host == socket.gethostname() and pid > 0:
            return not _pid_alive(pid)
        return time.time() - os.path.getmtime(lock) > stale
    except (OSError, ValueError):
        return False


def _lock(path, timeout=2.0, stale=300.0):
    lock, end = path + ".lock", time.time() + timeout
    while True:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                st = os.stat(lock)
                if _lock_expired(lock, stale) and os.stat(lock).st_mtime_ns == st.st_mtime_ns:
                    os.unlink(lock)
            except OSError:
                pass
            if time.time() > end:
                raise RuntimeError("ledger lock held: " + lock)
            time.sleep(0.05)
            continue
        try:
            os.write(fd, ("%s %d %.3f" % (socket.gethostname(), os.getpid(), time.time())).encode())
        except OSError:
            os.close(fd)
            try:
                os.unlink(lock)
            except OSError:
                pass
            raise
        return fd, lock


def read_ledger(ledger_path=LEDGER_PATH):
    """Rows in file order; malformed lines are skipped so the queue never crashes."""
    p = Path(ledger_path)
    if not p.exists():
        return []
    rows = []
    for line in p.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        try:
            rows.append(validate(json.loads(line)))
        except (ValueError, TypeError):
            continue
    return rows


def append_ledger(rev, ledger_path=LEDGER_PATH):
    """Locked single binary append honoring dedupe_key; repairs a missing final newline."""
    rev = validate(rev)
    p = str(ledger_path)
    os.makedirs(os.path.dirname(os.path.abspath(p)), exist_ok=True)
    fd, lock = _lock(p)
    try:
        for row in read_ledger(p):
            if row["dedupe_key"] == rev["dedupe_key"]:
                return {"appended": False, "record": row}
        data = (json.dumps(rev, separators=(",", ":")) + "\n").encode("utf-8")
        if os.path.exists(p) and os.path.getsize(p) > 0:
            with open(p, "rb") as f:
                f.seek(-1, os.SEEK_END)
                if f.read(1) != b"\n":
                    data = b"\n" + data
        out = os.open(p, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o644)
        try:
            os.write(out, data)
        finally:
            os.close(out)
        return {"appended": True, "record": rev}
    finally:
        os.close(fd)
        try:
            os.unlink(lock)
        except OSError:
            pass


def trailer_line(rev):
    rev = validate(rev)
    return "Reviewed-by: %s %s %s sha=%s verdict=%s" % (
        rev["reviewer_name"], rev["reviewer_model"], rev["reviewed_at"], rev["sha12"], rev["verdict"])


def append_trailer(msg, line):
    """Append a Reviewed-by trailer to the final trailer block or a new block."""
    if not isinstance(line, str) or not _TRAILER.fullmatch(line):
        raise ValueError("not a reviewed-by trailer line: %r" % (line,))
    nl = "\r\n" if "\r\n" in msg else "\n"
    keep = msg[len(msg.rstrip("\r\n")):] if msg else ""
    body = msg.replace("\r\n", "\n").rstrip("\n")
    lines = body.split("\n") if body else []
    if line in lines:
        return msg
    if not lines:
        return line + keep
    tail = []
    for l in reversed(lines):
        if not l.strip():
            break
        tail.append(l)
    ms = [_TRAILER_KEY.match(l) for l in tail]
    ok = all(ms) and all(m.group(1).lower() in _TK or m.group(1).lower().endswith("-by") for m in ms)
    out = (body + ("\n" if ok else "\n\n") + line).replace("\n", nl)
    return out + keep


def _esc(v):
    return str(v).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("@", "@\u200b")


def pr_comment_block(rev):
    rev = validate(rev)
    out = ["### Review signature",
           "- Reviewer: %s (%s)" % (_esc(rev["reviewer_name"]), _esc(rev["reviewer_model"])),
           "- Verdict: %s" % rev["verdict"],
           "- Commit: %s (%s)" % (rev["sha12"], rev["commit_sha"]),
           "- Reviewed at: %s" % rev["reviewed_at"],
           "- Source: %s" % _esc(rev["source"]),
           "- Schema: %s" % rev["schema"]]
    if rev["pr_number"] is not None:
        out.append("- PR: #%d" % rev["pr_number"])
    if rev.get("notes"):
        out.append("- Notes: %s" % _esc(rev["notes"]))
    return "\n".join(out)


def jobs_activity_line(rev):
    r = validate(rev)
    pr = "pr=none" if r["pr_number"] is None else "pr=%s#%d" % (r["repo"], r["pr_number"])
    return "- %s PT | review signature: reviewer=%s model=%s verdict=%s sha=%s %s | owner: review_sig" % (
        format_pacific(r["reviewed_at"])[:16], r["reviewer_name"], r["reviewer_model"], r["verdict"], r["sha12"], pr)


_TIER = {"UNREVIEWED": 0, "FAIL": 1, "OK": 2}


def _sha12(c):
    return str(c.get("sha12") or str(c.get("commit_sha") or "")[:12]).lower()


def rereview_order(changes, records=None):
    """UNREVIEWED (incl stale) first, then FAIL oldest first, then OK oldest first."""
    if records is None or isinstance(records, (str, Path)):
        rows = read_ledger(records or LEDGER_PATH)
    else:
        rows = []
        for x in records:
            try:
                rows.append(validate(x))
            except (ValueError, TypeError):
                pass
    rows = [(parse_ts(r["reviewed_at"]), i, r) for i, r in enumerate(rows)]
    changes = [c for c in (changes or []) if isinstance(c, dict)]
    now, out, src = datetime.now(timezone.utc), [], {}
    for c in changes:
        repo, sha12, prn = c.get("repo"), _sha12(c), c.get("pr_number")
        match = [(ts, i, r) for ts, i, r in rows if r["sha12"] == sha12 and repo is not None and r["repo"] == repo]
        stale = bool(prn is not None and not match and repo is not None and
                     any(r["repo"] == repo and r["pr_number"] == prn for _, _, r in rows))
        row = {"rank": 0, "tier": "UNREVIEWED", "repo": repo, "pr_number": prn, "sha12": sha12,
               "title": c.get("title", ""), "status": c.get("status"), "reviewer_name": None,
               "reviewer_model": None, "verdict": None, "reviewed_at": None, "age_days": None,
               "stale": stale}
        if match:
            # Take the newest row per reviewer (by reviewed_at, ties by ledger line). Under the
            # two-review gate a FAIL from either reviewer sends the PR back, so the tier is FAIL
            # if any reviewer's newest verdict is FAIL. A corrected OK after a FAIL only clears
            # the tier for the same reviewer (DeepSeek FAIL then DeepSeek OK).
            newest_by_reviewer = {}
            for m in match:
                who = m[2]["reviewer_name"]
                if who not in newest_by_reviewer or (m[0], m[1]) > (newest_by_reviewer[who][0], newest_by_reviewer[who][1]):
                    newest_by_reviewer[who] = m
            newest = list(newest_by_reviewer.values())
            fails = [m for m in newest if m[2]["verdict"] == "FAIL"]
            if fails:
                latest = max(fails, key=lambda m: (m[0], m[1]))[2]
                row["tier"] = "FAIL"
            else:
                latest = max(newest, key=lambda m: (m[0], m[1]))[2]
                row["tier"] = "OK"
            for k in ("reviewer_name", "reviewer_model", "verdict", "reviewed_at"):
                row[k] = latest[k]
            row["age_days"] = max(0, int((now - parse_ts(latest["reviewed_at"])).total_seconds() // 86400))
        out.append(row)
        src[id(row)] = c

    def key(row):
        if row["tier"] == "UNREVIEWED":
            try:
                ca = parse_ts(src[id(row)].get("committed_at")).timestamp()
            except (ValueError, TypeError, AttributeError):
                ca = float("inf")
            return (0, 0, ca, row["sha12"], row["repo"] or "")
        return (_TIER[row["tier"]], 0, parse_ts(row["reviewed_at"]).timestamp(), row["sha12"], row["repo"] or "")

    out.sort(key=key)
    for n, row in enumerate(out, 1):
        row["rank"] = n
    return out


def _as_of(now):
    dt = parse_ts(now) if isinstance(now, str) else (now or datetime.now().astimezone())
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return _pacific(dt).isoformat(timespec="seconds") + " PT"


def _fit(v, w):
    s = str(v)
    return s if not w or len(s) <= w else s[:max(1, w - 2)] + ".."


def render_queue(ordered, now=None):
    """Fixed-column plain-text re-review queue plus derived summary counts."""
    cols = (("RANK", 5), ("TIER", 10), ("REPO", 30), ("PR", 8), ("SHA12", 13),
            ("VERDICT", 8), ("REVIEWED_AT", 26), ("REVIEWER/MODEL", 0))

    def line(vals):
        return "  ".join(_fit(v, w).ljust(w) if w else str(v) for (_, w), v in zip(cols, vals)).rstrip()

    out = ["Re-review queue (oldest signature first, unreviewed first)  as of " + _as_of(now),
           line([n for n, _ in cols])]
    cnt = {"UNREVIEWED": 0, "FAIL": 0, "OK": 0}
    for r in ordered:
        tier = r.get("tier") if r.get("tier") in cnt else "UNREVIEWED"
        cnt[tier] = cnt.get(tier, 0) + 1
        who = "-" if not r.get("reviewer_name") else "%s/%s" % (r["reviewer_name"], r["reviewer_model"])
        out.append(line([r.get("rank"), tier, r.get("repo") or "-",
                         "-" if r.get("pr_number") is None else r["pr_number"], r.get("sha12") or "",
                         r.get("verdict") or "-", r.get("reviewed_at") or "never", who]))
    out.append("Total: %d   Unreviewed: %d   Failed: %d   Signed OK: %d" % (
        len(ordered), cnt["UNREVIEWED"], cnt["FAIL"], cnt["OK"]))
    return "\n".join(out)


def _run_ok(argv, run, **kw):
    r = run(argv, capture_output=True, timeout=60, **kw)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or b"").decode("utf-8", "replace").strip() or "%s failed" % argv[0])
    return (r.stdout or b"").decode("utf-8", "replace")


def _amend(repo_dir, rec, trailer, run):
    """Add the trailer as a review marker commit on the current branch.

    Never rewrites the reviewed commit and never runs on master or detached HEAD.
    """
    if not repo_dir:
        raise ValueError("repo_dir is required for amend_trailer")

    def git(*a):
        return _run_ok(["git", "-C", repo_dir, *a], run)

    branch = git("rev-parse", "--abbrev-ref", "HEAD").strip()
    if branch in ("", "HEAD", "master", "main"):
        raise ValueError("refuse to add a review trailer on %r" % branch)
    head = git("rev-parse", "HEAD").strip()
    msg = git("log", "-1", "--format=%B")
    if trailer in msg.splitlines():
        return False
    git("merge-base", "--is-ancestor", rec["commit_sha"], "HEAD")
    chk = run(["git", "-C", repo_dir, "diff", "--cached", "--quiet"], capture_output=True, timeout=60)
    if chk.returncode != 0:
        raise ValueError("staged changes present; commit or stash them first")
    body = "review signature: sha=%s\n\n%s\n" % (rec["sha12"], trailer)
    if head == rec["commit_sha"]:
        body = "review signature for the reviewed commit\n\n%s\n" % trailer
    fd, tmp = tempfile.mkstemp(suffix=".txt")
    os.close(fd)
    try:
        Path(tmp).write_bytes(body.encode("utf-8"))
        git("commit", "--allow-empty", "-F", tmp)
    finally:
        os.unlink(tmp)
    return True


def _post_comment(rec, body, run):
    if rec["pr_number"] is None:
        raise ValueError("pr_number is required for post_comment")
    r = run(["gh", "api", "repos/%s/issues/%d/comments" % (rec["repo"], rec["pr_number"]), "--paginate", "--slurp"],
            capture_output=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError("comment pre-check failed: " + (r.stderr or b"").decode("utf-8", "replace").strip())
    try:
        data = json.loads((r.stdout or b"").decode("utf-8", "replace"))
    except ValueError as e:
        raise RuntimeError("comment pre-check unreadable: %s" % e)
    pages = data if isinstance(data, list) and data and isinstance(data[0], list) else [data]
    for page in pages:
        for c in page if isinstance(page, list) else []:
            if isinstance(c, dict) and (c.get("body") or "").strip() == body:
                return False
    fd, tmp = tempfile.mkstemp(suffix=".md")
    os.close(fd)
    try:
        Path(tmp).write_bytes(body.encode("utf-8"))
        _run_ok(["gh", "pr", "comment", str(rec["pr_number"]), "--repo", rec["repo"], "--body-file", tmp], run)
    finally:
        os.unlink(tmp)
    return True


def _append_jobs_line(path, line):
    p = Path(path)
    text = p.read_text(encoding="utf-8-sig", errors="replace") if p.exists() else ""
    if line in text.splitlines():
        return False
    nl = "\r\n" if "\r\n" in text else "\n"
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a", encoding="utf-8", newline="") as f:
        if text and not text.endswith(("\n", "\r")):
            f.write(nl)
        f.write(line + nl)
    return True


def publish_review(result, *, repo_dir=None, dry_run=True, post_comment=False,
                   amend_trailer=False, jobs_md=None, ledger_path=LEDGER_PATH, run=None):
    """Record one finished review and publish its signature.

    dry_run=True (default) writes nothing anywhere and returns the payloads.
    dry_run=False appends the ledger line and applies only the enabled options
    (amend_trailer on a non-master branch, post_comment via gh, jobs_md append).
    """
    run = run or subprocess.run
    if not isinstance(result, dict):
        raise TypeError("result must be a dict")
    who = result.get("reviewed_at") or result.get("review_time")
    rec = record(result.get("reviewer_name"), result.get("reviewer_model"), result.get("verdict"),
                 result.get("repo"), result.get("pr_number"), result.get("commit_sha"),
                 reviewed_at=who, source=result.get("source"), notes=result.get("notes"),
                 pr_url=result.get("pr_url"))
    out = {"record": rec, "ledger": {"appended": False}, "trailer": trailer_line(rec),
           "comment": pr_comment_block(rec), "jobs_line": jobs_activity_line(rec),
           "applied": False, "duplicate": False, "errors": []}
    if dry_run:
        hit = next((r for r in read_ledger(ledger_path) if r["dedupe_key"] == rec["dedupe_key"]), None)
        if hit is not None:
            out.update(record=hit, duplicate=True, trailer=trailer_line(hit),
                       comment=pr_comment_block(hit), jobs_line=jobs_activity_line(hit))
        return out
    led = append_ledger(rec, ledger_path)
    rec = led["record"]
    out.update(record=rec, ledger={"appended": led["appended"]}, duplicate=not led["appended"],
               trailer=trailer_line(rec), comment=pr_comment_block(rec), jobs_line=jobs_activity_line(rec))
    did = bool(led["appended"])
    if amend_trailer:
        try:
            did = _amend(repo_dir, rec, out["trailer"], run) or did
        except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as e:
            out["errors"].append("amend_trailer: %s" % e)
    if post_comment:
        try:
            did = _post_comment(rec, out["comment"], run) or did
        except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as e:
            out["errors"].append("post_comment: %s" % e)
    if jobs_md:
        try:
            did = _append_jobs_line(jobs_md, out["jobs_line"]) or did
        except (OSError, ValueError) as e:
            out["errors"].append("jobs_md: %s" % e)
    out["applied"] = did
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="review_sig", description="Review signature CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="record one review in the ledger")
    for opt in ("--reviewer-name", "--reviewer-model", "--verdict", "--repo", "--commit-sha"):
        a.add_argument(opt, required=True)
    a.add_argument("--pr-number", type=int)
    for opt in ("--reviewed-at", "--source", "--notes", "--pr-url"):
        a.add_argument(opt)
    a.add_argument("--ledger", required=True, help="ledger path (the live path is never a default)")
    q = sub.add_parser("queue", help="print the re-review queue")
    q.add_argument("--changes", help="JSON file: list of change objects")
    q.add_argument("--now")
    q.add_argument("--ledger", default=LEDGER_PATH)
    ns = ap.parse_args(argv)
    try:
        if ns.cmd == "add":
            rec = record(ns.reviewer_name, ns.reviewer_model, ns.verdict, ns.repo, ns.pr_number,
                         ns.commit_sha, ns.reviewed_at, ns.source, ns.notes, ns.pr_url)
            print(json.dumps(append_ledger(rec, ns.ledger), separators=(",", ":")))
            return 0
        ch = json.loads(Path(ns.changes).read_text(encoding="utf-8")) if ns.changes else []
        print(render_queue(rereview_order(ch, ns.ledger), ns.now))
        return 0
    except (ValueError, TypeError, AttributeError, OSError, RuntimeError) as e:
        print("error: %s" % (e,), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())

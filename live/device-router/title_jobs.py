r"""Title device-router job sessions without restarting worker.py (Boss 2026-12-16).
Uses the title functions embedded in C:\AI\device-router\worker.py.
  --backfill   title untitled one-shot JOB sessions from the last 24 h (router jobs + older jobs folder), then exit
  --watch      keep titling new untitled router job sessions every 15 s until the file TITLE-WATCH-STOP exists
Only sessions with source='oneshot' and no title are changed. Never touches titled sessions, Slack, cron, GUI chats.
"""
import os, re, sys, time, sqlite3, datetime

WORKER = r"C:\AI\device-router\worker.py"
HOME = r"C:\hermes\home"
LOG = r"C:\AI\device-router\title-watch.log"
STOP = r"C:\AI\device-router\TITLE-WATCH-STOP"
DBS = {"default": os.path.join(HOME, "state.db"), "hard": os.path.join(HOME, "profiles", "hard", "state.db")}

src = open(WORKER, encoding="utf-8").read()
ns = {"re": re}
exec(src[src.index("# ---- Session titles"):src.index("# ---- end session titles")].replace("log(f", "(lambda *a: None)(f"), ns)
job_title, legacy_title = ns["job_title"], ns["legacy_title"]


def log(msg):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except Exception:
        pass


def classify(c, sid, cwd):
    m = c.execute("select content from messages where session_id=? and role='user' order by id limit 1", (sid,)).fetchone()
    txt = (m[0] if m else "") or ""
    cwd = cwd or ""
    mm = re.search(r"jobs-local\\([^\\\s]+)", txt) or re.search(r"jobs-local\\([^\\]+)", cwd)
    if mm:
        return job_title(mm.group(1))
    if "--legacy" in sys.argv:
        if "guards-test" in cwd.lower():
            return ""
        if "\\jobs\\" in cwd.lower() or "\\jobs\\" in txt.lower():
            b = re.search(r"briefs\\([^\s]+?)\.(?:md|txt)", txt)
            return legacy_title(b.group(1) if b else "", cwd)
    return ""


def set_if_untitled(db, sid, base):
    c = sqlite3.connect(db, timeout=10)
    try:
        c.execute("begin immediate")
        row = c.execute("select title, source from sessions where id=?", (sid,)).fetchone()
        if not row or row[1] != "oneshot" or (row[0] or "").strip():
            c.execute("rollback")
            return ""
        title, n = base, 2
        while c.execute("select 1 from sessions where title=? and id<>?", (title, sid)).fetchone():
            title = "%s (%d)" % (base, n)
            n += 1
            if n > 300:
                c.execute("rollback")
                return ""
        c.execute("update sessions set title=?, title_source='user' where id=? and (title is null or title='') and source='oneshot'", (title, sid))
        c.execute("commit")
        return title
    except Exception:
        try:
            c.execute("rollback")
        except Exception:
            pass
        raise
    finally:
        c.close()


def one_pass(since, dry=False):
    out = {}
    for prof, db in DBS.items():
        if not os.path.exists(db):
            continue
        c = sqlite3.connect("file:" + db.replace("\\", "/") + "?mode=ro", uri=True, timeout=10)
        try:
            rows = c.execute("select id, cwd from sessions where source='oneshot' and started_at > ? and (title is null or title='') order by started_at", (since,)).fetchall()
            todo = []
            for sid, cwd in rows:
                t = classify(c, sid, cwd)
                if t:
                    todo.append((sid, t))
        finally:
            c.close()
        done = []
        for sid, t in todo:
            if dry:
                done.append((sid, t))
            else:
                try:
                    got = set_if_untitled(db, sid, t)
                    if got:
                        done.append((sid, got))
                except Exception as e:
                    log("ERR %s %s %r" % (prof, sid, e))
        out[prof] = done
    return out


if __name__ == "__main__":
    if "--backfill" in sys.argv:
        res = one_pass(time.time() - 86400, dry="--dry" in sys.argv)
        for prof, done in res.items():
            print("==", prof, "titled", len(done))
            for sid, t in done:
                print("   ", sid[:24], t)
    elif "--watch" in sys.argv:
        start = time.time() - 600
        log("watch start pid=%d" % os.getpid())
        while not os.path.exists(STOP):
            try:
                res = one_pass(start)
                for prof, done in res.items():
                    for sid, t in done:
                        log("TITLE %s %s -> %s" % (prof, sid[:24], t))
            except Exception as e:
                log("LOOP-ERR %r" % (e,))
            time.sleep(15)
        log("watch stop")

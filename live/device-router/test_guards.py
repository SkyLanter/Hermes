"""Dummy-job tests for the stuck-job guards (items 3-6). Runs in an isolated temp sandbox.
No real jobs, no Slack, no Hermes calls."""
import json, os, shutil, sys, tempfile, time
from pathlib import Path

sys.path.insert(0, r"C:\AI\device-router")
import dispatcher as dp


def setup():
    root = Path(tempfile.mkdtemp(prefix="guardtest-", dir=r"C:\hermes\home\cache\scratch"))
    base = root / "router"; shared = root / "jobs"; jobs = root / "jobs-local"; hh = root / "hermes"
    for p in (base, base / "inbox", shared / "queue", shared / "dropped", jobs, hh):
        p.mkdir(parents=True, exist_ok=True)
    dp.BASE = base; dp.SHARED = shared; dp.QUEUE = shared / "queue"; dp.DROPPED = shared / "dropped"
    dp.JOBS_LOCAL = jobs; dp.HERMES_HOME = hh; dp.STATEF = base / "dispatcher-state.json"
    dp.LOG = base / "dispatcher.log"; dp.CFGF = base / "config.json"
    dp._ACT_CACHE.clear()
    return root, base, shared, jobs, hh


def cfg():
    return {
        "devices": {"nuc": {"local": True, "ram_gate_pct": 80, "max_jobs": None}},
        "max_attempts": 2, "max_retries": 2, "stall_flag_min": 45, "stall_kill_min": 90,
        "heartbeat_s": 60, "offline_requeue_s": 90, "job_timeout_min": 240,
        "slack": {"enabled": False}, "review": {"pass_score": 8, "max_loops": 2},
    }


def mkjob(d, jid, title, state="running", **kw):
    j = {"id": jid, "title": title, "difficulty": "hard", "review": True, "notify": False,
         "state": state, "attempt": 1, "counted_attempts": 1, "retries": 0, "review_loops": 0,
         "stage": "", "game": jid.rsplit("-", 1)[-1], "history": [], "attempts": [],
         "device": "nuc", "key": jid + "__a1", "started": time.time()}
    j.update(kw)
    d.jobs[jid] = j
    jd = dp.SHARED / jid; jd.mkdir(parents=True, exist_ok=True)
    (jd / "brief.md").write_text("difficulty: hard\nmake a dummy\n", encoding="utf-8")
    return j, jd


print("== (a) prototype detection + score 7 passes with no fix loop ==")
root, base, shared, jobs, hh = setup()
d = dp.D()
c = cfg()
# queued prototype brief with no stage header -> header added automatically
q = dp.QUEUE / "proto-dummy-queued.md"
q.write_text("difficulty: hard\ntitle: Prototype Dummy\nmake a tiny concept\n", encoding="utf-8")
d.normalize_proto_briefs()
print("proto header added to queued brief:", q.read_text(encoding="utf-8").splitlines()[0])
assert q.read_text(encoding="utf-8").startswith("stage: prototype")
j, jd = mkjob(d, "20261216-proto-dummy", "Proto Dummy")
print("is_prototype (name has proto, no stage header):", d.is_prototype(j, jd))
assert d.is_prototype(j, jd)
d.apply_review(c, c["review"], j, jd, "opus", "SCORE: 7\nGreat prototype.")
st = json.loads((jd / "status.json").read_text())
print("prototype score 7 -> state:", j["state"], "review_loops:", j["review_loops"], "status.json:", st["state"])
assert j["state"] == "ready-for-qa" and j["review_loops"] == 0 and st["state"] == "ready-for-qa"
# prototype below 7 -> DROPPED.md + dropped, no loop
j2, jd2 = mkjob(d, "20261216-proto-bad", "Proto Bad")
d.apply_review(c, c["review"], j2, jd2, "opus", "SCORE: 5\nWeak.")
print("prototype score 5 -> state:", j2["state"], "DROPPED.md:", (jd2 / "DROPPED.md").exists(), "review_loops:", j2["review_loops"])
assert j2["state"] == "dropped" and (jd2 / "DROPPED.md").exists() and j2["review_loops"] == 0

print("\n== (b) stall: 50+ min no writes is flagged; writing every few minutes is untouched; live writer never killed ==")
root, base, shared, jobs, hh = setup(); d = dp.D(); c = cfg()
now = time.time()
# stalled dummy
js, jsd = mkjob(d, "20261216-stall-dummy", "Stall Dummy", started=now - 51 * 60,
                key="20261216-stall-dummy__a1")
for path in (jsd / "brief.md", jobs / "20261216-stall-dummy__a1" / "work" / "out.txt", hh / "jobs" / "games" / "out" / "20261216-stall-dummy__a1" / "game.html"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("old", encoding="utf-8")
    os.utime(path, (now - 51 * 60, now - 51 * 60))
d.reports["nuc"] = {"host": "NUC", "ram": 10, "free_gb": 100, "pending": [], "jobs": {
    js["key"]: {"state": "running", "pid": 999991, "started": js["started"], "ended": None, "exit": None,
                "last_activity": now - 51 * 60, "child_writing": False, "last_child_write": 0.0}}}
dp._ACT_CACHE.clear()
d.collect(c)
print("stall dummy 51m idle -> state:", js["state"], "stall_flagged:", js.get("stall_flagged"), "kill_count:", js.get("stall_count", 0))
assert js["state"] == "running" and js.get("stall_flagged") and not js.get("stall_count")
# writing dummy (wrote 2 min ago)
jw, jwd = mkjob(d, "20261216-writer-dummy", "Writer Dummy", started=now - 60 * 60,
                key="20261216-writer-dummy__a1")
(jwd / "brief.md").write_text("difficulty: hard\nworking\n", encoding="utf-8")
os.utime(jwd / "brief.md", (now - 120, now - 120))
d.reports["nuc"]["jobs"][jw["key"]] = {"state": "running", "pid": 999992, "started": jw["started"], "ended": None, "exit": None,
                                       "last_activity": now - 120, "child_writing": False, "last_child_write": 0.0}
dp._ACT_CACHE.clear(); d.collect(c)
print("writer dummy wrote 2m ago -> state:", jw["state"], "stall_flagged:", bool(jw.get("stall_flagged")), "kill_count:", jw.get("stall_count", 0))
assert jw["state"] == "running" and not jw.get("stall_flagged") and not jw.get("stall_count")
# live child writer, no files in monitored paths for 100m -> must not be killed/flagged
jl, jld = mkjob(d, "20261216-livewriter-dummy", "LiveWriter Dummy", started=now - 100 * 60,
                key="20261216-livewriter-dummy__a1")
(jld / "brief.md").write_text("difficulty: hard\n", encoding="utf-8"); os.utime(jld / "brief.md", (now - 100 * 60, now - 100 * 60))
d.reports["nuc"]["jobs"][jl["key"]] = {"state": "running", "pid": 999993, "started": jl["started"], "ended": None, "exit": None,
                                       "last_activity": now - 100 * 60, "child_writing": True, "last_child_write": now}
dp._ACT_CACHE.clear(); d.collect(c)
print("live child writer -> state:", jl["state"], "stall_flagged:", bool(jl.get("stall_flagged")), "kill_count:", jl.get("stall_count", 0))
assert jl["state"] == "running" and not jl.get("stall_flagged") and not jl.get("stall_count")
# 95m idle no writer -> kill/requeue
jk, jkd = mkjob(d, "20261216-kill-dummy", "Kill Dummy", started=now - 95 * 60,
                key="20261216-kill-dummy__a1")
(jkd / "brief.md").write_text("difficulty: hard\n", encoding="utf-8"); os.utime(jkd / "brief.md", (now - 95 * 60, now - 95 * 60))
d.reports["nuc"]["jobs"][jk["key"]] = {"state": "running", "pid": 999994, "started": jk["started"], "ended": None, "exit": None,
                                       "last_activity": now - 95 * 60, "child_writing": False, "last_child_write": 0.0}
dp._ACT_CACHE.clear(); d.collect(c)
print("kill dummy 95m idle -> state:", jk["state"], "stall_count:", jk.get("stall_count"), "reason:", jk.get("reason", "")[:40])
assert jk.get("stall_count") == 1 and jk["state"] in ("queued", "failed")

print("\n== (c) retry supersedes parent, only one runs; review loops do not count toward max_attempts ==")
root, base, shared, jobs, hh = setup(); d = dp.D(); c = cfg()
parent, pd = mkjob(d, "20261216-20261216-dummygame", "Dummygame", state="running", game="dummygame",
                   key="20261216-20261216-dummygame__a1")
retry, rd = mkjob(d, "20261216-20261216-dummygame-retry", "Dummygame Retry", state="queued", game="dummygame",
                  key="", attempt=0, counted_attempts=0)
retry["queued_at"] = time.time() + 1
d.reconcile_retries(c)
print("after reconcile: parent state:", parent["state"], "| retry state:", retry["state"], "| active running count:",
      sum(1 for x in d.jobs.values() if x.get("state") == "running"))
assert parent["state"] == "superseded" and retry["state"] == "queued"
# same-job retry launch supersedes old attempt in status.json
j, jd = mkjob(d, "20261216-samejob", "Samejob", state="queued", game="samejob",
              key="20261216-samejob__a1", attempt=1, counted_attempts=1)
j["attempts"] = [{"key": j["key"], "state": "running", "attempt": 1, "device": "nuc"}]
j["history"] = []
d.reports["nuc"] = {"host": "NUC", "ram": 10, "free_gb": 100, "pending": [], "jobs": {
    j["key"]: {"state": "done", "pid": 0, "last_activity": time.time()}}}
d.launch(c, j, "nuc")
sts = (dp.SHARED / j["id"] / "status.json").read_text()
print("same-job retry -> key:", j["key"], "state:", j["state"], "counted_attempts:", j["counted_attempts"],
      "| parent attempt superseded in status.json:", '"superseded"' in sts)
assert j["key"].endswith("__a2") and j["state"] == "running" and j["counted_attempts"] == 2 and '"superseded"' in sts
# review loop launch must not increment counted_attempts
jr, jrd = mkjob(d, "20261216-reviewloop", "Reviewloop", state="queued", game="reviewloop",
                key="20261216-reviewloop__a1", attempt=1, counted_attempts=1, review_loop_pending=True)
jr["history"] = []
d.reports["nuc"]["jobs"][jr["key"]] = {"state": "done", "pid": 0, "last_activity": time.time()}
d.launch(c, jr, "nuc")
print("review loop launch -> key:", jr["key"], "counted_attempts:", jr["counted_attempts"], "review_loop_pending:", jr.get("review_loop_pending"))
assert jr["key"].endswith("__a2") and jr["counted_attempts"] == 1
# review loop back to Hermes at counted_attempts already 2 still allowed (loops are not attempts)
j3, j3d = mkjob(d, "20261216-loopcheck", "Loopcheck", state="needs-review", game="loopcheck",
                key="20261216-loopcheck__a2", attempt=2, counted_attempts=2, review_loops=0)
d.apply_review(c, c["review"], j3, j3d, "opus", "SCORE: 6\nFix the HUD.")
print("review 6/10 at max attempts -> state:", j3["state"], "review_loops:", j3["review_loops"], "review_loop_pending:", j3.get("review_loop_pending"))
assert j3["state"] == "queued" and j3["review_loops"] == 1 and j3.get("review_loop_pending")

print("\nALL DUMMY GUARD TESTS PASSED")
shutil.rmtree(root, ignore_errors=True)

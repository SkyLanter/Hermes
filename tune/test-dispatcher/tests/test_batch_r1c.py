#!/usr/bin/env python
"""R1-C rework tests (Batch C defects C1-C4): big laptop result copies, laptop hermes-slave profile package,
single laptop task name, hard jobs never on the Acer.

Plain python, no test framework, no dispatcher loop, no live paths, no laptop access.
Run with the same python.exe as start-test-dispatcher.ps1:
  C:\\Users\\skyla\\AppData\\Local\\Programs\\Python\\Python314\\python.exe C:\\AI\\shared\\hermes-tuning\\repo\\tune\\test-dispatcher\\tests\\test_batch_r1c.py

C1 tests use a fake transport over a local temp "laptop" job folder; the ~400 MB test creates real ~396 MiB files
under %TEMP% and deletes them in a finally block. C2/C3 tests read the proposed-live package and repo-D E-9 scripts
and grep for the single task name.
"""
import inspect
import json
import os
import re
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
DISP_DIR = HERE.parent
REPO_TUNE = DISP_DIR.parent
REPO = REPO_TUNE.parent
REPO_D = REPO.parent / "repo-D"
sys.path.insert(0, str(DISP_DIR))
import dispatcher as D  # noqa: E402

LOGS = []
D.log = lambda m: LOGS.append(str(m))
TMP = Path(tempfile.mkdtemp(prefix="r1ctest-"))
NOHEALTH = {"all_limited": False, "unknown": False, "providers": {}, "detail": "stub"}

# Task-name probes built at runtime so this file itself never holds the bare legacy literal.
_TASK_WORD = "Device" + "RouterWorker"
TASK_NAME = "HermesMerge-" + _TASK_WORD
LEGACY_RX = re.compile(r"(?<!HermesMerge-)" + re.escape(_TASK_WORD))


# ---- C4 helpers -----------------------------------------------------------------------------------------------
def base_cfg(overflow_order=None, **kw):
    c = json.loads(json.dumps(D.DEFAULT_CFG))
    c["enabled"] = True
    c["primary"] = "nuc"
    c["nuc_first"] = True
    c["devices"] = {
        "nuc": {"local": True, "ram_gate_pct": 80, "max_jobs": 2, "ram_gb": 16},
        "scar": {"ssh": "scar", "ram_gate_pct": 85, "ram_gb": 16},
        "acer": {"ssh": "acer", "ram_gate_pct": 85, "ram_gb": 16},
    }
    c["overflow_order"] = overflow_order if overflow_order is not None else {"hard": ["scar"], "easy": ["acer", "scar"]}
    c["difficulty_map"] = {"hard": ["scar"], "easy": ["acer", "scar"]}
    c["settle_s"] = 0
    c["reserve_gb"] = 0.0
    c["provider_health_enabled"] = False
    c["peak_hold_enabled"] = False
    c.update(kw)
    return c


def st(ram=40.0, online=True, **kw):
    s = {"online": bool(online), "worker_alive": bool(online), "ram": float(ram) if online else None,
         "ram_gb": 16.0, "disabled": False, "running": 0, "pending_pct": 0.0}
    s.update(kw)
    return s


def job(difficulty="hard", jid=None, **kw):
    j = {"id": jid or ("j-" + difficulty), "title": "r1c " + difficulty, "difficulty": difficulty, "type": "coding",
         "kind": "coding", "priority": "normal", "queued_at": 0.0, "urgent": False, "avoid": {}, "history": [],
         "retries": 0, "counted_attempts": 0, "attempt": 0}
    j.update(kw)
    return j


def test_c4_hard_never_acer_routing():
    c = base_cfg()
    now = 1_800_000_000.0
    h = job("hard")
    free = {"nuc": st(40.0), "scar": st(40.0), "acer": st(40.0)}
    # NUC full, Scar free -> hard goes to Scar (normal overflow still works)
    r = D.route(c, h, {"nuc": st(83.0), "scar": st(40.0), "acer": st(40.0)}, now=now, health=NOHEALTH)
    assert r["device"] == "scar", r["line"]
    # NUC full, Scar offline, Acer free -> hard stays queued; the Acer is not even listed in the ROUTE line
    r = D.route(c, h, {"nuc": st(83.0), "scar": st(online=False), "acer": st(40.0)}, now=now, health=NOHEALTH)
    assert r["device"] is None and r["held"] and r["hold_class"] == "capacity", r
    assert "acer" not in r["line"].lower() and "acer" not in " | ".join(r["parts"]).lower(), r["line"]
    assert D.route_order(c, h, {"nuc": st(83.0), "scar": st(online=False), "acer": st(40.0)}) == ["nuc", "scar"]
    # NUC full, Scar full (90%), Acer free -> hard stays queued
    r = D.route(c, h, {"nuc": st(83.0), "scar": st(90.0), "acer": st(40.0)}, now=now, health=NOHEALTH)
    assert r["device"] is None and "acer" not in r["line"].lower(), r["line"]
    # device_check refuses the Acer for a hard job even with a free state
    okd, why, _ = D.device_check(c, h, "acer", free["acer"], now)
    assert okd is False and "forbidden" in why.lower() and "hard" in why.lower(), why
    # easy job: NUC full -> Acer first (then Scar)
    e = job("easy")
    r = D.route(c, e, {"nuc": st(83.0), "scar": st(40.0), "acer": st(40.0)}, now=now, health=NOHEALTH)
    assert r["device"] == "acer", r["line"]
    r = D.route(c, e, {"nuc": st(83.0), "scar": st(40.0), "acer": st(90.0)}, now=now, health=NOHEALTH)
    assert r["device"] == "scar", r["line"]
    r = D.route(c, e, {"nuc": st(83.0), "scar": st(40.0), "acer": st(online=False)}, now=now, health=NOHEALTH)
    assert r["device"] == "scar", r["line"]
    r = D.route(c, e, {"nuc": st(83.0), "scar": st(online=False), "acer": st(40.0)}, now=now, health=NOHEALTH)
    assert r["device"] == "acer", r["line"]
    r = D.route(c, e, {"nuc": st(83.0), "scar": st(90.0), "acer": st(40.0)}, now=now, health=NOHEALTH)
    assert r["device"] == "acer", r["line"]
    # a config that still lists acer for hard (or legacy difficulty_map does) cannot send a hard job there
    c_bad = base_cfg(overflow_order={"hard": ["acer", "scar"], "easy": ["acer", "scar"]})
    assert D.route_order(c_bad, h, {"nuc": st(83.0), "scar": st(online=False), "acer": st(40.0)}) == ["nuc", "scar"]
    r = D.route(c_bad, h, {"nuc": st(83.0), "scar": st(online=False), "acer": st(40.0)}, now=now, health=NOHEALTH)
    assert r["device"] is None and "acer" not in r["line"].lower(), r["line"]
    c_legacy = base_cfg()
    c_legacy.pop("overflow_order")
    c_legacy["difficulty_map"] = {"hard": ["scar", "acer"], "easy": ["acer", "scar"]}
    assert D.route_order(c_legacy, h, free) == ["nuc", "scar"]
    r = D.route(c_legacy, h, {"nuc": st(83.0), "scar": st(online=False), "acer": st(40.0)}, now=now, health=NOHEALTH)
    assert r["device"] is None and "acer" not in r["line"].lower(), r["line"]


def test_c4_requeue_retry_and_launch_never_acer():
    c = base_cfg()
    now = time.time()
    d = object.__new__(D.D)
    d.jobs = {}
    d.reports = {}
    d.last_launch = {}
    d.jstatus = lambda j: None
    old = (D.SHARED, D.PAUSED, D.pull_results)
    tmp = TMP / "requeue"
    tmp.mkdir(parents=True, exist_ok=True)
    D.SHARED = tmp
    D.PAUSED = tmp / "PAUSED"
    try:
        # hard job that failed on Scar for infra (infra requeue -> avoid Scar). Retry must NOT fall to the Acer.
        j = job("hard", jid="j-h")
        j.update({"state": "running", "device": "scar", "key": "k-h", "started": now - 30, "attempt": 1,
                  "counted_attempts": 1, "history": []})
        d.requeue(c, j, "infra: scp failed", cls="infra")
        assert j["state"] == "queued" and j.get("avoid", {}).get("scar", 0) > now, j
        r = D.route(c, j, {"nuc": st(85.0), "scar": st(40.0), "acer": st(40.0)}, now=now, health=NOHEALTH)
        assert r["device"] is None and r["held"], r["line"]
        assert "acer" not in r["line"].lower(), r["line"]
        # avoid expired, Scar now full, Acer free -> still queued (never Acer)
        j.pop("avoid", None)
        r = D.route(c, j, {"nuc": st(85.0), "scar": st(90.0), "acer": st(40.0)}, now=now, health=NOHEALTH)
        assert r["device"] is None and "acer" not in r["line"].lower(), r["line"]
        # laptop-to-laptop overflow: hard running on Scar, requeued while Scar goes offline -> no Acer
        j2 = job("hard", jid="j-h2")
        j2.update({"state": "running", "device": "scar", "key": "k-h2", "started": now - 10, "attempt": 1,
                   "counted_attempts": 1, "history": []})
        d.requeue(c, j2, "scar offline", cls="infra")
        r = D.route(c, j2, {"nuc": st(85.0), "scar": st(online=False), "acer": st(40.0)}, now=now, health=NOHEALTH)
        assert r["device"] is None and "acer" not in r["line"].lower(), r["line"]
        # easy job requeued from Scar after infra goes to the Acer
        je = job("easy", jid="j-e")
        je.update({"state": "running", "device": "scar", "key": "k-e", "started": now - 10, "attempt": 1,
                   "counted_attempts": 1, "history": []})
        d.requeue(c, je, "infra: ssh failed", cls="infra")
        r = D.route(c, je, {"nuc": st(85.0), "scar": st(40.0), "acer": st(40.0)}, now=now, health=NOHEALTH)
        assert r["device"] == "acer", r["line"]
        # launch() refuses a hard job on the Acer before touching any device config
        LOGS.clear()
        assert d.launch(c, job("hard", jid="j-belt"), "acer") is False
        assert any("ROUTE-FORBIDDEN" in m and "j-belt" in m for m in LOGS), LOGS
        assert job("hard", jid="j-belt").get("state") is None
        # class config: collect() requeues (never marks done) when pull_results reports an incomplete copy
        jc = job("coding", jid="j-c1")
        jc.update({"state": "running", "device": "scar", "key": "k-c1", "started": now - 20,
                   "last_progress": now, "attempt": 1, "counted_attempts": 1, "history": []})
        d.jobs = {"j-c1": jc}
        d.reports = {"scar": {"at": now, "pid": 1, "ram": 40.0, "running": 1,
                              "jobs": {"k-c1": {"state": "done", "exit": 0}}}}
        d.down_since = {}
        d2 = object.__new__(D.D)
        d2.__dict__.update(d.__dict__)
        D.pull_results = lambda name, dev, key, dest, c=None: {"ok": False, "files": 0, "bytes": 0, "retries": 2,
                                                                 "incomplete": ["build"], "skipped": [], "dirs": []}
        LOGS.clear()
        D.D.collect(d2, c)
        assert jc["state"] == "queued", jc
        assert jc.get("retry_class") == "infra", jc
        assert any(h.get("event") == "delivery-incomplete" and h.get("incomplete") == ["build"] for h in jc["history"]), jc["history"]
        assert any("DELIVERY-INCOMPLETE j-c1" in m and "NOT marked done" in m for m in LOGS), LOGS
        assert not any(m.startswith("DONE j-c1") for m in LOGS), LOGS
    finally:
        D.SHARED, D.PAUSED, D.pull_results = old


# ---- C1 fake transport (~/tmp "laptop" job folders) -------------------------------------------------------------
class FakeTransport:
    """Local stand-in for RealTransport: 'remote' is <root>/jobs-local/<key>/...; copies are real file copies."""

    def __init__(self, root, partial_tree_times=0, error_tree_times=0, cut_file=None, cut_file_times=0, cut_bytes=10,
                 manifest_fail_times=0, size_fail_times=0):
        self.root = Path(root)
        self.calls = []
        self.manifest_fail_times = manifest_fail_times
        self.size_fail_times = size_fail_times
        self.partial_tree_times = partial_tree_times
        self.error_tree_times = error_tree_times
        self.cut_file = cut_file
        self.cut_file_times = cut_file_times
        self.cut_bytes = cut_bytes

    def _p(self, rpath):
        rp = str(rpath).replace("\\", "/")
        i = rp.find("jobs-local/")
        assert i >= 0, rpath
        return self.root / rp[i:]

    def manifest(self, dev, rdir, timeout):
        self.calls.append(("manifest", rdir, timeout))
        if self.manifest_fail_times > 0:          # ssh / listing failure -> None (not "missing")
            self.manifest_fail_times -= 1
            return None
        p = self._p(rdir)
        return D._local_manifest(p) if p.is_dir() else {}

    def size(self, dev, rpath, timeout):
        self.calls.append(("size", rpath, timeout))
        if self.size_fail_times > 0:              # ssh probe failure -> -1 (same contract as RealTransport)
            self.size_fail_times -= 1
            return -1
        p = self._p(rpath)
        return p.stat().st_size if p.is_file() else None

    @staticmethod
    def _copy_contents(src, staging, limit_files=None, truncate_biggest=False):
        staging = Path(staging)
        staging.mkdir(parents=True, exist_ok=True)
        files = sorted(p for p in Path(src).rglob("*") if p.is_file())
        for i, p in enumerate(files):
            if limit_files is not None and i >= limit_files:
                break
            rel = p.relative_to(src)
            d = staging / rel
            d.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(p, d)
        if truncate_biggest:
            cand = sorted((q for q in staging.rglob("*") if q.is_file()), key=lambda q: q.stat().st_size, reverse=True)
            if cand and cand[0].stat().st_size > 200:
                data = cand[0].read_bytes()
                cand[0].write_bytes(data[:len(data) // 2])

    def copy_tree(self, dev, rdir, staging, timeout):
        self.calls.append(("copy_tree", rdir, timeout))
        src = self._p(rdir)
        staging = Path(staging)
        files = sorted(p for p in src.rglob("*") if p.is_file())
        if self.error_tree_times > 0:            # scp/ssh died (rc != 0) after a partial copy
            self.error_tree_times -= 1
            self._copy_contents(src, staging, limit_files=max(1, len(files) // 2), truncate_biggest=True)
            return False
        if self.partial_tree_times > 0:           # rc == 0 but the copy is short/mismatched (dropped stream)
            self.partial_tree_times -= 1
            self._copy_contents(src, staging, limit_files=max(1, len(files) // 2), truncate_biggest=True)
            return True
        shutil.copytree(src, staging, dirs_exist_ok=True)
        return True

    def copy_file(self, dev, rpath, dst, timeout):
        self.calls.append(("copy_file", rpath, timeout))
        src = self._p(rpath)
        dst = Path(dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        name = str(rpath).rsplit("/", 1)[-1]
        if self.cut_file == name and self.cut_file_times > 0:
            self.cut_file_times -= 1
            dst.write_bytes(src.read_bytes()[:self.cut_bytes])
            return True
        shutil.copyfile(src, dst)
        return True


def _mkjob(root, key, tree=None, files=None):
    jd = Path(root) / "jobs-local" / key
    jd.mkdir(parents=True, exist_ok=True)
    for rel, data in (tree or {}).items():
        p = jd / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, int):
            with open(p, "wb") as f:
                f.truncate(data)
        else:
            p.write_bytes(data)
    for rel, data in (files or {}).items():
        p = jd / rel
        p.write_bytes(data)
    return jd


def test_c1_transfer_timeout_math():
    assert D.CALL_TIMEOUT_MAX == 15.0
    # probes stay on the short cap; run() clamps any request to 15 s
    assert "min(float(timeout), float(CALL_TIMEOUT_MAX))" in inspect.getsource(D.run)
    t400 = D.transfer_timeout(400 * 1024 * 1024)
    assert 519.5 <= t400 <= 520.5, t400
    assert D.transfer_timeout(0) == 120.0
    assert D.transfer_timeout(10 * 1024 * 1024 * 1024) == 7200.0     # capped at 2 h
    assert D.transfer_timeout(5 * 1024 * 1024, {"transfer_base_s": 60, "transfer_min_bps": 1048576}) == 65.0
    src = inspect.getsource(D.run_transfer)
    assert "tout = max(1.0, float(timeout))" in src and "min(float(timeout)" not in src
    assert "min(tout" not in src and "min(float" not in src, "run_transfer must not be clamped to the 15 s call cap"
    # stdin must be a closed pipe, never the inherited console handle (ssh/scp PermissionError in non-interactive runs)
    assert "input=b\"\"" in src and "input=(b\"\" if inp is None else inp)" in inspect.getsource(D.run)
    src_pull = inspect.getsource(D.pull_results)
    assert "run_transfer(" not in src_pull and "tr.copy_tree(" in src_pull and "transport or RealTransport()" in src_pull
    # a real tiny command through run_transfer works with a long timeout argument
    rc, out, err = D.run_transfer(["cmd", "/c", "echo", "hi"], 30)
    assert rc == 0 and "hi" in out, (rc, out, err)


def test_c1_transport_parsing_unit():
    """Offline unit tests for the real SSH transport helpers (no laptop touched): command encoding + listing parsing."""
    import base64 as _b64
    cmdline = D._ps_command("Write-Output 'hi'")
    assert cmdline.startswith("powershell -NoProfile -NonInteractive -EncodedCommand ")
    blob = cmdline.rsplit(" ", 1)[1]
    assert _b64.b64decode(blob).decode("utf-16-le") == "Write-Output 'hi'"
    old_rt, old_ssh = D.run_transfer, D.SSH
    seen = []

    def fake(rc, out, err=""):
        def run_transfer(cmd, timeout):
            seen.append((cmd, timeout))
            return rc, out, err
        return run_transfer

    try:
        # manifest: CRLF output, banner line before the JSON, mixed separators, one-item array and bare object
        D.run_transfer = fake(0, 'some banner\r\n[{"p":"frames/f1.bin","s":4194304},{"p":"sub\\\\x y.txt","s":12}]\r\n')
        m = D._remote_manifest({"ssh": "scar"}, "C:/AI/shared/jobs-tune/jobs-local/k__a1/build", 120.0)
        assert m == {"frames/f1.bin": 4194304, "sub/x y.txt": 12}, m
        cmd, tmo = seen[-1]
        assert tmo == 120.0 and cmd[:len(D.SSH)] == D.SSH and cmd[len(D.SSH)] == "scar", cmd[:6]
        assert cmd[-1].startswith("powershell -NoProfile -NonInteractive -EncodedCommand ")
        ps = _b64.b64decode(cmd[-1].rsplit(" ", 1)[1]).decode("utf-16-le")
        assert "Get-ChildItem -LiteralPath $root -Recurse -File" in ps
        assert "C:\\AI\\shared\\jobs-tune\\jobs-local\\k__a1\\build" in ps
        assert "node_modules" in ps and ".git" in ps
        D.run_transfer = fake(0, '{"p":"only.bin","s":7}\r\n')
        assert D._remote_manifest({"ssh": "acer"}, "C:/x/build", 120.0) == {"only.bin": 7}
        D.run_transfer = fake(0, "[]\r\n")
        assert D._remote_manifest({"ssh": "acer"}, "C:/x/build", 120.0) == {}
        LOGS.clear()
        D.run_transfer = fake(255, "", "ssh: connect to host scar port 22: timed out")
        assert D._remote_manifest({"ssh": "scar"}, "C:/x/build", 120.0) is None
        assert any("DELIVERY-MANIFEST-ERR scar" in x for x in LOGS), LOGS
        D.run_transfer = fake(0, "garbage without json\r\n")
        assert D._remote_manifest({"ssh": "scar"}, "C:/x/build", 120.0) is None
        # apostrophe in the remote path is PS-escaped ('' inside single quotes)
        seen.clear()
        D.run_transfer = fake(0, "[]\r\n")
        D._remote_manifest({"ssh": "scar"}, "C:/x/it's/build", 120.0)
        ps2 = _b64.b64decode(seen[-1][0][-1].rsplit(" ", 1)[1]).decode("utf-16-le")
        assert "$root='C:\\x\\it''s\\build'" in ps2, ps2[:160]
        # file size: number / MISSING / banner+number / ssh failure
        D.run_transfer = fake(0, "12345\r\n")
        assert D._remote_file_size({"ssh": "scar"}, "C:/x/result.md", 120.0) == 12345
        D.run_transfer = fake(0, "MISSING\r\n")
        assert D._remote_file_size({"ssh": "scar"}, "C:/x/result.md", 120.0) is None
        D.run_transfer = fake(0, "banner\r\n789\r\n")
        assert D._remote_file_size({"ssh": "scar"}, "C:/x/result.md", 120.0) == 789
        LOGS.clear()
        D.run_transfer = fake(255, "", "timeout")
        assert D._remote_file_size({"ssh": "scar"}, "C:/x/result.md", 120.0) == -1
        assert any("DELIVERY-SIZE-ERR scar" in x for x in LOGS), LOGS
        assert seen[-1][1] == 120.0
    finally:
        D.run_transfer, D.SSH = old_rt, old_ssh


def test_c1_size_probe_failure_is_flagged():
    root = TMP / "sfail"
    key = "sim-sfail__a1"
    _mkjob(root, key, files={"result.md": b"R" * 77})     # file-only job: no build/upload/qa dirs
    dest = TMP / "sfaildest"
    dest.mkdir(parents=True, exist_ok=True)
    tr = FakeTransport(root, size_fail_times=1)
    LOGS.clear()
    res = D.pull_results("sim-sfail", {"ssh": "scar"}, key, dest, c={}, transport=tr)
    # the first probed file (progress.md) failed its SSH size probe -> flagged, never read as "missing";
    # the later result.md probe succeeds and is delivered, but the pull is still not ok
    assert res["ok"] is False and res["incomplete"] == ["progress.md"], res
    assert not (dest / "progress.md").exists()
    assert (dest / "result.md").stat().st_size == 77
    assert any("DELIVERY-INCOMPLETE sim-sfail__a1 progress.md: remote size probe failed" in m for m in LOGS), LOGS
    dest2 = TMP / "sfaildest2"
    dest2.mkdir(parents=True, exist_ok=True)
    LOGS.clear()
    res2 = D.pull_results("sim-sfail", {"ssh": "scar"}, key, dest2, c={}, transport=FakeTransport(root))
    assert res2["ok"] is True and res2["files"] == 1 and res2["bytes"] == 77, res2


def test_c1_large_400mb_copy_verified():
    root = TMP / "big"
    key = "sim-big__a1"
    jd = root / "jobs-local" / key
    (jd / "build" / "frames").mkdir(parents=True, exist_ok=True)
    (jd / "qa").mkdir(parents=True, exist_ok=True)
    sizes = {}
    big = jd / "build" / "game.zip"
    with open(big, "wb") as f:
        f.truncate(236 * 1024 * 1024)
    sizes["build/game.zip"] = 236 * 1024 * 1024
    for i in range(40):
        p = jd / "build" / "frames" / ("frame_%03d.bin" % i)
        with open(p, "wb") as f:
            f.truncate(4 * 1024 * 1024)
    sizes["build/frames"] = 40 * 4 * 1024 * 1024
    (jd / "build" / "node_modules").mkdir()
    (jd / "build" / "node_modules" / "junk.bin").write_bytes(b"J" * 2048)   # must be skipped, never delivered
    (jd / "qa" / "qa.txt").write_bytes(b"ok\n")
    sizes["misc"] = 3 + 1024
    (jd / "result.md").write_bytes(b"R" * 200)
    src_man = D._local_manifest(jd / "build")
    total_build = sum(src_man.values())
    assert 380 * 1024 * 1024 <= total_build <= 400 * 1024 * 1024, total_build   # ~400 MB
    assert len(src_man) == 41, len(src_man)             # game.zip + 40 frames in build/
    assert all("node_modules" not in k for k in src_man)
    dest = TMP / "bigdest" / key
    dest.mkdir(parents=True, exist_ok=True)
    tr = FakeTransport(root)
    LOGS.clear()
    t0 = time.time()
    res = D.pull_results("sim-big", {"ssh": "scar"}, key, dest, c={}, transport=tr)
    dt = time.time() - t0
    assert res["ok"] is True and res["incomplete"] == [] and res["retries"] == 0, res
    assert res["dirs"] == ["build", "qa"] and res["files"] == 43, res   # 41 build + qa.txt + result.md
    assert (dest / "qa" / "qa.txt").read_bytes() == b"ok\n"
    assert res["bytes"] == total_build + 3 + 200, (res["bytes"], total_build)
    got = D._local_manifest(dest / "build")
    assert got == src_man, "delivered build/ differs from the remote listing"
    assert (dest / "build" / "game.zip").stat().st_size == 236 * 1024 * 1024
    assert len(list((dest / "build" / "frames").glob("*.bin"))) == 40
    assert (dest / "result.md").stat().st_size == 200
    assert not (dest / "build" / "node_modules").exists(), "node_modules must not be delivered"
    assert not list(dest.glob("*.part")) and not (dest / "build.part").exists(), "staging left behind"
    tmo_build = [c[2] for c in tr.calls if c[0] == "copy_tree" and "/build" in c[1]]
    assert tmo_build and tmo_build[0] >= 500 and tmo_build[0] > D.CALL_TIMEOUT_MAX, tmo_build
    tmo_man = [c[2] for c in tr.calls if c[0] == "manifest"]
    assert tmo_man and all(t == 120.0 for t in tmo_man), tmo_man
    assert any("VERIFIED (count+bytes)" in m and "MB" in m for m in LOGS), LOGS
    assert any("result.md" in m and "VERIFIED timeout=" in m for m in LOGS), LOGS
    print("    [C1] 400 MB result: %d files %.1f MiB verified in %.1fs, build timeout=%.0fs"
          % (res["files"], res["bytes"] / 1048576.0, dt, tmo_build[0]))


def test_c1_interrupted_tree_detected_retried_and_delivered():
    root = TMP / "int"
    key = "sim-int__a1"
    _mkjob(root, key, tree={"build/a.bin": b"A" * 4000, "build/b.bin": b"B" * 3000, "build/sub/c.bin": b"C" * 2000},
           files={"progress.md": b"p", "result.md": b"r" * 300, "output.txt": b"out", "done.json": b"{}"})
    dest = TMP / "intdest"
    dest.mkdir(parents=True, exist_ok=True)
    man = D._local_manifest(Path(root) / "jobs-local" / key / "build")
    tr = FakeTransport(root, partial_tree_times=1)
    LOGS.clear()
    res = D.pull_results("sim-int", {"ssh": "scar"}, key, dest, c={}, transport=tr)
    assert res["ok"] is True and res["incomplete"] == [] and res["retries"] == 1, res
    assert D._local_manifest(dest / "build") == man, "retried copy not complete"
    assert not (dest / "build.part").exists()
    ct = [c for c in tr.calls if c[0] == "copy_tree" and c[1].endswith("/build")]
    assert len(ct) == 2, ct
    assert any("DELIVERY-INCOMPLETE sim-int__a1 build/ attempt 1/3" in m and "NOT delivered" in m for m in LOGS), LOGS
    assert any("VERIFIED (count+bytes)" in m and "attempt=2" in m for m in LOGS), LOGS


def test_c1_interrupted_tree_flagged_after_retries_never_delivered():
    root = TMP / "flag"
    key = "sim-flag__a1"
    _mkjob(root, key, tree={"build/a.bin": b"A" * 4000, "build/b.bin": b"B" * 3000, "build/sub/c.bin": b"C" * 2000},
           files={"result.md": b"r" * 300})
    dest = TMP / "flagdest"
    dest.mkdir(parents=True, exist_ok=True)
    tr = FakeTransport(root, error_tree_times=99)
    LOGS.clear()
    res = D.pull_results("sim-flag", {"ssh": "scar"}, key, dest, c={"transfer_retries": 1}, transport=tr)
    assert res["ok"] is False and res["incomplete"] == ["build"], res
    assert res["retries"] == 1, res
    ct = [c for c in tr.calls if c[0] == "copy_tree" and c[1].endswith("/build")]
    assert len(ct) == 2, ct                                    # 1 initial + 1 retry (transfer_retries=1)
    assert not (dest / "build").exists(), "partial build/ must never be delivered"
    assert not (dest / "build.part").exists(), "staging must be removed"
    assert (dest / "result.md").exists(), "independent small files may still be delivered"
    inc = [m for m in LOGS if "DELIVERY-INCOMPLETE sim-flag__a1 build/" in m]
    assert len(inc) == 2 and all("NOT delivered" in m for m in inc), LOGS


def test_c1_interrupted_single_file_retried_and_flagged():
    root = TMP / "one"
    key = "sim-one__a1"
    _mkjob(root, key, tree={"build/ok.txt": b"x" * 120}, files={"result.md": b"R" * 5000})
    # first attempt is truncated but rc=0 -> size mismatch detected -> retry copies it fully
    dest = TMP / "onedest"
    dest.mkdir(parents=True, exist_ok=True)
    tr = FakeTransport(root, cut_file="result.md", cut_file_times=1, cut_bytes=1200)
    LOGS.clear()
    res = D.pull_results("sim-one", {"ssh": "scar"}, key, dest, c={}, transport=tr)
    assert res["ok"] is True and res["retries"] == 1, res
    assert (dest / "result.md").stat().st_size == 5000
    assert not (dest / "result.md.part").exists()
    assert any("DELIVERY-INCOMPLETE sim-one__a1 result.md attempt 1/3" in m and "expected 5000 B got 1200 B" in m for m in LOGS), LOGS
    assert any("result.md <- remote 5000 B VERIFIED" in m and "attempt=2" in m for m in LOGS), LOGS
    # every attempt truncated -> flagged, never delivered
    dest2 = TMP / "onedest2"
    dest2.mkdir(parents=True, exist_ok=True)
    tr2 = FakeTransport(root, cut_file="result.md", cut_file_times=99, cut_bytes=1200)
    LOGS.clear()
    res2 = D.pull_results("sim-one", {"ssh": "scar"}, key, dest2, c={"transfer_retries": 0}, transport=tr2)
    assert res2["ok"] is False and "result.md" in res2["incomplete"], res2
    assert not (dest2 / "result.md").exists() and not (dest2 / "result.md.part").exists()


def test_c1_remote_listing_failure_is_not_treated_as_missing():
    root = TMP / "mfail"
    key = "sim-mfail__a1"
    _mkjob(root, key, tree={"build/a.bin": b"A" * 500, "build/b.bin": b"B" * 600}, files={"result.md": b"r" * 10})
    dest = TMP / "mfaildest"
    dest.mkdir(parents=True, exist_ok=True)
    tr = FakeTransport(root, manifest_fail_times=1)
    LOGS.clear()
    res = D.pull_results("sim-mfail", {"ssh": "scar"}, key, dest, c={}, transport=tr)
    assert res["ok"] is False and res["incomplete"] == ["build"], res
    assert not (dest / "build").exists(), "nothing may be delivered after a failed listing"
    assert any("DELIVERY-INCOMPLETE sim-mfail__a1 build/: remote listing failed" in m and "not treated as missing" in m for m in LOGS), LOGS
    # a missing folder ({} listing) is still just skipped, and a clean second pull delivers
    LOGS.clear()
    res2 = D.pull_results("sim-mfail", {"ssh": "scar"}, key, dest, c={}, transport=FakeTransport(root))
    assert res2["ok"] is True and "build" in res2["dirs"], res2
    res3 = D.pull_results("sim-mfail", {"ssh": "scar"}, "no-such-key", dest, c={}, transport=FakeTransport(root))
    assert res3["ok"] is True and res3["files"] == 0 and res3["incomplete"] == [], res3


def test_c1_cap_skip_is_reported():
    root = TMP / "cap"
    key = "sim-cap__a1"
    _mkjob(root, key, tree={"build/big.bin": 3 * 1024 * 1024}, files={"result.md": b"r"})
    dest = TMP / "capdest"
    dest.mkdir(parents=True, exist_ok=True)
    tr = FakeTransport(root)
    LOGS.clear()
    res = D.pull_results("sim-cap", {"ssh": "scar"}, key, dest, cap_mb=1, c={}, transport=tr)
    assert res["ok"] is True and "build" in res["skipped"], res
    assert not (dest / "build").exists() and (dest / "result.md").exists()
    assert any("DELIVERY CAP sim-cap__a1: skipped build/" in m for m in LOGS), LOGS


# ---- C2: laptop hermes-slave profile (evidence + package) -------------------------------------------------------
def test_c2_laptop_profile_package_and_docs():
    lp = REPO_TUNE / "proposed-live" / "laptop-profile"
    readme = (lp / "README.md").read_text(encoding="utf-8")
    setup = (lp / "setup-laptop-slave-profile.ps1").read_text(encoding="utf-8")
    selftest = (lp / "test-laptop-profile.ps1").read_text(encoding="utf-8")
    for f in ("README.md", "setup-laptop-slave-profile.ps1", "test-laptop-profile.ps1"):
        assert (lp / f).is_file(), f
    # evidence per laptop: profiles, sha, no hermes-slave, launch line
    assert "Read-only evidence per laptop" in readme and "2026-12-17" in readme
    assert readme.count("only `HARD`") >= 2, "per-laptop profile evidence missing"
    assert "profiles\\hermes-slave" in readme and "absent" in readme
    assert "021c3a474675" in readme and "27870" in readme
    assert '["-p", "hard"]' in readme
    assert "no `job_profile`" in readme
    assert "Decision" in readme and "hermes-slave" in readme
    # exact steps + backup + rollback documented
    for needle in ("-Apply", "-Rollback", "-RollbackStamp", "WHATIF", "SLAVE-EXISTS", "SELFTEST_ALL_PASS",
                   "laptop-slave-<stamp>", "worker_json_sha256_before"):
        assert needle in readme, needle
    # script behaviour markers (real behavior is proven by running test-laptop-profile.ps1 on the NUC)
    for needle in ("$cloneDirs", "$cloneFiles", "state.db", "job_profile", "hermes-slave",
                   "$markerName", "Get-WorkerPid", "ConvertTo-Json", "New-Backup", "ROLLBACK-OK", "SLAVE-REFUSED"):
        assert needle in setup, needle
    for need in ("apply_worker_json_no_bom", "apply_worker_json_keeps_keys", "second_apply",
                 "rollback_profile_removed", "rollback_keeps_foreign_dir", "foreign_dir_refused"):
        assert need in selftest, need
    assert "SELFTEST_ALL_PASS" in selftest
    # proposed live worker.json and slave-jobs docs reflect the decision
    wj = json.loads((REPO_TUNE / "proposed-live" / "slave-jobs" / "worker.json").read_text(encoding="utf-8"))
    assert wj["job_profile"] == "hermes-slave", wj
    sj = (REPO_TUNE / "proposed-live" / "slave-jobs" / "README.md").read_text(encoding="utf-8")
    assert "Laptops (R1-C C2" in sj and "only `HARD`" in sj and "laptop-profile" in sj
    # merge plan / routing config docs mention the C2/C4/C1 merge-time state
    mp = (REPO_TUNE / "proposed-live" / "dispatcher-merge-plan.md").read_text(encoding="utf-8")
    assert "R1-C rework additions" in mp and "setup-laptop-slave-profile.ps1" in mp and "HARD_NEVER_DEVICES" in mp
    rc = (REPO_TUNE / "proposed-live" / "03-c1-routing-config.md").read_text(encoding="utf-8")
    assert '"overflow_order": {"hard": ["scar"], "easy": ["acer", "scar"]}' in rc
    assert "HARD_NEVER_DEVICES" in rc and "transfer_min_bps" in rc
    rcj = json.loads((DISP_DIR / "config.json").read_text(encoding="utf-8-sig"))
    assert rcj.get("overflow_order", {}).get("hard") == ["scar"], rcj.get("overflow_order")


# ---- C3: one laptop task name (E-9 HermesMerge-*) ---------------------------------------------------------------
def _scan_task_name(root, exclude=()):
    bad = []
    for p in sorted(Path(root).rglob("*")):
        if not p.is_file() or "__pycache__" in p.parts or ".git" in p.parts:
            continue
        if p.suffix.lower() not in (".py", ".md", ".ps1", ".patch", ".json", ".txt", ".yaml", ".yml", ".sh"):
            continue
        if p.resolve() in {Path(x).resolve() for x in exclude}:
            continue
        try:
            txt = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        pref = "HermesMerge-" + _TASK_WORD
        comp = ["$TaskPrefix + '" + _TASK_WORD + "'", "$($TaskPrefix)" + _TASK_WORD, "$TaskPrefix" + " + '" + _TASK_WORD + "'"]
        for i, line in enumerate(txt.splitlines(), 1):
            ln = line.replace(pref, "")
            for a in comp:
                ln = ln.replace(a, "")
            if _TASK_WORD in ln and "legacy" not in line.lower():
                bad.append((str(p), i, line.strip()[:160]))
    return bad


def test_c3_single_task_name_everywhere():
    e9 = REPO_D / "merge-scripts" / "E-9-laptop-autostart"
    apply_p = e9 / "E-9-apply.ps1"
    roll_p = e9 / "E-9-rollback.ps1"
    self_p = e9 / "E-9-selftest.ps1"
    readme_e9 = e9 / "README.md"
    for p in (apply_p, roll_p, self_p, readme_e9):
        assert p.is_file(), p
    # repo tune: every bare legacy-name line must be an explicit legacy-handling line
    bad = _scan_task_name(REPO_TUNE, exclude=(HERE / "test_batch_r1c.py",))
    assert not bad, "bare legacy task name without 'legacy' in repo tune: " + repr(bad[:6])
    # repo-D merge-scripts (E-9 single-name owner)
    bad_d = _scan_task_name(REPO_D / "merge-scripts")
    assert not bad_d, "bare legacy task name without 'legacy' in repo-D merge-scripts: " + repr(bad_d[:6])
    assert not (REPO_TUNE / "proposed-live" / "laptop-runners" / "install-laptop-runner-task.ps1").exists()
    assert not (REPO_TUNE / "proposed-live" / "laptop-runners" / "uninstall-laptop-runner-task.ps1").exists()
    # the chosen name is the one E-9 registers; the legacy name only appears on legacy handling lines
    ap = apply_p.read_text(encoding="utf-8")
    assert "LegacyWorkerTaskName = 'DeviceRouterWorker'" in ap and "legacy" in ap.lower()
    assert "unregister" in ap.lower() and "already replaced by" in ap
    assert ".pre.xml" in ap
    rp = roll_p.read_text(encoding="utf-8")
    assert "legacy_worker_task" in rp and "legacy worker task" in rp and "restore" in rp.lower()
    sp = self_p.read_text(encoding="utf-8")
    assert "legacy task" in sp.lower() and "legacy worker task" in sp
    rm = readme_e9.read_text(encoding="utf-8")
    assert "Legacy task name handling" in rm and "legacy name" in rm
    # proposed-live docs: no installer of our own; single name in README/patch; restart patch defaults to it
    lr = (REPO_TUNE / "proposed-live" / "laptop-runners" / "README.md").read_text(encoding="utf-8")
    assert TASK_NAME in lr and "E-9-laptop-autostart" in lr
    assert "install-laptop-runner-task" in lr and "legacy" in lr.lower()
    patch_txt = (REPO_TUNE / "proposed-live" / "laptop-runners" / "restart-dead-worker.patch").read_text(encoding="utf-8")
    assert TASK_NAME in patch_txt, "restart patch must default to the single task name"
    assert "E-9-apply.ps1" in patch_txt
    chk = (REPO_TUNE / "proposed-live" / "laptop-runners" / "check-laptop-runners.ps1").read_text(encoding="utf-8")
    assert TASK_NAME in chk, "read-only check script must query the single task name"
    assert LEGACY_RX.search(chk) is None or all("legacy" in ln.lower() for ln in chk.splitlines() if LEGACY_RX.search(ln))
    for p in (apply_p, roll_p, self_p):
        t = p.read_text(encoding="utf-8")
        assert LEGACY_RX.search(t) is not None, "legacy handling line missing in " + p.name


TESTS = [
    ("c4_hard_never_acer_routing", test_c4_hard_never_acer_routing),
    ("c4_requeue_retry_and_launch_never_acer", test_c4_requeue_retry_and_launch_never_acer),
    ("c1_transfer_timeout_math", test_c1_transfer_timeout_math),
    ("c1_transport_parsing_unit", test_c1_transport_parsing_unit),
    ("c1_large_400mb_copy_verified", test_c1_large_400mb_copy_verified),
    ("c1_interrupted_tree_detected_retried_and_delivered", test_c1_interrupted_tree_detected_retried_and_delivered),
    ("c1_interrupted_tree_flagged_after_retries_never_delivered", test_c1_interrupted_tree_flagged_after_retries_never_delivered),
    ("c1_interrupted_single_file_retried_and_flagged", test_c1_interrupted_single_file_retried_and_flagged),
    ("c1_cap_skip_is_reported", test_c1_cap_skip_is_reported),
    ("c1_remote_listing_failure_is_not_treated_as_missing", test_c1_remote_listing_failure_is_not_treated_as_missing),
    ("c1_size_probe_failure_is_flagged", test_c1_size_probe_failure_is_flagged),
    ("c2_laptop_profile_package_and_docs", test_c2_laptop_profile_package_and_docs),
    ("c3_single_task_name_everywhere", test_c3_single_task_name_everywhere),
]


def main():
    failed = 0
    for name, fn in TESTS:
        try:
            fn()
            print("PASS - " + name)
        except Exception:
            failed += 1
            print("FAIL - " + name + ": " + traceback.format_exc(limit=3).strip().splitlines()[-1])
            traceback.print_exc(limit=2)
    print("%d/%d tests passed, %d failed" % (len(TESTS) - failed, len(TESTS), failed))
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        rc = main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(rc)

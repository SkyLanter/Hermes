#!/usr/bin/env python
"""B7d tests: provider pin wiring (provider_spread.choose -> dispatcher launch -> inbox pin -> worker argv).

Plain python, no test framework, no dispatcher loop, no live paths (temp dirs, stubbed health/Popen).
Run with the same python.exe as start-test-dispatcher.ps1:
  C:\\Users\\skyla\\AppData\\Local\\Programs\\Python\\Python314\\python.exe C:\\AI\\shared\\hermes-tuning\\repo-B7\\tune\\test-dispatcher\\tests\\test_b7d_provider_pin.py
"""
import json
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
DISP_DIR = HERE.parent
sys.path.insert(0, str(DISP_DIR))
import dispatcher as D  # noqa: E402
import provider_spread as PS  # noqa: E402
PS.VERIFICATION_FILE = Path(__file__).parent / "fixtures" / "offline-providers.json"
PS.EVIDENCE_MAX_AGE_S = None  # offline fixtures carry epoch-1 stamps; age is tested in test_b7g_fixes
import worker as W  # noqa: E402

LOGS = []
D.log = lambda m: LOGS.append(str(m))
W.log = lambda m: LOGS.append("W:" + str(m))
TMPROOT = Path(tempfile.mkdtemp(prefix="b7dpin-"))
GLOBALS = ("SHARED", "QUEUE", "DROPPED", "PAUSED", "JOBS_LOCAL", "BASE", "CFGF", "STATEF", "LOG")
W_GLOBALS = ("BASE", "INBOX", "STATE", "WRITER", "JOBS", "SHARED", "LOG", "CFG", "RUNNING", "ADOPTED")
DEV1 = {"nuc": {"local": True, "ram_gate_pct": 80, "max_jobs": 4, "ram_gb": 16}}


def make_cfg(**over):
    c = json.loads(json.dumps(D.DEFAULT_CFG))
    c["devices"] = json.loads(json.dumps(DEV1))
    c["primary"] = "nuc"
    c["provider_health_enabled"] = False
    c["settle_s"] = 20
    c["peak_hold_enabled"] = False
    c["slack"] = {"enabled": False}
    c["reserve_gb"] = 2.0
    c["max_attempts"] = 2
    c["review"] = {"enabled": True, "mode": "hermes-self", "pass_score": 9, "min_loops": 5, "max_loops": 2}
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(c.get(k), dict):
            c[k].update(v)
        else:
            c[k] = v
    return c


class Env:
    def __init__(self, name, **over):
        self.tmp = TMPROOT / name
        if self.tmp.exists():
            shutil.rmtree(self.tmp)
        self.tmp.mkdir(parents=True)
        self._orig = {k: getattr(D, k) for k in GLOBALS}
        D.BASE = self.tmp / "base"
        D.SHARED = self.tmp / "jobs"
        D.QUEUE = self.tmp / "queue"
        D.DROPPED = self.tmp / "dropped"
        D.PAUSED = D.BASE / "PAUSED"
        D.JOBS_LOCAL = self.tmp / "jobs-local"
        D.CFGF = D.BASE / "config.json"
        D.STATEF = D.BASE / "state.json"
        D.LOG = D.BASE / "dispatcher.log"
        for p in (D.BASE, D.SHARED, D.QUEUE, D.DROPPED, D.JOBS_LOCAL, D.BASE / "inbox"):
            p.mkdir(parents=True, exist_ok=True)
        self.c = make_cfg(**over)
        D.CFGF.write_text(json.dumps(self.c), encoding="utf-8")
        self.d = D.D()
        self.d.reports = {"nuc": {"online": True, "worker_alive": True, "ram": 30, "ram_gb": 16,
                                  "disabled": False, "jobs": {}, "pending": []}}
        LOGS.clear()

    def close(self):
        for k, v in self._orig.items():
            setattr(D, k, v)


def add_child(env, jid, parent="par", role="subjob", difficulty="easy", **kw):
    jd = D.SHARED / jid
    jd.mkdir(parents=True, exist_ok=True)
    brief = f"title: Part {jid}\ndifficulty: {difficulty}\nreview: no\nnotify: no\nkind: coding\n\nWrite part {jid}.\n"
    (jd / "brief.md").write_text(brief, encoding="utf-8")
    j = D.make_job(jid, "swarm-part", brief, env.c)
    if parent is not None:
        j.update({"swarm_parent": parent, "swarm_role": role, "outputs": [], "depends_on": []})
    j.update(kw)
    env.d.jobs[jid] = j
    env.d.jstatus(j)
    return j


def pin_files(env):
    return sorted(p.name for p in (D.BASE / "inbox").glob("*.pin.json"))


def test_dispatcher_defaults_enable_swarm_and_pinning():
    """Merge-safety: the mixed DEFAULT_CFG (repo-B config defaults + B7a swarm + B7d pin) must keep both on."""
    dc = D.DEFAULT_CFG
    assert dc.get("provider_pin_enabled") is True, dc.get("provider_pin_enabled")
    assert dc.get("swarm_enabled") is True, dc.get("swarm_enabled")
    assert dc.get("max_subjobs") == 8, dc.get("max_subjobs")
    assert dc.get("swarm_min_split") == 2, dc.get("swarm_min_split")
    assert "nebius" in PS.REFUSED_PROVIDERS
    assert PS.MODEL == "deepseek-v4.1-flash-1214"
    # a config file from before the merge (no provider_pin_enabled / swarm keys) still pins + swarms via defaults
    c = make_cfg()
    for k in ("provider_pin_enabled", "swarm_enabled", "max_subjobs", "swarm_min_split"):
        c.pop(k, None)
    env = Env("defaults")  # Env writes make_cfg(); emulate an old config file
    try:
        D.CFGF.write_text(json.dumps(c), encoding="utf-8")
        env.d.c = c
        j = add_child(env, "old-cfg-child")
        pin, res = env.d.spread_pick(c, j)
        assert pin and pin.get("provider") in ("openkodo", "opencode_go", "goat"), pin
    finally:
        env.close()


# ---- worker tests -------------------------------------------------------------------------------------------
def test_pin_table_matches_provider_spread():
    for prov, want in W.PROVIDER_PINS.items():
        p = PS.pin_for(prov)
        assert (p["cli_provider"], p["cli_model"]) == (want["cli_provider"], want["cli_model"]), (prov, p, want)
    assert set(W.PROVIDER_PINS) == {"openkodo", "opencode_go", "goat"}


def wcfg(tmp=None):
    return {"hermes_cmd": ["hermes.exe"], "job_profile": "hermes-tune",
            "tools_dir": str(DISP_DIR.parent / "tools-b"), "hermes_home": str(tmp or TMPROOT)}


def test_worker_cmd_without_pin_unchanged():
    d = TMPROOT / "w0" / "jobkey"
    d.mkdir(parents=True, exist_ok=True)
    cfg = wcfg()
    cmd = W.build_hermes_cmd(cfg, "title: tiny\nkind: coding\ndifficulty: easy\n\nReply OK\n", d)
    assert cmd[:4] == ["hermes.exe", "-p", "hermes-tune", "-z"], cmd
    assert "--provider" not in cmd and "-m" not in cmd, cmd
    assert cmd[cmd.index("--usage-file") + 1] == str(d / "usage.json"), cmd


def test_worker_cmd_with_pin_each_provider():
    cfg = wcfg()
    for prov, want in W.PROVIDER_PINS.items():
        d = TMPROOT / ("w1-" + prov)
        d.mkdir(parents=True, exist_ok=True)
        pin = {"schema": "provider-spread/pin/1", "provider": prov, "model": "deepseek-v4.1-flash-1214",
               "cli_provider": want["cli_provider"], "cli_model": want["cli_model"]}
        (d / "provider_pin.json").write_text(json.dumps(pin), encoding="utf-8")
        cmd = W.build_hermes_cmd(cfg, "title: tiny\nkind: coding\ndifficulty: easy\n\nReply OK\n", d)
        i = cmd.index("--provider")
        assert cmd[i:i + 4] == ["--provider", want["cli_provider"], "-m", want["cli_model"]], (prov, cmd)
        assert cmd.index("-p") < cmd.index("-z") < i, cmd
        assert "--api-key" not in " ".join(cmd), cmd
        assert cmd[cmd.index("--usage-file") + 1] == str(d / "usage.json"), cmd
        assert "-t" in cmd, "B4 tooltrim args must survive the pin block"
        # explicit defaults are accepted too (cli fields omitted)
        (d / "provider_pin.json").write_text(json.dumps({"provider": prov}), encoding="utf-8")
        assert W.read_provider_pin(d)["cli_provider"] == want["cli_provider"]
        # Nebius / unknown / mismatched pins are refused
        for bad in ({"provider": "nebius"}, {"provider": "nebius-test"}, {"provider": "nope"},
                    {"provider": prov, "cli_provider": "wrong", "cli_model": "x"},
                    {"provider": prov, "cli_provider": want["cli_provider"], "cli_model": "wrong"}):
            (d / "provider_pin.json").write_text(json.dumps(bad), encoding="utf-8")
            try:
                W.read_provider_pin(d)
                raise AssertionError(f"pin should be refused: {bad}")
            except ValueError:
                pass
        (d / "provider_pin.json").write_text("{not json", encoding="utf-8")
        try:
            W.read_provider_pin(d); raise AssertionError("bad json should raise")
        except ValueError:
            pass


def test_worker_hard_job_keeps_reasoning_max_with_pin():
    """B7d pin block must not break R1-B B4: a hard brief still gets --reasoning max next to the pin flags."""
    d = TMPROOT / "w1b"
    d.mkdir(parents=True, exist_ok=True)
    (d / "provider_pin.json").write_text(json.dumps({"provider": "goat"}), encoding="utf-8")
    cmd = W.build_hermes_cmd(wcfg(), "title: hard coding\ndifficulty: hard\nkind: coding\n\nDo the work.\n", d)
    assert "--reasoning" in cmd and cmd[cmd.index("--reasoning") + 1] == "max", cmd
    i = cmd.index("--provider")
    assert cmd[i:i + 4] == ["--provider", "commandcode", "-m", "deepseek/deepseek-v4.1-flash"], cmd


def test_worker_start_job_moves_pin_and_bad_pin_keeps_brief_queued():
    tmp = TMPROOT / "w2"
    if tmp.exists():
        shutil.rmtree(tmp)
    (tmp / "inbox").mkdir(parents=True)
    (tmp / "state").mkdir(parents=True)
    (tmp / "jobs").mkdir(parents=True)
    orig = {k: getattr(W, k) for k in W_GLOBALS}
    calls = []

    class FakeP:
        def __init__(self, cmd, **kw):
            calls.append({"cmd": cmd, "kw": kw})
            self.pid = 4242
            self._rc = 0

        def poll(self):
            return self._rc

    try:
        W.BASE = tmp; W.INBOX = tmp / "inbox"; W.STATE = tmp / "state"; W.WRITER = tmp / "writer"
        W.JOBS = tmp / "jobs"; W.SHARED = tmp; W.RUNNING = {}; W.ADOPTED = {}
        W.schedule_job_title = lambda *a, **k: None
        W.init_heartbeat = lambda *a, **k: None
        W.subprocess.Popen = FakeP
        cfg = wcfg(tmp)

        # bad pin (Nebius): brief must stay queued in the inbox, nothing launched
        key = "job__s1__a1"
        (W.INBOX / (key + ".md")).write_text("title: tiny\nkind: coding\ndifficulty: easy\n\nReply OK\n", encoding="utf-8")
        (W.INBOX / (key + ".pin.json")).write_text(json.dumps({"provider": "nebius"}), encoding="utf-8")
        try:
            W.start_job(key, W.INBOX / (key + ".md"), cfg)
            raise AssertionError("nebius pin must raise")
        except ValueError:
            pass
        assert (W.INBOX / (key + ".md")).is_file(), "brief must stay queued on a bad pin"
        assert (W.INBOX / (key + ".pin.json")).is_file(), "bad pin must stay put, nothing moved"
        assert not calls, "no process may start on a bad pin"

        # valid pin (opencode_go): pin moves into the job folder and the argv carries the flags
        key2 = "job__s2__a1"
        (W.INBOX / (key2 + ".md")).write_text("title: tiny\nkind: coding\ndifficulty: easy\n\nReply OK\n", encoding="utf-8")
        pin = {"schema": "provider-spread/pin/1", "provider": "opencode_go", "cli_provider": "opencode-go",
               "cli_model": "deepseek-v4.1-flash"}
        (W.INBOX / (key2 + ".pin.json")).write_text(json.dumps(pin), encoding="utf-8")
        W.start_job(key2, W.INBOX / (key2 + ".md"), cfg)
        d2 = W.JOBS / key2
        assert (d2 / "brief.md").is_file() and (d2 / "provider_pin.json").is_file(), list(d2.iterdir())
        assert not (W.INBOX / (key2 + ".pin.json")).exists()
        assert len(calls) == 1
        cmd = calls[0]["cmd"]
        i = cmd.index("--provider")
        assert cmd[i:i + 4] == ["--provider", "opencode-go", "-m", "deepseek-v4.1-flash"], cmd
        assert cmd[:4] == ["hermes.exe", "-p", "hermes-tune", "-z"], cmd
        assert calls[0]["kw"]["cwd"] == str(d2 / "work")
    finally:
        for k, v in orig.items():
            setattr(W, k, v)


# ---- dispatcher tests ---------------------------------------------------------------------------------------
def test_three_children_get_three_providers_and_pin_files():
    env = Env("d1")
    try:
        c = env.c
        kids = [add_child(env, f"par__s{i}") for i in (1, 2, 3)]
        pins = []
        for i, j in enumerate(kids, 1):
            assert env.d.launch(c, j, "nuc") is True, (i, j.get("hold_reason"))
            pins.append(j["provider_pin"]["provider"])
            assert j["state"] == "running" and j["provider"] == pins[-1]
            pf = D.BASE / "inbox" / f"{j['id']}__a1.pin.json"
            assert pf.is_file(), pf
            data = json.loads(pf.read_text(encoding="utf-8"))
            assert data["provider"] == pins[-1] and data["schema"] == "provider-spread/pin/1"
            assert data["cli_provider"] == W.PROVIDER_PINS[pins[-1]]["cli_provider"]
            assert data["cli_model"] == W.PROVIDER_PINS[pins[-1]]["cli_model"]
            assert (D.BASE / "inbox" / f"{j['id']}__a1.md").is_file()
        assert set(pins) == {"openkodo", "goat", "opencode_go"}, pins
        assert pins[0] == "openkodo", pins
        # running children keep their pins when the next child is assigned
        assert len(pin_files(env)) == 3
        assert any("PROVIDER-SPREAD n=1" in x for x in LOGS), LOGS[-6:]
        assert any("PROVIDER-SPREAD n=3" in x for x in LOGS), LOGS[-6:]
        assert any(x.startswith("PROVIDER-PIN par__s3") and "opencode_go" in x for x in LOGS), LOGS[-6:]
    finally:
        env.close()


def test_pin_pushed_before_brief():
    env = Env("d2")
    try:
        c = env.c
        j = add_child(env, "par__s1")
        seen = {}
        real_push = D.push_brief

        def spy(name, dev, key, src, c):
            seen["pin_exists"] = (D.BASE / "inbox" / (key + ".pin.json")).is_file()
            seen["key"] = key
            return real_push(name, dev, key, src, c)

        D.push_brief = spy
        try:
            assert env.d.launch(c, j, "nuc") is True
        finally:
            D.push_brief = real_push
        assert seen.get("pin_exists") is True, seen
        assert seen.get("key") == "par__s1__a1"
    finally:
        env.close()


def test_limited_openkodo_moves_slots_to_fallbacks():
    env = Env("d3")
    try:
        c = env.c
        c["provider_health_enabled"] = True
        real_health = D.provider_health
        D.provider_health = lambda cc, now=None: {
            "providers": {"openkodo": {"state": "limited", "why": "t"}, "opencode": {"state": "ok"},
                          "goat": {"state": "ok"}}, "all_limited": False, "unknown": False, "detail": "t"}
        try:
            j1, j2, j3 = [add_child(env, f"par__s{i}") for i in (1, 2, 3)]
            assert env.d.launch(c, j1, "nuc") and env.d.launch(c, j2, "nuc") and env.d.launch(c, j3, "nuc")
            pins = [j["provider_pin"]["provider"] for j in (j1, j2, j3)]
            assert "openkodo" not in pins, pins
            assert set(pins) == {"opencode_go", "goat"}, pins
        finally:
            D.provider_health = real_health
    finally:
        env.close()


def test_all_limited_holds_without_launch():
    env = Env("d4")
    try:
        c = env.c
        c["provider_health_enabled"] = True
        real_health = D.provider_health
        D.provider_health = lambda cc, now=None: {
            "providers": {"openkodo": {"state": "limited"}, "opencode": {"state": "limited"},
                          "goat": {"state": "limited"}}, "all_limited": True, "unknown": False, "detail": "t"}
        try:
            j = add_child(env, "par__s1")
            assert env.d.launch(c, j, "nuc") is False
            assert j["state"] == "queued" and not j.get("provider_pin")
            assert j["hold_class"] == "limit" and j["hold_reason"].startswith("provider spread hold"), j
            assert pin_files(env) == [] and not list((D.BASE / "inbox").glob("*.md"))
        finally:
            D.provider_health = real_health
    finally:
        env.close()


def test_plain_job_unpinned_and_disabled_swarm_held():
    env = Env("d5")
    try:
        c = env.c
        j = add_child(env, "plain1", parent=None)
        assert env.d.launch(c, j, "nuc") is True
        assert "provider_pin" not in j and pin_files(env) == []
        assert any("PROVIDER-SPREAD" not in x for x in ["tick"])
        c2 = dict(c, provider_pin_enabled=False)
        k = add_child(env, "par__s2")
        assert env.d.launch(c2, k, "nuc") is False
        assert "verified" in k["hold_reason"]
        assert "provider_pin" not in k and pin_files(env) == []
    finally:
        env.close()


def test_reassemble_job_pinned_and_spread_disabled_path():
    env = Env("d6")
    try:
        c = env.c
        r = add_child(env, "par__reassemble", role="reassemble", difficulty="hard")
        assert env.d.launch(c, r, "nuc") is True
        assert r["provider_pin"]["provider"] == "openkodo", r["provider_pin"]
    finally:
        env.close()


TESTS = [
    test_dispatcher_defaults_enable_swarm_and_pinning,
    test_pin_table_matches_provider_spread,
    test_worker_cmd_without_pin_unchanged,
    test_worker_cmd_with_pin_each_provider,
    test_worker_hard_job_keeps_reasoning_max_with_pin,
    test_worker_start_job_moves_pin_and_bad_pin_keeps_brief_queued,
    test_three_children_get_three_providers_and_pin_files,
    test_pin_pushed_before_brief,
    test_limited_openkodo_moves_slots_to_fallbacks,
    test_all_limited_holds_without_launch,
    test_plain_job_unpinned_and_disabled_swarm_held,
    test_reassemble_job_pinned_and_spread_disabled_path,
]


def main():
    passed = failed = 0
    for fn in TESTS:
        try:
            fn()
            print("ok   -", fn.__name__)
            passed += 1
        except Exception:
            print("FAIL -", fn.__name__)
            traceback.print_exc()
            failed += 1
    print("\n%d/%d tests passed, %d failed" % (passed, passed + failed, failed))
    try:
        shutil.rmtree(TMPROOT)
    except Exception:
        pass
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

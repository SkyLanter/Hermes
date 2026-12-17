#!/usr/bin/env python
"""B7b tests: provider_spread.choose across 1/2/3/6/10 concurrent sub-jobs.

Plain python, no test framework, no live paths (pure functions + temp logging handler).
  python C:\\AI\\shared\\hermes-tuning\\repo-B7\\tune\\test-dispatcher\\tests\\test_provider_spread.py
Exit 0 = every check passed; 1 = at least one FAIL line.
"""
import json
import logging
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
DISP_DIR = HERE.parent
sys.path.insert(0, str(DISP_DIR))
import provider_spread as PS  # noqa: E402
PS.VERIFICATION_FILE = Path(__file__).parent / "fixtures" / "offline-providers.json"
PS.EVIDENCE_MAX_AGE_S = None  # offline fixtures carry epoch-1 stamps; age is tested in test_b7g_fixes

MODEL = "deepseek-v4.1-flash-1214"
OK_ALL = {"providers": {"openkodo": {"state": "ok"}, "opencode": {"state": "ok"},
                        "goat": {"state": "ok"}}, "all_limited": False}
# Fri Dec 17 2026 12:00 PT (before the Sun Dec 20 16:00 PT switch) and after it.
NOW_BEFORE = 1797537600.0   # 2026-12-17 12:00:00 PT (UTC-8)
NOW_SWITCH = 1797811200.0   # 2026-12-20 16:00:00 PT == 2026-12-21 00:00 UTC
NOW_AFTER = NOW_SWITCH + 3600.0

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    if not cond:
        print("FAIL %s%s" % (name, (" :: " + detail) if detail else ""))


def counts_of(res):
    return {p: res["counts"][p] for p in PS.PROVIDERS}


def assert_common(res, n):
    check("n=%d assignments length" % n, len(res["assignments"]) == n, str(len(res["assignments"])))
    check("n=%d counts sum" % n, sum(res["counts"].values()) == n, str(res["counts"]))
    for a in res["assignments"]:
        check("n=%d model 1214 (%s)" % (n, a["subjob"]), a["model"] == MODEL, str(a.get("model")))
        check("n=%d provider allowed (%s)" % (n, a["subjob"]), a["provider"] in PS.PROVIDERS,
              str(a.get("provider")))
        check("n=%d no nebius in pin (%s)" % (n, a["subjob"]),
              "nebius" not in json.dumps(a).lower(), json.dumps(a))


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


def capture_log(fn):
    h = Capture()
    lg = logging.getLogger("provider_spread")
    old = lg.level
    lg.setLevel(logging.INFO)
    lg.addHandler(h)
    try:
        out = fn()
    finally:
        lg.removeHandler(h)
        lg.setLevel(old)
    return out, h.lines


def test_1_concurrent():
    res = PS.choose(["a"], OK_ALL, NOW_BEFORE)
    assert_common(res, 1)
    check("n=1 provider mix", counts_of(res) == {"openkodo": 1, "opencode_go": 0, "goat": 0},
          str(res["counts"]))
    check("n=1 single provider used", res["providers_used"] == ["openkodo"], str(res["providers_used"]))
    check("n=1 ratio 30/70", res["ratio_opencode_go"] == 0.3 and res["ratio_goat"] == 0.7,
          str((res["ratio_opencode_go"], res["ratio_goat"])))
    check("n=1 not hold", res["hold"] is False and res["held"] == [], str(res["held"]))


def test_2_concurrent():
    res = PS.choose(["a", "b"], OK_ALL, NOW_BEFORE)
    assert_common(res, 2)
    # 1 OpenKodo slot (capacity 1) + 1 remaining -> 30/70 sends it to GOAT.
    check("n=2 provider mix", counts_of(res) == {"openkodo": 1, "opencode_go": 0, "goat": 1},
          str(res["counts"]))
    check("n=2 providers in order", [a["provider"] for a in res["assignments"]] ==
          ["openkodo", "goat"], str([a["provider"] for a in res["assignments"]]))


def test_3_concurrent_all_three_used():
    res = PS.choose(["a", "b", "c"], OK_ALL, NOW_BEFORE)
    assert_common(res, 3)
    check("n=3 provider mix 1/1/1", counts_of(res) == {"openkodo": 1, "opencode_go": 1, "goat": 1},
          str(res["counts"]))
    check("n=3 all 3 subscriptions used",
          set(res["providers_used"]) == {"openkodo", "opencode_go", "goat"},
          str(res["providers_used"]))


def test_6_concurrent():
    res = PS.choose(["s%d" % i for i in range(6)], OK_ALL, NOW_BEFORE)
    assert_common(res, 6)
    # 1 OpenKodo + 5 split 30/70 -> largest remainder: 1.5/3.5 tie -> OpenCode Go 2, GOAT 3.
    check("n=6 provider mix 1/2/3", counts_of(res) == {"openkodo": 1, "opencode_go": 2, "goat": 3},
          str(res["counts"]))
    check("n=6 all 3 used", set(res["providers_used"]) == {"openkodo", "opencode_go", "goat"},
          str(res["providers_used"]))


def test_10_concurrent():
    res = PS.choose(["s%d" % i for i in range(10)], OK_ALL, NOW_BEFORE)
    assert_common(res, 10)
    # 1 OpenKodo + 9 split 30/70 -> 2.7/6.3 -> OpenCode Go 3, GOAT 6.
    check("n=10 provider mix 1/3/6",
          counts_of(res) == {"openkodo": 1, "opencode_go": 3, "goat": 6}, str(res["counts"]))
    check("n=10 all 3 used", set(res["providers_used"]) == {"openkodo", "opencode_go", "goat"},
          str(res["providers_used"]))


def test_ratio_date_switch():
    check("switch epoch is 2026-12-21 00:00 UTC (16:00 PST)", PS.switch_epoch() == NOW_SWITCH,
          str(PS.switch_epoch()))
    before = PS.choose(["s%d" % i for i in range(10)], OK_ALL, NOW_SWITCH - 1)
    at = PS.choose(["s%d" % i for i in range(10)], OK_ALL, NOW_SWITCH)
    after = PS.choose(["s%d" % i for i in range(10)], OK_ALL, NOW_AFTER)
    check("before switch ratio 30/70",
          before["ratio_opencode_go"] == 0.3 and before["ratio_goat"] == 0.7,
          str((before["ratio_opencode_go"], before["ratio_goat"])))
    check("before switch counts 1/3/6",
          counts_of(before) == {"openkodo": 1, "opencode_go": 3, "goat": 6}, str(before["counts"]))
    check("at switch ratio 50/50",
          at["ratio_opencode_go"] == 0.5 and at["ratio_goat"] == 0.5,
          str((at["ratio_opencode_go"], at["ratio_goat"])))
    # 1 OpenKodo + 9 split 50/50 -> 4.5/4.5 tie -> OpenCode Go 5, GOAT 4.
    check("at switch counts 1/5/4",
          counts_of(at) == {"openkodo": 1, "opencode_go": 5, "goat": 4}, str(at["counts"]))
    check("after switch stays 50/50",
          counts_of(after) == {"openkodo": 1, "opencode_go": 5, "goat": 4}, str(after["counts"]))
    check("ratio switch log label", "ratio=50/50" in at["line"] and "ratio=30/70" in before["line"],
          at["line"] + " | " + before["line"])


def test_limited_provider_skipped():
    # OpenKodo limited -> 3 slots split 30/70: 0.9/2.1 -> OpenCode Go 1, GOAT 2.
    h = {"providers": {"openkodo": {"state": "limited"}, "opencode": {"state": "ok"},
                       "goat": {"state": "ok"}}}
    res = PS.choose(["a", "b", "c"], h, NOW_BEFORE)
    assert_common(res, 3)
    check("openkodo limited -> no openkodo",
          counts_of(res) == {"openkodo": 0, "opencode_go": 1, "goat": 2}, str(res["counts"]))
    # GOAT limited -> 1 OpenKodo + 2 OpenCode Go.
    h = {"providers": {"openkodo": {"state": "ok"}, "opencode": {"state": "ok"},
                       "goat": {"state": "limited"}}}
    res = PS.choose(["a", "b", "c"], h, NOW_BEFORE)
    assert_common(res, 3)
    check("goat limited -> no goat",
          counts_of(res) == {"openkodo": 1, "opencode_go": 2, "goat": 0}, str(res["counts"]))
    # OpenCode Go limited -> 1 OpenKodo + 5 GOAT.
    h = {"providers": {"openkodo": {"state": "ok"}, "opencode": {"state": "limited"},
                       "goat": {"state": "ok"}}}
    res = PS.choose(["s%d" % i for i in range(6)], h, NOW_BEFORE)
    assert_common(res, 6)
    check("opencode limited -> no opencode",
          counts_of(res) == {"openkodo": 1, "opencode_go": 0, "goat": 5}, str(res["counts"]))
    # Unhealthy (flat health shape) is skipped too.
    h = {"openkodo": "unhealthy", "opencode": "ok", "goat": "ok"}
    res = PS.choose(["a", "b", "c"], h, NOW_BEFORE)
    check("unhealthy openkodo skipped",
          counts_of(res) == {"openkodo": 0, "opencode_go": 1, "goat": 2}, str(res["counts"]))


def test_all_limited_hold():
    h = {"providers": {"openkodo": {"state": "limited", "why": "router limit until x"},
                       "opencode": {"state": "limited"}, "goat": {"state": "limited"}},
         "all_limited": True}
    res, logs = capture_log(lambda: PS.choose(["a", "b", "c"], h, NOW_BEFORE))
    check("all limited hold=True", res["hold"] is True and res["mode"] == "hold", str(res["mode"]))
    check("all limited assignments empty", res["assignments"] == [], str(res["assignments"]))
    check("all limited held ids", res["held"] == ["a", "b", "c"], str(res["held"]))
    check("all limited reason", "limited" in res["reason"], res["reason"])
    check("all limited logged HOLD", any("HOLD" in ln and "PROVIDER-SPREAD" in ln for ln in logs),
          str(logs))
    # all_limited flag alone also holds
    h2 = {"providers": {"openkodo": {"state": "ok"}, "opencode": {"state": "ok"},
                        "goat": {"state": "ok"}}, "all_limited": True}
    res2 = PS.choose(["a"], h2, NOW_BEFORE)
    check("all_limited flag holds", res2["hold"] is True and res2["held"] == ["a"], str(res2["held"]))
    check("all_limited flag reason", res2["reason"] == "all providers limited", res2["reason"])


def test_nebius_refused():
    check("nebius not in PROVIDERS", "nebius" not in PS.PROVIDERS, str(PS.PROVIDERS))
    raised = False
    try:
        PS.pin_for("nebius")
    except PS.NebiusRefused as e:
        raised = "nebius" in str(e).lower()
    check("pin_for('nebius') refused", raised)
    raised = False
    try:
        PS.choose([{"id": "x", "provider": "nebius"}, "y"], OK_ALL, NOW_BEFORE)
    except PS.NebiusRefused as e:
        raised = "nebius" in str(e).lower()
    check("subjob requesting nebius refused", raised)
    raised = False
    try:
        PS.launch_args("Nebius")
    except PS.NebiusRefused:
        raised = True
    check("launch_args('Nebius') refused", raised)
    # Health saying Nebius is ok must never produce a Nebius assignment.
    h = {"providers": {"openkodo": {"state": "limited"}, "opencode": {"state": "limited"},
                       "goat": {"state": "limited"}, "nebius": {"state": "ok"}}}
    res = PS.choose(["a", "b"], h, NOW_BEFORE)
    check("nebius-only health holds instead of assigning nebius",
          res["hold"] is True and "nebius" not in json.dumps(res).lower(), res["line"])


def test_model_always_1214():
    for n in range(1, 13):
        for health in (OK_ALL, {"openkodo": "limited", "opencode": "ok", "goat": "ok"},
                       {"openkodo": "ok", "opencode": "ok", "goat": "limited"}):
            res = PS.choose(["s%d" % i for i in range(n)], health, NOW_BEFORE)
            for a in res["assignments"]:
                if a["model"] != MODEL:
                    check("model 1214 n=%d" % n, False, a["model"])
            text = json.dumps(res["assignments"]).lower()
            for bad in ("ultrafast", "-fast", "uncensored", "nebius"):
                if bad in text:
                    check("no forbidden token %s n=%d" % (bad, n), False, text[:200])
    check("model constant", PS.MODEL == MODEL, PS.MODEL)
    check("pin canonical model", all(PS.pin_for(p)["canonical_model"] == MODEL for p in PS.PROVIDERS))


def test_deterministic_and_logged():
    subs = ["a", "b", "c", "d", "e", "f"]
    r1, logs1 = capture_log(lambda: PS.choose(subs, OK_ALL, NOW_BEFORE))
    r2 = PS.choose(subs, OK_ALL, NOW_BEFORE)
    a1, a2 = dict(r1), dict(r2)
    a1.pop("line", None)
    a2.pop("line", None)
    check("deterministic same assignment", [x["provider"] for x in r1["assignments"]] ==
          [x["provider"] for x in r2["assignments"]], str(r1["assignments"]))
    check("deterministic equal dicts", a1 == a2)
    check("logged one PROVIDER-SPREAD line", len([ln for ln in logs1 if ln.startswith("PROVIDER-SPREAD")]) == 1,
          str(logs1))
    check("log line has counts", "openkodo=1" in logs1[0] and "opencode_go=2" in logs1[0] and
          "goat=3" in logs1[0], str(logs1))
    check("result carries line", r1["line"] == logs1[0], r1["line"])


def test_health_unknown_never_blocks():
    res = PS.choose(["a", "b", "c"], {"providers": {}}, NOW_BEFORE)
    check("missing health file states unknown -> still assigns",
          res["hold"] is False and sum(res["counts"].values()) == 3, str(res["counts"]))
    h = {"providers": {"openkodo": {"state": "unknown", "why": "file missing"},
                       "opencode": {"state": "ok"}, "goat": {"state": "unknown"}}}
    res = PS.choose(["a", "b", "c"], h, NOW_BEFORE)
    check("unknown states usable (dispatcher rule)",
          counts_of(res) == {"openkodo": 1, "opencode_go": 1, "goat": 1}, str(res["counts"]))
    res = PS.choose(["a", "b", "c"], None, NOW_BEFORE)
    check("health None usable", counts_of(res) == {"openkodo": 1, "opencode_go": 1, "goat": 1},
          str(res["counts"]))


def test_pin_args():
    c = PS.pin_for("openkodo")
    check("openkodo pin", c["cli_provider"] == "openkodo" and c["cli_model"] == "deepseek-v4.1-flash-1214",
          str(c))
    c = PS.pin_for("opencode_go")
    check("opencode pin", c["cli_provider"] == "opencode-go" and c["cli_model"] == "deepseek-v4.1-flash",
          str(c))
    c = PS.pin_for("goat")
    check("goat pin", c["cli_provider"] == "commandcode" and
          c["cli_model"] == "deepseek/deepseek-v4.1-flash", str(c))
    check("launch_args opencode go",
          PS.launch_args("opencode_go") == ["--provider", "opencode-go", "-m", "deepseek-v4.1-flash"],
          str(PS.launch_args("opencode_go")))
    res = PS.choose(["a", "b", "c"], OK_ALL, NOW_BEFORE)
    for a in res["assignments"]:
        args = PS.launch_args(a)
        check("launch_args assignment %s" % a["subjob"],
              args[0] == "--provider" and args[2] == "-m" and len(args) == 4, str(args))
        check("pin env key is a name not a secret %s" % a["subjob"],
              a["pin"]["api_key_env"].endswith("_API_KEY") and " " not in a["pin"]["api_key_env"],
              a["pin"]["api_key_env"])


def test_openkodo_capacity_clamped():
    # Capacity 5 with 3 concurrent: all 3 healthy subscriptions must still be used.
    res = PS.choose(["a", "b", "c"], OK_ALL, NOW_BEFORE, openkodo_capacity=5)
    check("n=3 cap5 -> all 3 used",
          counts_of(res) == {"openkodo": 1, "opencode_go": 1, "goat": 1}, str(res["counts"]))
    # Capacity 3 with 6 concurrent (cap 3 <= n-2=4): kodo 3, rest 3 -> 0.9/2.1 -> 1/2.
    res = PS.choose(["s%d" % i for i in range(6)], OK_ALL, NOW_BEFORE, openkodo_capacity=3)
    check("n=6 cap3 -> 3/1/2",
          counts_of(res) == {"openkodo": 3, "opencode_go": 1, "goat": 2}, str(res["counts"]))
    # Capacity from health dict.
    h: dict = dict(OK_ALL)
    h["openkodo_capacity"] = 2
    res = PS.choose(["s%d" % i for i in range(6)], h, NOW_BEFORE)
    check("n=6 health cap2 -> 2/1/3",
          counts_of(res) == {"openkodo": 2, "opencode_go": 1, "goat": 3}, str(res["counts"]))


def test_fixed_running_pins():
    # Already-running sub-job pinned to GOAT stays GOAT; the 2 new ones fill openkodo + opencode_go.
    res = PS.choose([{"id": "a", "provider": "goat"}, "b", "c"], OK_ALL, NOW_BEFORE)
    check("fixed pin kept",
          [a["provider"] for a in res["assignments"]] == ["goat", "openkodo", "opencode_go"],
          str([(a["subjob"], a["provider"], a["fixed"]) for a in res["assignments"]]))
    check("fixed pin flagged", res["assignments"][0]["fixed"] is True and
          res["assignments"][1]["fixed"] is False, str(res["assignments"][0]["fixed"]))
    # Only openkodo healthy: OpenKodo absorbs the rest (documented).
    h = {"providers": {"openkodo": {"state": "ok"}, "opencode": {"state": "limited"},
                       "goat": {"state": "limited"}}}
    res = PS.choose(["a", "b", "c"], h, NOW_BEFORE)
    check("only openkodo healthy -> all openkodo",
          counts_of(res) == {"openkodo": 3, "opencode_go": 0, "goat": 0}, str(res["counts"]))
    # Empty list is an empty assignment, not a hold.
    res = PS.choose([], OK_ALL, NOW_BEFORE)
    check("empty subjobs -> mode empty not hold",
          res["mode"] == "empty" and res["hold"] is False and res["assignments"] == [], str(res["mode"]))


def test_three_to_twenty_all_three_used():
    for now in (NOW_BEFORE, NOW_AFTER):
        for n in range(3, 21):
            res = PS.choose(["j%d" % i for i in range(n)], OK_ALL, now)
            if sum(res["counts"].values()) != n:
                check("n=%d sum" % n, False, str(res["counts"]))
            if set(res["providers_used"]) != {"openkodo", "opencode_go", "goat"}:
                check("n=%d all 3 used (now=%s)" % (n, now), False, str(res["counts"]))
            if res["counts"]["openkodo"] != 1:
                check("n=%d kodo 1 slot" % n, False, str(res["counts"]))
            if any(a["model"] != MODEL for a in res["assignments"]):
                check("n=%d model" % n, False, str([a["model"] for a in res["assignments"]]))


def test_custom_prefix_and_unknown_provider():
    check("custom:openkodo normalizes", PS.normalize_provider("custom:openkodo") == "openkodo")
    check("opencode-go normalizes", PS.normalize_provider("opencode-go") == "opencode_go")
    check("commandcode normalizes", PS.normalize_provider("commandcode") == "goat")
    check("unknown provider -> None", PS.normalize_provider("openai") is None)
    raised = False
    try:
        PS.choose([{"id": "a", "provider": "openai"}], OK_ALL, NOW_BEFORE)
    except ValueError as e:
        raised = "unknown provider" in str(e)
    check("subjob unknown provider raises ValueError", raised)
    raised = False
    try:
        PS.pin_for("openai")
    except ValueError:
        raised = True
    check("pin_for unknown provider raises ValueError", raised)


def test_dispatcher_health_shape():
    # Exact shape dispatcher.provider_health(c, now) returns: providers{name:{state,why}}, all_limited, unknown.
    h = {"providers": {"openkodo": {"state": "unknown", "why": "file missing"},
                       "opencode": {"state": "limited", "why": "weekly 101%"},
                       "goat": {"state": "ok", "why": ""}},
         "all_limited": False, "unknown": True}
    res = PS.choose(["s%d" % i for i in range(4)], h, NOW_BEFORE)
    check("dispatcher shape: unknown usable, limited skipped",
          counts_of(res) == {"openkodo": 1, "opencode_go": 0, "goat": 3}, str(res["counts"]))
    h2 = {"providers": {"openkodo": {"state": "limited", "why": "d7 100%"},
                        "opencode": {"state": "ok", "why": ""},
                        "goat": {"state": "ok", "why": ""}},
          "all_limited": False, "unknown": False}
    res2 = PS.choose(["s%d" % i for i in range(4)], h2, NOW_BEFORE)
    # 4 slots split 30/70 without OpenKodo: 1.2/2.8 -> 1/3.
    check("dispatcher shape: openkodo limited -> 1/3",
          counts_of(res2) == {"openkodo": 0, "opencode_go": 1, "goat": 3}, str(res2["counts"]))


def test_b7z_failover_api():
    """B7z: avoid + classify_provider_error + failover (switch/hold/none), no retry use, no Nebius."""
    h = {"providers": {"openkodo": {"state": "ok"}, "opencode": {"state": "ok"}, "goat": {"state": "ok"}}}
    check("b7z avoid excludes provider", PS.choose(["a"], h, NOW_BEFORE, avoid=["openkodo"])["assignments"][0]["provider"] != "openkodo")
    res = PS.failover("goat", "HTTP 429 rate limit exceeded", subjob="s2", health=h, now=NOW_BEFORE)
    check("b7z failover goat->other on limit", res["action"] == "switch" and res["provider"] in ("openkodo", "opencode_go"), str(res["provider"]))
    check("b7z failover requeue not counted", res["requeue"] == {"cls": "limit", "counts_attempt": False, "retries_used": 0, "parent_failed": False}, str(res["requeue"]))
    check("b7z failover pin has failover_from", res["pin"].get("failover_from") == "goat" and res["pin"].get("provider") == res["provider"], str(res["pin"]))
    hl = {"providers": {"openkodo": {"state": "limited"}, "opencode": {"state": "limited"}, "goat": {"state": "ok"}}}
    hold = PS.failover("goat", "quota exceeded", subjob="s2", health=hl, now=NOW_BEFORE)
    check("b7z failover hold when no other provider", hold["action"] == "hold" and hold["hold"] is True and hold["held"] == ["s2"], str(hold["action"]))
    none = PS.failover("goat", "GATE FAIL: self_score 3 < 9; loops 1 < 5", subjob="s2", health=h, now=NOW_BEFORE)
    check("b7z failover ignores quality failure", none["action"] == "none" and none["requeue"]["cls"] is None, str(none["action"]))
    refused = False
    try:
        PS.failover("nebius", "429", subjob="s2", health=h, now=NOW_BEFORE)
    except PS.NebiusRefused:
        refused = True
    check("b7z failover refuses nebius", refused)


def test_revision_evidence():
    import tempfile
    from unittest.mock import patch
    with tempfile.TemporaryDirectory() as tmp:
        evidence = Path(tmp) / "records.json"
        records = json.loads(PS.VERIFICATION_FILE.read_text())
        with patch.object(PS, "VERIFICATION_FILE", evidence), patch.object(PS.logger, "warning") as warn:
            assert PS.choose(["job"])["hold"] and warn.called
            records[PS.GOAT]["resolved_model"] = "unversioned"
            records[PS.OPENCODE_GO].pop("verified_at")
            evidence.write_text(json.dumps(records))
            result = PS.choose(["a", "b", "c"])
            assert result["providers_used"] == [PS.OPENKODO]
            assert PS.failover(PS.OPENKODO, "429 rate limit")["hold"]


TESTS = [
    test_revision_evidence,
    test_1_concurrent,
    test_2_concurrent,
    test_3_concurrent_all_three_used,
    test_6_concurrent,
    test_10_concurrent,
    test_ratio_date_switch,
    test_limited_provider_skipped,
    test_all_limited_hold,
    test_nebius_refused,
    test_model_always_1214,
    test_deterministic_and_logged,
    test_health_unknown_never_blocks,
    test_pin_args,
    test_openkodo_capacity_clamped,
    test_fixed_running_pins,
    test_three_to_twenty_all_three_used,
    test_custom_prefix_and_unknown_provider,
    test_dispatcher_health_shape,
    test_b7z_failover_api,
]


def main():
    failed = 0
    for fn in TESTS:
        try:
            fn()
        except Exception:
            failed += 1
            print("FAIL %s raised:" % fn.__name__)
            traceback.print_exc()
    bad = [r for r in RESULTS if not r[1]]
    print("checks: %d passed, %d failed, %d tests" % (len(RESULTS) - len(bad), len(bad), len(TESTS)))
    if bad or failed:
        print("PROVIDER-SPREAD TESTS FAIL")
        return 1
    print("PROVIDER-SPREAD TESTS PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())

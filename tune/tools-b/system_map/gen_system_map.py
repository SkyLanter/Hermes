#!/usr/bin/env python3
"""gen_system_map.py - build the generated FACTS block for the system-map skill.

Usage:
    python gen_system_map.py            # rewrite the FACTS block in repo-B + repo vault copy
    python gen_system_map.py --check    # exit 1 if repo or deployed copies are stale
    python gen_system_map.py --print    # print the FACTS block only

Reads the REAL configs read-only and never prints secrets: key names/env-var names
only, no values. Writes:
    tune\\skills\\system-map\\SKILL.md                     (between FACTS markers)
    tune\\vault-test\\06-SYSTEM\\SYSTEM-MAP.md             (full copy of SKILL.md)
"--check" also compares the two deployed copies:
    C:\\hermes\\home\\profiles\\hermes-tune\\skills\\tuning\\system-map\\SKILL.md
    C:\\Users\\skyla\\Documents\\HermesVault\\99-TUNE-TEST\\06-SYSTEM\\SYSTEM-MAP.md
Output is deterministic: no clock timestamps, volatile runtime values skipped.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import yaml

BEGIN = "<!-- FACTS:BEGIN -->"
END = "<!-- FACTS:END -->"
GENERATED_LINE = ("generated: by tools-b/system_map/gen_system_map.py from the live configs "
                  "(read-only, key names only, no secrets) - do not edit this block by hand")

ROOT = Path(__file__).resolve().parents[2]          # ...\\repo-B\\tune
SKILL_REPO = ROOT / "skills" / "system-map" / "SKILL.md"
VAULT_REPO = ROOT / "vault-test" / "06-SYSTEM" / "SYSTEM-MAP.md"
SKILL_DEPLOYED = Path(r"C:\hermes\home\profiles\hermes-tune\skills\tuning\system-map\SKILL.md")
VAULT_DEPLOYED = Path(r"C:\Users\skyla\Documents\HermesVault\99-TUNE-TEST\06-SYSTEM\SYSTEM-MAP.md")

PROFILES = [
    ("default", Path(r"C:\hermes\home\config.yaml")),
    ("hermes-slave", Path(r"C:\hermes\home\profiles\hermes-slave\config.yaml")),
    ("hermes-tune", Path(r"C:\hermes\home\profiles\hermes-tune\config.yaml")),
]
ROUTER = Path(r"C:\hermes\home\plugins\refusal-router\router.yaml")
LIVE_DISPATCH = Path(r"C:\AI\device-router\config.json")
TEST_DISPATCH = Path(r"C:\AI\shared\hermes-tuning\test-dispatcher\config.json")
STATUS = Path(r"C:\AI\shared\jobs-tune\device-router-status.json")

# What the hand-written rules say the live setup must be. Any mismatch is DRIFT.
EXPECT_CHAIN = ["openkodo", "opencode_go", "commandcode"]
EXPECT_MODEL = "deepseek-v4.1-flash-1214"
EXPECT_PROVIDER = "custom:openkodo"
EXPECT_VISION_FALLBACKS = ["opencode-go", "commandcode"]
EXPECT_PORTS = {"default": 9120, "hermes-slave": 9121, "hermes-tune": 9122}


def _load_yaml(path: Path):
    if not path.is_file():
        return None
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:
        return None


def _load_json(path: Path):
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return None


def _s(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return "none"
    return str(v)


def _safe_url(u):
    """Strip any userinfo/query from a URL; keep scheme://host[:port][/path]."""
    if not isinstance(u, str):
        return ""
    u = re.sub(r"//[^/@]+@", "//", u)
    return u.split("?", 1)[0]


def read_configs():
    """Collect only the whitelisted, non-secret fields from every source."""
    data = {"profiles": {}, "router": {}, "live": {}, "test": {}, "status": {}, "drift": []}
    for name, path in PROFILES:
        y = _load_yaml(path)
        if y is None:
            data["drift"].append(f"profile config missing or unreadable: {name} ({path})")
            continue
        model = y.get("model") or {}
        aux = y.get("auxiliary") or {}
        vision = aux.get("vision") or {}
        webapp = y.get("webapp") or {}
        gw = y.get("gateway") or {}
        vfb = []
        for c in (vision.get("fallback_chain") or []):
            if isinstance(c, dict):
                vfb.append(f"{c.get('provider', '?')}/{c.get('model', '?')}")
        providers = {}
        for pname, pv in (y.get("providers") or {}).items():
            if isinstance(pv, dict):
                providers[pname] = {
                    "base_url": _safe_url(pv.get("base_url", "")),
                    "models": sorted((pv.get("models") or {}).keys()),
                    "key_env_named": bool(pv.get("key_env") or pv.get("api_key_env")),
                }
        extra_providers = sorted(p.get("name", "?") for p in (y.get("custom_providers") or [])
                                 if isinstance(p, dict))
        public_url = _safe_url(webapp.get("public_url", ""))
        port = webapp.get("port")
        if port is None and public_url.count(":") >= 2:
            tail = public_url.rsplit(":", 1)[1].split("/")[0]
            if tail.isdigit():
                port = int(tail)
        data["profiles"][name] = {
            "path": str(path),
            "model_provider": model.get("provider", ""),
            "model_default": model.get("default", ""),
            "vision_provider": vision.get("provider", ""),
            "vision_model": vision.get("model", ""),
            "vision_base_url": _safe_url(vision.get("base_url", "")),
            "vision_fallbacks": vfb,
            "webapp_enabled": webapp.get("enabled"),
            "webapp_host": webapp.get("host", ""),
            "webapp_port": port,
            "webapp_url": public_url,
            "multiplex_profiles": gw.get("multiplex_profiles"),
            "standalone": gw.get("standalone"),
            "providers": providers,
            "custom_providers": extra_providers,
        }

    r = _load_yaml(ROUTER)
    if r is None:
        data["drift"].append(f"router config missing or unreadable: {ROUTER}")
        r = {}
    data["router"] = {
        "path": str(ROUTER),
        "enabled": bool(r.get("enabled")),
        "chain": [str(x) for x in (r.get("chain") or [])],
        "rotation_mode": r.get("rotation_mode", ""),
        "all_limited_wait_s": r.get("all_limited_wait_s"),
        "split_mode": r.get("split_mode", ""),
        "split_ratio_goat": r.get("split_ratio_goat"),
        "fallback_keys": sorted((r.get("fallback") or {}).keys()) if isinstance(r.get("fallback"), dict) else [],
        "trigger_models": [str(t.get("model")) for t in (r.get("trigger_models") or []) if isinstance(t, dict)],
        "providers": sorted((r.get("providers") or {}).keys()),
    }

    for key, path in (("live", LIVE_DISPATCH), ("test", TEST_DISPATCH)):
        c = _load_json(path)
        if c is None:
            data["drift"].append(f"dispatcher config missing or unreadable: {key} ({path})")
            continue
        devs = {}
        for dn, dv in (c.get("devices") or {}).items():
            if isinstance(dv, dict):
                devs[dn] = {"ram_gate_pct": dv.get("ram_gate_pct"), "max_jobs": dv.get("max_jobs"),
                            "local": bool(dv.get("local")), "ssh": dv.get("ssh") or ""}
        dm = c.get("difficulty_map") or {}
        rv = c.get("review") or {}
        sl = c.get("slack") or {}
        data[key] = {
            "path": str(path),
            "enabled": bool(c.get("enabled")),
            "primary": c.get("primary", ""),
            "devices": devs,
            "difficulty_map": {k: list(v) for k, v in dm.items()},
            "max_retries": c.get("max_retries"),
            "job_timeout_min": c.get("job_timeout_min"),
            "review": {"enabled": bool(rv.get("enabled")), "pass_score": rv.get("pass_score"),
                       "min_loops": rv.get("min_loops"), "max_loops": rv.get("max_loops"),
                       "mode": rv.get("mode", "")},
            "slack_enabled": bool(sl.get("enabled")),
            "slack_target": sl.get("target", "") if sl.get("enabled") else "",
        }

    st = _load_json(STATUS)
    if st is None:
        data["drift"].append(f"device-router-status missing or unreadable: {STATUS}")
        st = {}
    # only stable fields: the live snapshot (at/devices/queued) changes every poll
    data["status"] = {"path": str(STATUS), "enabled": bool(st.get("enabled")),
                      "volatile_fields": sorted(k for k in st.keys() if k not in ("enabled",))}

    check_drift(data)
    return data


def check_drift(d: dict) -> None:
    drift = d["drift"]
    r = d["router"]
    if r:
        if not r["enabled"]:
            drift.append("router enabled is not true")
        if r["chain"] != EXPECT_CHAIN:
            drift.append(f"router chain is {r['chain']}, rules say {EXPECT_CHAIN}")
        if r["rotation_mode"] != "off":
            drift.append(f"router rotation_mode={r['rotation_mode']}, rules say off (OpenKodo always first)")
        if r["all_limited_wait_s"] != 120:
            drift.append(f"router all_limited_wait_s={r['all_limited_wait_s']}, rules say 120")
        if r["split_mode"] != "session_hash":
            drift.append(f"router split_mode={r['split_mode']}, rules say session_hash")
        if r["split_ratio_goat"] != 0.7:
            drift.append(f"router split_ratio_goat={r['split_ratio_goat']}, rules say 0.7 (30/70 until Sun Dec 20 4 PM PT)")
        if r["fallback_keys"]:
            drift.append(f"router fallback is not empty (keys {r['fallback_keys']})")
        for tm in EXPECT_CHAIN:
            if tm not in r["providers"] and tm != "opencode_go":
                drift.append(f"router chain provider {tm} has no providers block")
        for extra in r["providers"]:
            if extra not in EXPECT_CHAIN:
                drift.append(f"router has an extra provider block: {extra}")
    for name, p in d["profiles"].items():
        if p["model_provider"] != EXPECT_PROVIDER or p["model_default"] != EXPECT_MODEL:
            drift.append(f"profile {name} main model is {p['model_provider']}/{p['model_default']}, rules say {EXPECT_PROVIDER}/{EXPECT_MODEL}")
        if p["vision_model"] != EXPECT_MODEL:
            drift.append(f"profile {name} vision model is {p['vision_provider']}/{p['vision_model']}, rules say {EXPECT_MODEL}")
        if p["vision_fallbacks"] != [f"{a}/{b}" for a, b in zip(EXPECT_VISION_FALLBACKS, [
                "deepseek-v4.1-flash", "deepseek/deepseek-v4.1-flash"])]:
            drift.append(f"profile {name} vision fallbacks are {p['vision_fallbacks']}, rules say opencode-go then commandcode")
        if p["webapp_port"] != EXPECT_PORTS.get(name):
            drift.append(f"profile {name} webapp port is {p['webapp_port']}, rules say {EXPECT_PORTS.get(name)}")
        if p["webapp_host"] != "100.87.220.115":
            drift.append(f"profile {name} webapp host is {p['webapp_host']}, rules say 100.87.220.115")
    live = d["live"]
    if live:
        if live["primary"] != "nuc":
            drift.append(f"live dispatcher primary={live['primary']}, rules say nuc")
        gates = {k: v["ram_gate_pct"] for k, v in live["devices"].items()}
        if gates.get("nuc") != 80 or gates.get("scar") != 85 or gates.get("acer") != 85:
            drift.append(f"live dispatcher RAM gates are {gates}, rules say nuc 80, scar 85, acer 85")
        if (live["difficulty_map"].get("hard") or [None])[0] != "scar":
            drift.append(f"live dispatcher hard overflow is {live['difficulty_map'].get('hard')}, rules say Scar first")
        if (live["difficulty_map"].get("easy") or [None])[0] != "acer":
            drift.append(f"live dispatcher easy overflow is {live['difficulty_map'].get('easy')}, rules say Acer first")
        if live["review"]["pass_score"] != 9 or live["review"]["min_loops"] != 5:
            drift.append(f"live dispatcher review is pass {live['review']['pass_score']} after {live['review']['min_loops']} loops, rules say 9 after 5")
    test = d["test"]
    if test:
        if test["primary"] != "nuc" or list(test["devices"].keys()) != ["nuc"]:
            drift.append(f"test dispatcher is {test['primary']}/{list(test['devices'].keys())}, rules say nuc only")


def facts_lines(d: dict) -> list[str]:
    out = [GENERATED_LINE, ""]
    out.append("profiles (model / vision / webapp):")
    for name, p in d["profiles"].items():
        fb = ", ".join(p["vision_fallbacks"]) or "none"
        out.append(f"  {name}: main={p['model_provider']}/{p['model_default']}; "
                   f"vision={p['vision_provider']}/{p['vision_model']} (fallbacks: {fb}); "
                   f"webapp={p['webapp_url']} (host {p['webapp_host']}, port {_s(p['webapp_port'])}); "
                   f"providers={', '.join(sorted(p['providers'].keys()))}; custom_providers={', '.join(p['custom_providers']) or 'none'}")
    r = d["router"]
    out.append("router (refusal-router, live):")
    out.append(f"  enabled={_s(r['enabled'])}; chain={','.join(r['chain'])}; rotation_mode={_s(r['rotation_mode'])}; "
               f"all_limited_wait_s={_s(r['all_limited_wait_s'])}; split_mode={_s(r['split_mode'])}; "
               f"split_ratio_goat={_s(r['split_ratio_goat'])}; fallback={','.join(r['fallback_keys']) or 'empty'}; "
               f"trigger_models={','.join(r['trigger_models'])}; provider_blocks={','.join(r['providers'])}")
    for key, label in (("live", "live-dispatcher"), ("test", "test-dispatcher")):
        c = d[key]
        devs = "; ".join(
            f"{dn}(ram<{_s(dv['ram_gate_pct'])}, max_jobs={_s(dv['max_jobs']) if dv['max_jobs'] is not None else 'unlimited'})"
            for dn, dv in c["devices"].items())
        dm = "; ".join(f"{k}={'>'.join(v)}" for k, v in c["difficulty_map"].items())
        rv = c["review"]
        out.append(f"{label}:")
        out.append(f"  enabled={_s(c['enabled'])}; primary={c['primary']}; devices: {devs}; difficulty_map: {dm}; "
                   f"max_retries={_s(c['max_retries'])}; job_timeout_min={_s(c['job_timeout_min'])}; "
                   f"review: enabled={_s(rv['enabled'])}, pass_score={_s(rv['pass_score'])}, min_loops={_s(rv['min_loops'])}, "
                   f"max_loops={_s(rv['max_loops'])}, mode={rv['mode']}; "
                   f"slack={_s(c['slack_enabled'])}{(' target=' + c['slack_target']) if c['slack_target'] else ''}")
    out.append("device-router status JSON (test queue): enabled=" + _s(d["status"]["enabled"])
               + " (volatile snapshot fields not copied, so this block stays deterministic)")
    out.append("")
    out.append("DRIFT: " + ("none (generated facts match the hand-written rules)" if not d["drift"]
                            else f"{len(d['drift'])} item(s) - see run output"))
    return out


def render_facts(d: dict) -> str:
    return "\n".join([BEGIN, *facts_lines(d), END])


def replace_block(text: str, block: str) -> str:
    if BEGIN not in text or END not in text or text.index(END) < text.index(BEGIN):
        raise SystemExit(f"FACTS markers missing or out of order (need {BEGIN} ... {END})")
    start = text.index(BEGIN)
    end = text.index(END) + len(END)
    nl = "\r\n" if "\r\n" in text else "\n"
    return text[:start] + block.replace("\n", nl) + text[end:]


def main(argv: list[str]) -> int:
    check = "--check" in argv
    print_only = "--print" in argv
    d = read_configs()
    block = render_facts(d)
    drift = d["drift"]
    if print_only:
        print(block)
    for line in drift:
        print("DRIFT: " + line)
    if drift and not print_only:
        print(f"gen_system_map: {len(drift)} DRIFT warning(s); fix the config or the skill rules")
    if print_only:
        return 0

    if not SKILL_REPO.is_file():
        print(f"gen_system_map: missing {SKILL_REPO}")
        return 1
    old = SKILL_REPO.read_text(encoding="utf-8")
    new = replace_block(old, block)

    if check:
        stale = []
        if new != old:
            stale.append(f"repo skill FACTS out of date: {SKILL_REPO}")
        if not VAULT_REPO.is_file() or VAULT_REPO.read_text(encoding="utf-8") != new:
            stale.append(f"repo vault copy out of date: {VAULT_REPO}")
        for dest, label in ((SKILL_DEPLOYED, "deployed skill"), (VAULT_DEPLOYED, "deployed vault copy")):
            if not dest.is_file():
                stale.append(f"{label} missing: {dest}")
            elif dest.read_text(encoding="utf-8") != new:
                stale.append(f"{label} stale: {dest}")
        if drift:
            stale.append("DRIFT warnings present")
        for s in stale:
            print("STALE: " + s)
        print("gen_system_map --check: " + ("OK (all copies identical to configs)" if not stale else f"FAIL ({len(stale)} stale)"))
        return 1 if stale else 0

    if new != old:
        SKILL_REPO.write_text(new, encoding="utf-8", newline="")
    VAULT_REPO.parent.mkdir(parents=True, exist_ok=True)
    if not VAULT_REPO.is_file() or VAULT_REPO.read_text(encoding="utf-8") != new:
        VAULT_REPO.write_text(new, encoding="utf-8", newline="")
    print(f"gen_system_map: wrote {SKILL_REPO} and {VAULT_REPO}")
    print("DRIFT: " + ("none" if not drift else f"{len(drift)} warning(s)"))
    return 1 if drift else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

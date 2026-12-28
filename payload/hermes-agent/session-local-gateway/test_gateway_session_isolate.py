"""Tests for the per-session gateway fallback (gateway_other_session).

Runs with: python test_gateway_session_isolate.py
Covers the pure decision, the real mirror builder on this host, and a red/green behavioural test
of the real gateway_runtime_attach.attach_gateway: the baseline file refuses and returns no
ticket when the only owner is in another session; the patched file retargets to the session
mirror and mints the ticket there.
"""
import contextlib
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import gateway_session_isolate as gsi  # noqa: E402


class Discovery:
    def __init__(self, state, reason_code=None, endpoint=None, detail=None):
        self.state, self.reason_code, self.endpoint, self.detail = state, reason_code, endpoint, detail


class Endpoint:
    def __init__(self, profile_id="p", instance_id="i", authority_epoch=1, runtime_protocol=1,
                 api_origin="http://127.0.0.1:9", supervisor="none", capabilities=frozenset(),
                 control_home=None, code_sha=None, sessions_only=False):
        self.profile_id = profile_id
        self.instance_id = instance_id
        self.authority_epoch = authority_epoch
        self.runtime_protocol = runtime_protocol
        self.api_origin = api_origin
        self.supervisor = supervisor
        self.capabilities = capabilities
        self.control_home = control_home
        self.code_sha = code_sha
        self.sessions_only = sessions_only


class DecisionTests(unittest.TestCase):
    def test_refusal_predicate(self):
        self.assertTrue(gsi.is_other_session_refusal(Discovery("inaccessible", "gateway_other_session")))
        self.assertFalse(gsi.is_other_session_refusal(Discovery("inaccessible", "authorization")))
        self.assertFalse(gsi.is_other_session_refusal(Discovery("ready")))

    def test_owner_in_other_session(self):
        self.assertTrue(gsi.owner_in_other_session(Path("x"), own_session=1,
                                                   pid_of=lambda h: 42, session_of=lambda p: 0))
        self.assertFalse(gsi.owner_in_other_session(Path("x"), own_session=1,
                                                    pid_of=lambda h: 42, session_of=lambda p: 1))
        self.assertFalse(gsi.owner_in_other_session(Path("x"), own_session=1,
                                                    pid_of=lambda h: None, session_of=lambda p: 0))

    def test_fallback_retargets_on_refusal(self):
        seen, calls = [], []
        home = Path("/orig/profile")

        def fake_prepare(h, sid):
            calls.append((h, sid))
            return Path("/mirror/session-1/profile")

        old_prepare, old_session = gsi.prepare_mirror, gsi.own_session_id
        gsi.prepare_mirror, gsi.own_session_id = fake_prepare, lambda: 1
        try:
            def ensure(h):
                seen.append(Path(h))
                if Path(h) == home:
                    return Discovery("inaccessible", "gateway_other_session")
                return Discovery("ready", endpoint=Endpoint())
            receipt, eff = gsi.ensure_with_session_fallback(
                home, ensure, attachable=lambda r: r.state == "ready")
        finally:
            gsi.prepare_mirror, gsi.own_session_id = old_prepare, old_session
        self.assertEqual(eff, Path("/mirror/session-1/profile"))
        self.assertEqual(receipt.state, "ready")
        self.assertEqual(seen, [home, Path("/mirror/session-1/profile")])
        self.assertEqual(calls, [(home, 1)])

    def test_no_fallback_for_other_refusals(self):
        home = Path("/orig/profile")
        r = gsi.ensure_with_session_fallback(home, lambda h: Discovery("inaccessible", "authorization"),
                                             attachable=lambda r: False, session_id=1)
        self.assertEqual(r, (r[0], home))
        self.assertEqual(r[0].reason_code, "authorization")

    def test_no_session_no_fallback(self):
        home = Path("/orig/profile")
        receipt, eff = gsi.ensure_with_session_fallback(
            home, lambda h: Discovery("inaccessible", "gateway_other_session"),
            attachable=lambda r: False, session_id=None)
        self.assertEqual(eff, home)
        self.assertEqual(receipt.reason_code, "gateway_other_session")

    def test_mirror_ensure_sets_unmanaged_spawn_flag(self):
        home = Path("/orig/profile")
        seen = []
        old_prepare, old_session = gsi.prepare_mirror, gsi.own_session_id
        gsi.prepare_mirror, gsi.own_session_id = (lambda h, sid: Path("/mirror")), (lambda: 1)
        try:
            def ensure(h):
                if Path(h) == home:
                    return Discovery("inaccessible", "gateway_other_session")
                seen.append(os.environ.get("HERMES_SESSION_GATEWAY_MIRROR"))
                return Discovery("ready", endpoint=Endpoint())
            gsi.ensure_with_session_fallback(home, ensure, attachable=lambda r: r.state == "ready")
        finally:
            gsi.prepare_mirror, gsi.own_session_id = old_prepare, old_session
        self.assertEqual(seen, ["1"])
        self.assertIsNone(os.environ.get("HERMES_SESSION_GATEWAY_MIRROR"))

    def test_failed_mirror_returns_original_refusal(self):
        home = Path("/orig/profile")
        old_prepare, old_session = gsi.prepare_mirror, gsi.own_session_id
        gsi.prepare_mirror, gsi.own_session_id = (lambda h, sid: Path("/mirror")), (lambda: 1)
        try:
            receipt, eff = gsi.ensure_with_session_fallback(
                home, lambda h: Discovery("inaccessible", "gateway_other_session"),
                attachable=lambda r: False)
        finally:
            gsi.prepare_mirror, gsi.own_session_id = old_prepare, old_session
        self.assertEqual(eff, home)
        self.assertEqual(receipt.reason_code, "gateway_other_session")


class MirrorTests(unittest.TestCase):
    def test_mirror_links_content_and_owns_control_files(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td) / "profiles" / "hermes-slave"
            (home / "logs").mkdir(parents=True)
            (home / "config.yaml").write_text("model: x\n", encoding="utf-8")
            (home / "state.db").write_bytes(b"db")
            (home / "gateway.pid").write_text('{"pid": 1}', encoding="utf-8")
            (home / "gateway.lock").write_text("{}", encoding="utf-8")
            (home / "config.yaml.lock").write_text("", encoding="utf-8")
            mirror = gsi.prepare_mirror(home, 1)
            self.assertEqual(mirror, gsi.mirror_home(home.resolve(), 1))
            self.assertTrue(mirror.is_dir())
            self.assertEqual(mirror.parent.name, "profiles")
            self.assertTrue(os.path.samefile(mirror / "config.yaml", home / "config.yaml"))
            self.assertTrue(os.path.samefile(mirror / "state.db", home / "state.db"))
            self.assertTrue((mirror / "logs").is_dir())
            for name in ("gateway.pid", "gateway.lock", "config.yaml.lock"):
                self.assertFalse((mirror / name).exists(), name)
            # a write through the mirror reaches the shared file
            (mirror / "config.yaml").write_text("model: y\n", encoding="utf-8")
            self.assertEqual((home / "config.yaml").read_text(encoding="utf-8"), "model: y\n")
            # second call is idempotent and picks up new entries
            (home / "new.txt").write_text("n", encoding="utf-8")
            gsi.prepare_mirror(home, 1)
            self.assertTrue((mirror / "new.txt").exists())

    def test_mirror_location_for_root_home(self):
        home = Path("/hermes/home")
        self.assertEqual(gsi.mirror_home(home, 2), Path("/hermes/home.session-homes/session-2/home"))
        profile = Path("/hermes/home/profiles/hermes-slave")
        self.assertEqual(gsi.mirror_home(profile, 2),
                         Path("/hermes/home.session-homes/session-2/profiles/hermes-slave"))

    def test_root_mirror_gives_each_profile_fresh_gateway_files(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "home"
            prof = root / "profiles" / "hermes-slave"
            prof.mkdir(parents=True)
            (prof / "config.yaml").write_text("m: 1\n", encoding="utf-8")
            (prof / "gateway.lock").write_text("{}", encoding="utf-8")
            (prof / "gateway.pid").write_text('{"pid": 1}', encoding="utf-8")
            (root / "gateway.pid").write_text('{"pid": 2}', encoding="utf-8")
            (root / "config.yaml").write_text("root: 1\n", encoding="utf-8")
            mirror = gsi.prepare_mirror(root, 3)
            self.assertEqual(mirror, gsi.mirror_home(root.resolve(), 3))
            mprof = mirror / "profiles" / "hermes-slave"
            self.assertTrue(os.path.samefile(mprof / "config.yaml", prof / "config.yaml"))
            self.assertFalse((mprof / "gateway.lock").exists())
            self.assertFalse((mprof / "gateway.pid").exists())
            self.assertFalse((mirror / "gateway.pid").exists())
            self.assertTrue((mirror / "config.yaml").exists())


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class AttachRedGreenTests(unittest.TestCase):
    """Baseline attach_gateway loses the job; patched attach_gateway uses the session mirror."""

    def _run_attach(self, attach_path: Path, mod_name: str):
        calls, minted = [], []

        class _ReceiptFactory:
            pass

        rt = types.ModuleType("hermes_cli.gateway_runtime")

        def ensure(home, **kw):
            calls.append(("ensure", Path(home)))
            if Path(home) == orig_home:
                return Discovery("inaccessible", "gateway_other_session", detail="other session")
            return Discovery("ready", endpoint=Endpoint())

        rt.ensure_gateway_runtime = ensure
        rt.discover_gateway_endpoint = lambda home, **kw: ensure(home)
        rt.gateway_profile_home = lambda h: Path(h)
        rt.run_elsewhere_verdict = lambda h: None
        rt.attachable = lambda r: r.state == "ready" and r.endpoint is not None
        lockmod = types.ModuleType("hermes_cli.gateway_lock_repair")

        @contextlib.contextmanager
        def lock_decision(home):
            yield None

        lockmod.lock_decision = lock_decision
        pkg = types.ModuleType("hermes_cli")
        pkg.__path__ = []
        saved = {k: sys.modules.get(k) for k in
                 ("hermes_cli", "hermes_cli.gateway_runtime", "hermes_cli.gateway_lock_repair",
                  "hermes_cli.gateway_session_isolate")}
        sys.modules["hermes_cli"] = pkg
        sys.modules["hermes_cli.gateway_runtime"] = rt
        sys.modules["hermes_cli.gateway_lock_repair"] = lockmod
        sys.modules["hermes_cli.gateway_session_isolate"] = gsi
        old_session = gsi.own_session_id
        gsi.own_session_id = lambda: 1
        try:
            mod = _load(attach_path, mod_name)
            mod.mint_ticket = lambda home, endpoint, **kw: (minted.append(Path(home)) or "tkt")
            attached = mod.attach_gateway(orig_home, start=True, timeout=1.0)
        finally:
            gsi.own_session_id = old_session
            for k, v in saved.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v
        return attached, calls, minted

    def test_baseline_refuses_patched_uses_session_mirror(self):
        global orig_home
        with tempfile.TemporaryDirectory() as td:
            orig_home = Path(td) / "profiles" / "hermes-slave"
            orig_home.mkdir(parents=True)
            (orig_home / "config.yaml").write_text("model: x\n", encoding="utf-8")
            (orig_home / "gateway.pid").write_text('{"pid": 1}', encoding="utf-8")

            base, base_calls, base_minted = self._run_attach(HERE / "baseline" / "gateway_runtime_attach.py",
                                                             "_baseline_attach")
            self.assertEqual(base.receipt.reason_code, "gateway_other_session")
            self.assertIsNone(base.ticket)  # baseline: the job loses its gateway
            self.assertEqual([h for _, h in base_calls], [orig_home.resolve()])

            # ATTEST_TARGET lets the same test be pointed at the unpatched file to show it fails there.
            target = os.environ.get("ATTEST_TARGET")
            target_path = Path(target) if target else HERE / "patched" / "gateway_runtime_attach.py"
            patched, p_calls, p_minted = self._run_attach(target_path, "_patched_attach")
            mirror = gsi.mirror_home(orig_home.resolve(), 1)
            self.assertEqual(patched.receipt.state, "ready")
            self.assertEqual(patched.ticket, "tkt")  # patched: job gets a gateway in its own session
            self.assertEqual([h for _, h in p_calls], [orig_home.resolve(), mirror])
            self.assertEqual(p_minted, [mirror])


if __name__ == "__main__":
    unittest.main(verbosity=2)

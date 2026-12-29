"""Tests for the per-session gateway fallback (gateway_other_session).

Runs with: python test_gateway_session_isolate.py
Covers the pure decision, the real mirror builder on this host (SQLite sidecar sharing with
concurrent writes, replaced/deleted entry reconciliation, one consistent mirrored root), and
red/green behavioural tests of the real patched entry points: attach_gateway, connect_gateway
(named-profile refusal path), and the per-call unmanaged spawn option in gateway_runtime.
"""
import asyncio
import contextlib
import importlib.util
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import threading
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


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _profile_layout(td: str):
    """A root home with one named profile, all inside *td* so mirrors stay inside *td*."""
    root = Path(td) / "home"
    prof = root / "profiles" / "hermes-slave"
    prof.mkdir(parents=True)
    return root, prof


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

    def test_mirror_ensure_uses_explicit_option_and_never_sets_env_flag(self):
        home = Path("/orig/profile")
        seen = {}
        old_prepare, old_session = gsi.prepare_mirror, gsi.own_session_id
        gsi.prepare_mirror, gsi.own_session_id = (lambda h, sid: Path("/mirror")), (lambda: 1)
        try:
            def ensure(h):
                if Path(h) == home:
                    return Discovery("inaccessible", "gateway_other_session")
                raise AssertionError("mirror ensure must use mirror_ensure")

            def mirror_ensure(h):
                seen["home"] = Path(h)
                seen["env"] = os.environ.get("HERMES_SESSION_GATEWAY_MIRROR")
                return Discovery("ready", endpoint=Endpoint())

            receipt, eff = gsi.ensure_with_session_fallback(
                home, ensure, attachable=lambda r: r.state == "ready", mirror_ensure=mirror_ensure)
        finally:
            gsi.prepare_mirror, gsi.own_session_id = old_prepare, old_session
        self.assertEqual(eff, Path("/mirror"))
        self.assertEqual(seen, {"home": Path("/mirror"), "env": None})
        self.assertIsNone(os.environ.get("HERMES_SESSION_GATEWAY_MIRROR"))

    def test_overlapping_ensures_do_not_share_spawn_state(self):
        home = Path("/orig/profile")
        entered, release = threading.Event(), threading.Event()
        seen = {}
        old_prepare, old_session = gsi.prepare_mirror, gsi.own_session_id
        gsi.prepare_mirror, gsi.own_session_id = (lambda h, sid: Path("/mirror")), (lambda: 1)
        try:
            def ensure_mirror_call(h):
                if Path(h) == home:
                    return Discovery("inaccessible", "gateway_other_session")
                raise AssertionError("mirror ensure must use mirror_ensure")

            def mirror_ensure(h):
                seen["mirror_env"] = os.environ.get("HERMES_SESSION_GATEWAY_MIRROR")
                entered.set()
                release.wait(5)
                return Discovery("ready", endpoint=Endpoint())

            def normal_ensure(h):
                seen["normal_env"] = os.environ.get("HERMES_SESSION_GATEWAY_MIRROR")
                return Discovery("ready", endpoint=Endpoint())

            t = threading.Thread(target=lambda: gsi.ensure_with_session_fallback(
                home, ensure_mirror_call, attachable=lambda r: r.state == "ready",
                mirror_ensure=mirror_ensure))
            t.start()
            self.assertTrue(entered.wait(5))
            # A second, normal ensure runs while the mirror ensure is still in flight.
            receipt, eff = gsi.ensure_with_session_fallback(
                home, normal_ensure, attachable=lambda r: r.state == "ready")
            release.set()
            t.join(5)
        finally:
            gsi.prepare_mirror, gsi.own_session_id = old_prepare, old_session
        self.assertEqual(eff, home)
        self.assertEqual(receipt.state, "ready")
        self.assertIsNone(seen.get("mirror_env"))
        self.assertIsNone(seen.get("normal_env"))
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
            root, home = _profile_layout(td)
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

    def test_mirror_location_for_root_home_and_named_profile_agree(self):
        home = Path("/hermes/home")
        profile = home / "profiles" / "hermes-slave"
        self.assertEqual(gsi.mirror_home(home, 2), Path("/hermes/home.session-homes/session-2/home"))
        self.assertEqual(gsi.mirror_home(profile, 2),
                         Path("/hermes/home.session-homes/session-2/home/profiles/hermes-slave"))
        self.assertEqual(gsi.mirror_home(profile, 2),
                         gsi.mirror_home(home, 2) / "profiles" / "hermes-slave")

    def test_root_mirror_gives_each_profile_fresh_gateway_files(self):
        with tempfile.TemporaryDirectory() as td:
            root, prof = _profile_layout(td)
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

    def test_named_profile_mirror_includes_root_config_beneath_one_root(self):
        with tempfile.TemporaryDirectory() as td:
            root, prof = _profile_layout(td)
            (root / "config.yaml").write_text("root: 1\n", encoding="utf-8")
            (prof / "config.yaml").write_text("prof: 1\n", encoding="utf-8")
            mirror = gsi.prepare_mirror(prof, 4)
            self.assertEqual(mirror, gsi.mirror_home(prof.resolve(), 4))
            self.assertEqual(mirror, gsi.mirror_home(root.resolve(), 4) / "profiles" / "hermes-slave")
            self.assertTrue(os.path.samefile(mirror.parent.parent / "config.yaml", root / "config.yaml"))
            self.assertTrue(os.path.samefile(mirror / "config.yaml", prof / "config.yaml"))

    def test_sqlite_sidecars_shared_and_concurrent_writes(self):
        with tempfile.TemporaryDirectory() as td:
            root, prof = _profile_layout(td)
            db = prof / "state.db"
            conn = sqlite3.connect(db)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("CREATE TABLE t(x INTEGER)")
            conn.commit()
            conn.close()
            mirror = gsi.prepare_mirror(prof, 1)
            mdb = mirror / "state.db"
            for suffix in ("",) + gsi.SQLITE_SIDECAR_SUFFIXES:
                s, m = Path(str(db) + suffix), Path(str(mdb) + suffix)
                self.assertTrue(s.exists(), suffix)
                self.assertTrue(m.exists(), suffix)
                self.assertTrue(os.path.samefile(s, m), suffix)

            errors = []

            def writer(path, base):
                try:
                    c = sqlite3.connect(str(path), timeout=30)
                    c.execute("PRAGMA busy_timeout=30000")
                    for i in range(50):
                        c.execute("INSERT INTO t(x) VALUES (?)", (base + i,))
                        c.commit()
                    c.close()
                except Exception as exc:  # noqa: BLE001 - recorded for the assertion
                    errors.append(exc)

            threads = [threading.Thread(target=writer, args=(db, 0)),
                       threading.Thread(target=writer, args=(mdb, 1000))]
            for t in threads:
                t.start()
            for t in threads:
                t.join(30)
            self.assertEqual(errors, [])
            check = sqlite3.connect(db)
            try:
                count = check.execute("SELECT COUNT(*) FROM t").fetchone()[0]
                integrity = check.execute("PRAGMA integrity_check").fetchone()[0]
            finally:
                check.close()
            self.assertEqual(count, 100)
            self.assertEqual(integrity, "ok")

    def test_reconcile_replaced_file_and_deleted_credential(self):
        with tempfile.TemporaryDirectory() as td:
            root, prof = _profile_layout(td)
            (prof / "config.yaml").write_text("old\n", encoding="utf-8")
            (prof / "credentials.json").write_text('{"token": "x"}', encoding="utf-8")
            (prof / "plugins").mkdir()
            (prof / "plugins" / "p.py").write_text("x\n", encoding="utf-8")
            mirror = gsi.prepare_mirror(prof, 1)
            self.assertEqual((mirror / "config.yaml").read_text(encoding="utf-8"), "old\n")
            self.assertTrue((mirror / "credentials.json").exists())
            self.assertTrue((mirror / "plugins" / "p.py").exists())
            # atomic replacement of config, deletion of a credential and of a directory
            tmp = prof / "config.yaml.tmp"
            tmp.write_text("new\n", encoding="utf-8")
            os.replace(tmp, prof / "config.yaml")
            (prof / "credentials.json").unlink()
            shutil.rmtree(prof / "plugins")
            mirror2 = gsi.prepare_mirror(prof, 1)
            self.assertEqual(mirror2, mirror)
            self.assertEqual((mirror / "config.yaml").read_text(encoding="utf-8"), "new\n")
            self.assertTrue(os.path.samefile(mirror / "config.yaml", prof / "config.yaml"))
            self.assertFalse((mirror / "credentials.json").exists())
            self.assertFalse((mirror / "plugins").exists())


class AttachRedGreenTests(unittest.TestCase):
    """Baseline attach_gateway loses the job; patched attach_gateway uses the session mirror."""

    def _run_attach(self, attach_path: Path, mod_name: str):
        calls, minted = [], []

        rt = types.ModuleType("hermes_cli.gateway_runtime")

        def ensure(home, **kw):
            calls.append((Path(home), kw))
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
            root, orig_home = _profile_layout(td)
            (orig_home / "config.yaml").write_text("model: x\n", encoding="utf-8")
            (orig_home / "gateway.pid").write_text('{"pid": 1}', encoding="utf-8")

            base, base_calls, base_minted = self._run_attach(HERE / "baseline" / "gateway_runtime_attach.py",
                                                             "_baseline_attach")
            self.assertEqual(base.receipt.reason_code, "gateway_other_session")
            self.assertIsNone(base.ticket)  # baseline: the job loses its gateway
            self.assertEqual([h for h, _ in base_calls], [orig_home.resolve()])

            # ATTEST_TARGET lets the same test be pointed at the unpatched file to show it fails there.
            target = os.environ.get("ATTEST_TARGET")
            target_path = Path(target) if target else HERE / "patched" / "gateway_runtime_attach.py"
            patched, p_calls, p_minted = self._run_attach(target_path, "_patched_attach")
            mirror = gsi.mirror_home(orig_home.resolve(), 1)
            self.assertEqual(patched.receipt.state, "ready")
            self.assertEqual(patched.ticket, "tkt")  # patched: job gets a gateway in its own session
            self.assertEqual([h for h, _ in p_calls], [orig_home.resolve(), mirror])
            self.assertEqual(p_minted, [mirror])
            # mirror start is forced sessions-only and unmanaged (no second full gateway)
            self.assertEqual(p_calls[1][1].get("sessions_only"), True)
            self.assertEqual(p_calls[1][1].get("unmanaged_spawn"), True)
            self.assertNotEqual(p_calls[0][1].get("sessions_only"), True)
            self.assertNotEqual(p_calls[0][1].get("unmanaged_spawn"), True)


class ClientRefusalTests(unittest.TestCase):
    """The actual named-profile connect_gateway() refusal path retargets to the mirror."""

    def test_named_profile_connect_gateway_refusal_uses_consistent_mirror(self):
        with tempfile.TemporaryDirectory() as td:
            root, prof = _profile_layout(td)
            (root / "config.yaml").write_text("root: 1\n", encoding="utf-8")
            (prof / "config.yaml").write_text("prof: 1\n", encoding="utf-8")
            calls = []

            gw = types.ModuleType("gateway")
            gw.__path__ = []
            sc = types.ModuleType("gateway.session_contract")
            sc.CANONICAL_GATEWAY_PROTOCOL = "proto"
            ws = types.ModuleType("websockets")
            ws.__path__ = []
            wsa = types.ModuleType("websockets.asyncio")
            wsa.__path__ = []
            wsac = types.ModuleType("websockets.asyncio.client")
            wsac.connect = lambda *a, **k: None
            wse = types.ModuleType("websockets.exceptions")
            wse.InvalidHandshake = Exception
            hc = types.ModuleType("hermes_constants")
            hc.get_hermes_home = lambda: prof
            rt = types.ModuleType("hermes_cli.gateway_runtime")

            def ensure(home, **kw):
                calls.append((Path(home), kw))
                if Path(home) == prof:
                    return Discovery("inaccessible", "gateway_other_session")
                return Discovery("inaccessible", "runtime_start_failed")

            rt.ensure_gateway_runtime = ensure
            rt.attachable = lambda r: r.state == "ready" and r.endpoint is not None
            rt.gateway_profile_home = lambda h: Path(h)
            rt.run_elsewhere_verdict = lambda h: None
            rd = types.ModuleType("hermes_cli.gateway_runtime_discovery")

            class DiscoveryError(Exception):
                reason = "x"

            rd.DiscoveryError = DiscoveryError
            pkg = types.ModuleType("hermes_cli")
            pkg.__path__ = []
            names = ("gateway", "gateway.session_contract", "websockets", "websockets.asyncio",
                     "websockets.asyncio.client", "websockets.exceptions", "hermes_constants",
                     "hermes_cli", "hermes_cli.gateway_runtime",
                     "hermes_cli.gateway_runtime_discovery", "hermes_cli.gateway_session_isolate")
            saved = {k: sys.modules.get(k) for k in names}
            sys.modules.update({
                "gateway": gw, "gateway.session_contract": sc, "websockets": ws,
                "websockets.asyncio": wsa, "websockets.asyncio.client": wsac,
                "websockets.exceptions": wse, "hermes_constants": hc, "hermes_cli": pkg,
                "hermes_cli.gateway_runtime": rt, "hermes_cli.gateway_runtime_discovery": rd,
                "hermes_cli.gateway_session_isolate": gsi,
            })
            old_session = gsi.own_session_id
            gsi.own_session_id = lambda: 1
            try:
                mod = _load(HERE / "patched" / "gateway_client.py", "_patched_client")

                async def run():
                    async with mod.connect_gateway():
                        pass

                with self.assertRaises(mod.GatewayUnavailableError):
                    asyncio.run(run())
            finally:
                gsi.own_session_id = old_session
                for k, v in saved.items():
                    if v is None:
                        sys.modules.pop(k, None)
                    else:
                        sys.modules[k] = v
            mirror = gsi.mirror_home(prof.resolve(), 1)
            self.assertEqual(mirror, gsi.mirror_home(root.resolve(), 1) / "profiles" / "hermes-slave")
            self.assertEqual([h for h, _ in calls], [prof, mirror])
            self.assertEqual(calls[1][1].get("sessions_only"), True)
            self.assertEqual(calls[1][1].get("unmanaged_spawn"), True)
            self.assertNotEqual(calls[0][1].get("sessions_only"), True)
            self.assertNotEqual(calls[0][1].get("unmanaged_spawn"), True)
            self.assertTrue((mirror.parent.parent / "config.yaml").exists())


class RuntimeSpawnTests(unittest.TestCase):
    """The unmanaged spawn option is per call, passed through gateway_runtime."""

    def _load_runtime(self):
        lockmod = types.ModuleType("hermes_cli.gateway_lock_repair")
        lockmod.decided = lambda home, repair=None: repair
        lockmod.holding = lambda *a, **k: False

        @contextlib.contextmanager
        def lock_decision(home):
            yield None

        lockmod.lock_decision = lock_decision
        pkg = types.ModuleType("hermes_cli")
        pkg.__path__ = []
        saved = {k: sys.modules.get(k) for k in
                 ("hermes_cli", "hermes_cli.gateway_lock_repair")}
        sys.modules["hermes_cli"] = pkg
        sys.modules["hermes_cli.gateway_lock_repair"] = lockmod
        try:
            return _load(HERE / "patched" / "gateway_runtime.py", "_patched_runtime")
        finally:
            for k, v in saved.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v

    def test_no_process_wide_env_flag_remains(self):
        mod = self._load_runtime()
        self.assertFalse(hasattr(mod, "MIRROR_SPAWN_ENV"))
        self.assertNotIn("HERMES_SESSION_GATEWAY_MIRROR",
                         (HERE / "patched" / "gateway_runtime.py").read_text(encoding="utf-8"))

    def test_discover_service_skips_only_for_unmanaged_spawn(self):
        mod = self._load_runtime()
        seen = []

        def discover(target, deadline=None):
            seen.append(target)
            return "service"

        self.assertIsNone(mod._discover_service(Path("/h"), 0.0, True, discover))
        self.assertEqual(seen, [])
        self.assertEqual(mod._discover_service(Path("/h"), 0.0, False, discover), "service")
        self.assertEqual(seen, [Path("/h")])

    def test_ensure_gateway_runtime_forwards_unmanaged_spawn_per_call(self):
        mod = self._load_runtime()
        captured = []

        def fake_ensure(profile_home, **kw):
            captured.append((Path(profile_home), kw))
            return Discovery("ready", endpoint=Endpoint())

        mod._ensure_gateway_runtime = fake_ensure
        mod.ensure_gateway_runtime(Path("/h"), unmanaged_spawn=True)
        mod.ensure_gateway_runtime(Path("/h"))
        self.assertEqual(captured[0][1].get("unmanaged_spawn"), True)
        self.assertEqual(captured[1][1].get("unmanaged_spawn"), False)


if __name__ == "__main__":
    unittest.main(verbosity=2)

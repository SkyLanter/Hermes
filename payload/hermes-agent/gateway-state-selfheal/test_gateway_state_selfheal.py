"""Stdlib tests for gateway_state_selfheal (missing and corrupt gateway_state.json)."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "gateway"))
import gateway_state_selfheal as heal  # noqa: E402

NOW = "2026-12-27T21:00:00+00:00"
HOME = Path("/fake/hermes/home")


def valid_record(**overrides):
    record = {
        "pid": 4242, "kind": "hermes-gateway", "argv": ["hermes", "gateway", "run"],
        "start_time": 179843135244, "hermes_home": str(HOME), "gateway_state": "running",
        "exit_reason": None, "restart_requested": False, "active_agents": 2,
        "platforms": {"local": {"state": "connected"}}, "session_store": {"status": "ok"},
        "served_profiles": [{"home": str(HOME), "profile_id": "default"}, {"home": "/fake/hermes/home/profiles/hermes-slave", "profile_id": "hermes-slave"}],
        "parked_profiles": {}, "updated_at": "2026-12-27T20:59:00+00:00",
    }
    record.update(overrides)
    return record


class ClassifyStateTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.path = self.home / "gateway_state.json"

    def tearDown(self):
        self._tmp.cleanup()

    def test_missing_file_is_missing(self):
        self.assertEqual(heal.classify_state(self.path), ("missing", None))

    def test_valid_file_is_ok(self):
        self.path.write_text(json.dumps(valid_record()), encoding="utf-8")
        kind, payload = heal.classify_state(self.path)
        self.assertEqual(kind, "ok")
        self.assertEqual(payload["pid"], 4242)

    def test_valid_file_with_bom_is_ok(self):
        self.path.write_bytes(b"\xef\xbb\xbf" + json.dumps(valid_record()).encode("utf-8"))
        self.assertEqual(heal.classify_state(self.path)[0], "ok")

    def test_empty_file_is_corrupt(self):
        self.path.write_bytes(b"")
        self.assertEqual(heal.classify_state(self.path), ("corrupt", None))

    def test_whitespace_file_is_corrupt(self):
        self.path.write_bytes(b"  \r\n\t")
        self.assertEqual(heal.classify_state(self.path), ("corrupt", None))

    def test_truncated_json_is_corrupt(self):
        self.path.write_text('{"pid": 4242, "gateway_state": "runn', encoding="utf-8")
        self.assertEqual(heal.classify_state(self.path), ("corrupt", None))

    def test_binary_garbage_is_corrupt(self):
        self.path.write_bytes(b"\xff\xfe\x00\x01garbage")
        self.assertEqual(heal.classify_state(self.path), ("corrupt", None))

    def test_json_list_is_corrupt(self):
        self.path.write_text("[1, 2, 3]", encoding="utf-8")
        self.assertEqual(heal.classify_state(self.path), ("corrupt", None))

    def test_missing_required_keys_is_corrupt(self):
        for key in ("pid", "gateway_state", "hermes_home", "updated_at"):
            record = valid_record()
            del record[key]
            self.path.write_text(json.dumps(record), encoding="utf-8")
            self.assertEqual(heal.classify_state(self.path)[0], "corrupt", key)

    def test_bad_field_types_are_corrupt(self):
        bad = [
            {"pid": "4242"}, {"pid": 0}, {"pid": -1}, {"pid": True},
            {"gateway_state": ""}, {"gateway_state": 7},
            {"hermes_home": ""}, {"hermes_home": None},
            {"updated_at": "not-a-date"}, {"updated_at": ""}, {"updated_at": 12345},
        ]
        for override in bad:
            self.path.write_text(json.dumps(valid_record(**override)), encoding="utf-8")
            self.assertEqual(heal.classify_state(self.path)[0], "corrupt", override)


class StartupSelfHealTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.path = self.home / "gateway_state.json"

    def tearDown(self):
        self._tmp.cleanup()

    def _ensure(self):
        return heal.ensure_startup_state(
            self.home, pid=999, start_time=555, hermes_home=self.home,
            argv=["hermes", "gateway", "run"], now_iso=NOW)

    def test_missing_file_is_rebuilt_as_starting(self):
        result = self._ensure()
        self.assertTrue(result["healed"])
        self.assertEqual(result["kind"], "missing")
        kind, payload = heal.classify_state(self.path)
        self.assertEqual(kind, "ok")
        self.assertEqual(payload["gateway_state"], "starting")
        self.assertEqual(payload["pid"], 999)
        self.assertEqual(payload["hermes_home"], str(self.home))
        self.assertEqual(payload["updated_at"], NOW)

    def test_corrupt_file_is_rebuilt(self):
        self.path.write_text("{broken", encoding="utf-8")
        result = self._ensure()
        self.assertTrue(result["healed"])
        self.assertEqual(result["kind"], "corrupt")
        self.assertEqual(heal.classify_state(self.path)[0], "ok")

    def test_empty_file_is_rebuilt(self):
        self.path.write_bytes(b"")
        self.assertTrue(self._ensure()["healed"])
        self.assertEqual(heal.classify_state(self.path)[0], "ok")

    def test_valid_file_is_left_untouched(self):
        original = json.dumps(valid_record())
        self.path.write_text(original, encoding="utf-8")
        result = self._ensure()
        self.assertFalse(result["healed"])
        self.assertEqual(result["kind"], "ok")
        self.assertEqual(self.path.read_text(encoding="utf-8"), original)


class LiveOwnerRecoveryTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.path = self.home / "gateway_state.json"
        self.live = valid_record(hermes_home=str(self.home))
        self.live_ok = lambda snapshot, pid=4242: pid

    def tearDown(self):
        self._tmp.cleanup()

    def test_missing_file_recovered_from_live_snapshot(self):
        result = heal.recover_from_live_owner(
            self.home, snapshot=self.live, live_pid_check=self.live_ok, now_iso=NOW)
        self.assertTrue(result["healed"])
        self.assertEqual(result["kind"], "missing")
        kind, payload = heal.classify_state(self.path)
        self.assertEqual(kind, "ok")
        self.assertEqual(payload["gateway_state"], "running")
        self.assertEqual(payload["served_profiles"], self.live["served_profiles"])
        # The snapshot's original updated_at is preserved so a stale snapshot still reads stale.
        self.assertEqual(payload["updated_at"], self.live["updated_at"])
        self.assertNotEqual(payload["updated_at"], NOW)
        self.assertEqual(payload["healed_at"], NOW)
        self.assertEqual(payload["self_healed_from"], "missing")

    def test_corrupt_file_recovered_from_live_snapshot(self):
        self.path.write_text('{"pid": 4242, "gatew', encoding="utf-8")
        result = heal.recover_from_live_owner(
            self.home, snapshot=self.live, live_pid_check=self.live_ok, now_iso=NOW)
        self.assertTrue(result["healed"])
        self.assertEqual(result["kind"], "corrupt")
        self.assertEqual(heal.classify_state(self.path)[0], "ok")
        self.assertEqual(heal.classify_state(self.path)[1]["self_healed_from"], "corrupt")

    def test_valid_file_is_not_rewritten(self):
        original = json.dumps(valid_record(hermes_home=str(self.home), gateway_state="running"))
        self.path.write_text(original, encoding="utf-8")
        result = heal.recover_from_live_owner(
            self.home, snapshot=self.live, live_pid_check=self.live_ok, now_iso=NOW)
        self.assertFalse(result["healed"])
        self.assertEqual(result["reason"], "state_ok")
        self.assertEqual(self.path.read_text(encoding="utf-8"), original)

    def test_dead_owner_is_not_fabricated(self):
        result = heal.recover_from_live_owner(
            self.home, snapshot=self.live, live_pid_check=lambda snap: None, now_iso=NOW)
        self.assertFalse(result["healed"])
        self.assertEqual(result["reason"], "owner_not_live")
        self.assertFalse(self.path.exists())

    def test_recycled_pid_is_not_fabricated(self):
        result = heal.recover_from_live_owner(
            self.home, snapshot=self.live, live_pid_check=lambda snap: 777, now_iso=NOW)
        self.assertFalse(result["healed"])
        self.assertEqual(result["reason"], "owner_not_live")
        self.assertFalse(self.path.exists())

    def test_probe_exception_is_not_fabricated(self):
        def boom(snapshot):
            raise OSError("probe failed")
        result = heal.recover_from_live_owner(
            self.home, snapshot=self.live, live_pid_check=boom, now_iso=NOW)
        self.assertFalse(result["healed"])
        self.assertFalse(self.path.exists())

    def test_home_mismatch_is_not_written(self):
        other = valid_record(hermes_home="/someone/elses/home")
        result = heal.recover_from_live_owner(
            self.home, snapshot=other, live_pid_check=self.live_ok, now_iso=NOW)
        self.assertFalse(result["healed"])
        self.assertEqual(result["reason"], "home_mismatch")
        self.assertFalse(self.path.exists())

    def test_invalid_snapshot_is_not_written(self):
        for snapshot in (None, {}, {"pid": "x"}, "garbage"):
            result = heal.recover_from_live_owner(
                self.home, snapshot=snapshot, live_pid_check=self.live_ok, now_iso=NOW)
            self.assertFalse(result["healed"])
            self.assertFalse(self.path.exists(), snapshot)

    def test_corrupt_file_stays_when_owner_not_live(self):
        self.path.write_text("{broken", encoding="utf-8")
        result = heal.recover_from_live_owner(
            self.home, snapshot=self.live, live_pid_check=lambda snap: None, now_iso=NOW)
        self.assertFalse(result["healed"])
        self.assertEqual(self.path.read_text(encoding="utf-8"), "{broken")

    def test_stale_snapshot_stays_stale_after_recovery(self):
        # A wedged gateway's snapshot keeps its old updated_at; healing does not refresh it.
        stale = "2026-12-27T19:00:00+00:00"
        snapshot = valid_record(hermes_home=str(self.home), updated_at=stale)
        result = heal.recover_from_live_owner(
            self.home, snapshot=snapshot, live_pid_check=self.live_ok, now_iso=NOW)
        self.assertTrue(result["healed"])
        _, payload = heal.classify_state(self.path)
        self.assertEqual(payload["updated_at"], stale)
        self.assertEqual(payload["healed_at"], NOW)

    def test_corrupt_file_recovery_preserves_original_updated_at(self):
        self.path.write_text("{broken", encoding="utf-8")
        result = heal.recover_from_live_owner(
            self.home, snapshot=self.live, live_pid_check=self.live_ok, now_iso=NOW)
        self.assertTrue(result["healed"])
        _, payload = heal.classify_state(self.path)
        self.assertEqual(payload["updated_at"], self.live["updated_at"])
        self.assertEqual(payload["healed_at"], NOW)
        self.assertEqual(payload["self_healed_from"], "corrupt")


class IdentifyServedProfilesTests(unittest.TestCase):
    """The patched control-socket identify answer must carry served_profiles after a heal."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self.path = self.home / "gateway_state.json"
        self.target = {"home": str(self.home / "profiles" / "hermes-slave"), "profile_id": "hermes-slave"}
        self.snapshot = valid_record(
            hermes_home=str(self.home),
            served_profiles=[{"home": str(self.home), "profile_id": "default"}, self.target])
        self.live_ok = lambda snap: snap.get("pid")

    def tearDown(self):
        self._tmp.cleanup()

    def _matches(self, served):
        """Mirror client discovery's profile match: a list covering the requested home."""
        if not isinstance(served, list):
            return False
        return any(isinstance(p, dict) and p.get("home") == self.target["home"] for p in served)

    def test_named_profile_match_before_fix_fails_on_missing_state(self):
        # Before the fix: identify read the disk file only; missing file => no served set => no match.
        kind, payload = heal.classify_state(self.path)
        self.assertEqual(kind, "missing")
        disk_served = (payload or {}).get("served_profiles") if payload else None
        self.assertFalse(self._matches(disk_served))

    def test_identify_heals_missing_state_and_answers_profile_match(self):
        served = heal.served_profiles_for_identify(
            self.home, snapshot=self.snapshot, live_pid_check=self.live_ok, now_iso=NOW)
        self.assertTrue(self._matches(served))
        self.assertEqual(heal.classify_state(self.path)[0], "ok")
        self.assertEqual(heal.classify_state(self.path)[1]["served_profiles"], served)

    def test_identify_heals_corrupt_state_and_answers_profile_match(self):
        self.path.write_bytes(b"\x00\xffnot json")
        served = heal.served_profiles_for_identify(
            self.home, snapshot=self.snapshot, live_pid_check=self.live_ok, now_iso=NOW)
        self.assertTrue(self._matches(served))
        self.assertEqual(heal.classify_state(self.path)[0], "ok")

    def test_identify_uses_valid_disk_state_without_writing(self):
        record = valid_record(hermes_home=str(self.home))
        original = json.dumps(record)
        self.path.write_text(original, encoding="utf-8")
        served = heal.served_profiles_for_identify(
            self.home, snapshot=None, live_pid_check=lambda snap: None, now_iso=NOW)
        self.assertEqual(served, record["served_profiles"])
        self.assertEqual(self.path.read_text(encoding="utf-8"), original)

    def test_identify_returns_none_when_nothing_proves_a_served_set(self):
        served = heal.served_profiles_for_identify(
            self.home, snapshot=self.snapshot, live_pid_check=lambda snap: None, now_iso=NOW)
        self.assertIsNone(served)
        self.assertFalse(self.path.exists())

    def test_valid_state_without_served_profiles_falls_back_to_live_snapshot(self):
        record = valid_record(hermes_home=str(self.home))
        record.pop("served_profiles")
        self.path.write_text(json.dumps(record), encoding="utf-8")
        served = heal.served_profiles_for_identify(
            self.home, snapshot=self.snapshot, live_pid_check=self.live_ok, now_iso=NOW)
        self.assertTrue(self._matches(served))

    def test_empty_served_profiles_list_falls_back_to_live_snapshot(self):
        # A valid state file can carry served_profiles: [] (written before the runner stamps
        # the served set). It is "no usable served set": fall through to the live snapshot.
        stale = "2026-12-27T18:30:00+00:00"
        record = valid_record(hermes_home=str(self.home), served_profiles=[], updated_at=stale)
        self.path.write_text(json.dumps(record), encoding="utf-8")
        served = heal.served_profiles_for_identify(
            self.home, snapshot=self.snapshot, live_pid_check=self.live_ok, now_iso=NOW)
        self.assertTrue(self._matches(served))
        _, payload = heal.classify_state(self.path)
        self.assertEqual(payload["served_profiles"], served)
        self.assertNotEqual(payload["served_profiles"], [])
        self.assertEqual(payload["updated_at"], stale)
        self.assertEqual(payload["healed_at"], NOW)

    def test_empty_served_profiles_list_without_live_owner_returns_none(self):
        record = valid_record(hermes_home=str(self.home), served_profiles=[])
        original = json.dumps(record)
        self.path.write_text(original, encoding="utf-8")
        served = heal.served_profiles_for_identify(
            self.home, snapshot=None, live_pid_check=lambda snap: None, now_iso=NOW)
        self.assertIsNone(served)
        self.assertEqual(self.path.read_text(encoding="utf-8"), original)

    def test_fallback_backfill_preserves_original_updated_at(self):
        stale = "2026-12-27T18:30:00+00:00"
        record = valid_record(hermes_home=str(self.home), updated_at=stale)
        record.pop("served_profiles")
        self.path.write_text(json.dumps(record), encoding="utf-8")
        served = heal.served_profiles_for_identify(
            self.home, snapshot=self.snapshot, live_pid_check=self.live_ok, now_iso=NOW)
        self.assertTrue(self._matches(served))
        _, payload = heal.classify_state(self.path)
        self.assertEqual(payload["served_profiles"], served)
        self.assertEqual(payload["updated_at"], stale)
        self.assertNotEqual(payload["updated_at"], NOW)
        self.assertEqual(payload["healed_at"], NOW)


class StatePathTests(unittest.TestCase):
    """The heal path must be the same file gateway.status readers and the heartbeat use."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self._saved = {name: sys.modules.get(name) for name in ("gateway", "gateway.status")}

    def tearDown(self):
        for name, mod in self._saved.items():
            if mod is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = mod
        self._tmp.cleanup()

    def _install_status_module(self, path):
        import types

        pkg = types.ModuleType("gateway")
        pkg.__path__ = []
        status = types.ModuleType("gateway.status")
        status._get_runtime_status_path = lambda: Path(path)
        pkg.status = status
        sys.modules["gateway"] = pkg
        sys.modules["gateway.status"] = status

    def test_state_path_follows_status_helper_when_same_home(self):
        configured = self.home / "custom_runtime_state.json"
        self._install_status_module(configured)
        self.assertEqual(heal.state_path(self.home), configured)
        # The heal writes the status module's file, not an assumed <home>/gateway_state.json.
        snapshot = valid_record(hermes_home=str(self.home))
        served = heal.served_profiles_for_identify(
            self.home, snapshot=snapshot, live_pid_check=lambda snap: snap.get("pid"), now_iso=NOW)
        self.assertEqual(served, snapshot["served_profiles"])
        self.assertTrue(configured.is_file())
        self.assertFalse((self.home / "gateway_state.json").exists())

    def test_state_path_ignores_status_helper_for_another_home(self):
        other = Path(self._tmp.name) / "other-home"
        other.mkdir()
        self._install_status_module(other / "gateway_state.json")
        self.assertEqual(heal.state_path(self.home), self.home / "gateway_state.json")

    def test_state_path_falls_back_without_status_module(self):
        sys.modules["gateway"] = None
        sys.modules["gateway.status"] = None
        self.assertEqual(heal.state_path(self.home), self.home / "gateway_state.json")


class AtomicWriteTests(unittest.TestCase):
    def test_write_leaves_valid_json_and_no_temp_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            path = home / "gateway_state.json"
            heal.atomic_write_json(path, valid_record(hermes_home=str(home)))
            self.assertEqual(sorted(p.name for p in home.iterdir()), ["gateway_state.json"])
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["pid"], 4242)

    def test_write_replaces_existing_corrupt_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            path = home / "gateway_state.json"
            path.write_text("garbage", encoding="utf-8")
            heal.atomic_write_json(path, valid_record(hermes_home=str(home)))
            self.assertEqual(heal.classify_state(path)[0], "ok")
            self.assertEqual(sorted(p.name for p in home.iterdir()), ["gateway_state.json"])


class WriteFailureAndOwnerTests(unittest.TestCase):
    def _snapshot(self, home, pid=4242):
        return {"pid": pid, "gateway_state": "running", "hermes_home": str(home),
                "updated_at": "2026-01-01T00:00:00+00:00", "served_profiles": ["default", "work"]}

    def test_write_failure_still_answers_identify_from_snapshot(self):
        import tempfile
        from pathlib import Path
        m = heal
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            snap = self._snapshot(home)
            calls = []
            def boom(path, record):
                calls.append(path)
                raise OSError("locked")
            got = m.served_profiles_for_identify(
                home, snapshot=snap, live_pid_check=lambda s: s["pid"], write_fn=boom)
            self.assertEqual(got, ["default", "work"])
            self.assertEqual(len(calls), 1, "write_fn must be attempted before falling back")

    def test_backfill_refuses_when_disk_pid_differs_from_snapshot(self):
        import tempfile
        from pathlib import Path
        m = heal
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            path = m.state_path(home)
            disk = {"pid": 1111, "gateway_state": "running", "hermes_home": str(home),
                    "updated_at": "2026-01-01T00:00:00+00:00"}
            path.write_text(json.dumps(disk), encoding="utf-8")
            snap = self._snapshot(home, pid=4242)
            got = m.served_profiles_for_identify(
                home, snapshot=snap, live_pid_check=lambda s: s["pid"])
            self.assertIsNone(got)
            self.assertNotIn("served_profiles", json.loads(path.read_text(encoding="utf-8")))


if __name__ == "__main__":
    unittest.main()

"""Tests for the worker gateway ssh/session guard (gateway_session_guard.py).

Covers:
  * ssh-triggered start: an administrator OpenSSH logon (session 0, elevated, token type
    Default) must be refused before any gateway spawn;
  * user-session start: a normal signed-in user client is still allowed to spawn;
  * stale-record recovery: dead/recycled/invalid gateway.pid, gateway.lock and
    gateway_state.json are cleared safely; a live owner is never removed; a live owner in
    another logon session is reported as gateway_other_session instead of cleared.

Stdlib only; no process is spawned and no live host state is touched.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gateway_session_guard as guard  # noqa: E402

SESSION0_SSH = dict(platform="win32", session_id=0, elevated=True, elevation_type=1)
SESSION1_USER = dict(platform="win32", session_id=1, elevated=False, elevation_type=3)
SESSION1_ELEVATED_SPLIT = dict(platform="win32", session_id=1, elevated=True, elevation_type=2)


def write_record(home: Path, name: str, payload) -> Path:
    path = home / name
    if isinstance(payload, str):
        path.write_text(payload, encoding="utf-8")
    else:
        path.write_text(json.dumps(payload), encoding="utf-8")
    return path


class TempHome(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()


class SshTriggeredStartTests(unittest.TestCase):
    def test_ssh_admin_session0_elevated_default_token_is_refused(self):
        # Reproduces the bug: session 0 + elevated with TokenElevationType Default (no split
        # token), exactly an administrator OpenSSH login. The old split-token check missed it.
        reason = guard.gateway_spawn_refusal(**SESSION0_SSH)
        self.assertEqual(reason, guard.REASON_BACKGROUND_SESSION)

    def test_background_predicate_ignores_token_elevation_type(self):
        self.assertTrue(guard.is_background_service_session(session_id=0, elevated=True))
        self.assertIsNone(guard.gateway_spawn_refusal(
            platform="win32", session_id=0, elevated=False, elevation_type=3))

    def test_ssh_client_never_spawns_a_gateway(self):
        with tempfile.TemporaryDirectory() as tmp:
            spawned = []
            decision = guard.assess_gateway_start(
                tmp, **SESSION0_SSH, alive=lambda pid: False,
                process_start_time=lambda pid: None, session_of=lambda pid: 0)
            if decision["allowed"]:
                spawned.append("gateway")
            self.assertEqual(spawned, [])
            self.assertFalse(decision["allowed"])
            self.assertEqual(decision["reason"], guard.REASON_BACKGROUND_SESSION)
            self.assertIn("session 0", decision["detail"])
            self.assertIn("gateway_other_session", decision["detail"])

    def test_ssh_session_with_stale_record_clears_it_then_refuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            write_record(home, "gateway.pid", {"pid": 11104, "start_time": 100})
            write_record(home, "gateway.lock", {"pid": 11104, "start_time": 100})
            write_record(home, "gateway_state.json",
                         {"pid": 11104, "start_time": 100, "gateway_state": "running"})
            decision = guard.assess_gateway_start(
                home, **SESSION0_SSH, alive=lambda pid: False,
                process_start_time=lambda pid: None, session_of=lambda pid: 0)
            self.assertFalse(decision["allowed"])
            self.assertEqual(decision["reason"], guard.REASON_BACKGROUND_SESSION)
            self.assertEqual(sorted(decision["cleared"]),
                             ["gateway.lock", "gateway.pid", "gateway_state.json"])
            for name in guard.RECORD_NAMES:
                self.assertFalse((home / name).exists())


class UserSessionStartTests(TempHome):
    def test_normal_user_session_may_spawn(self):
        self.assertIsNone(guard.gateway_spawn_refusal(**SESSION1_USER))
        decision = guard.assess_gateway_start(
            self.home, **SESSION1_USER, alive=lambda pid: False,
            process_start_time=lambda pid: None, session_of=lambda pid: 1)
        self.assertTrue(decision["allowed"])
        self.assertIsNone(decision["reason"])

    def test_non_windows_never_refused(self):
        self.assertIsNone(guard.gateway_spawn_refusal(
            platform="linux", session_id=0, elevated=True, elevation_type=2))

    def test_elevated_split_token_still_refused_as_client_elevated(self):
        decision = guard.assess_gateway_start(
            self.home, **SESSION1_ELEVATED_SPLIT, alive=lambda pid: False,
            process_start_time=lambda pid: None, session_of=lambda pid: 1)
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["reason"], guard.REASON_CLIENT_ELEVATED)

    def test_elevated_default_token_in_user_session_allowed(self):
        # UAC off / built-in Administrator: no filtered twin to lock out (upstream rule kept).
        decision = guard.assess_gateway_start(
            self.home, platform="win32", session_id=1, elevated=True, elevation_type=1,
            alive=lambda pid: False, process_start_time=lambda pid: None,
            session_of=lambda pid: 1)
        self.assertTrue(decision["allowed"])


class StaleRecordRecoveryTests(TempHome):
    def test_dead_pid_records_are_cleared_and_start_allowed(self):
        write_record(self.home, "gateway.pid", {"pid": 11104, "start_time": 100})
        write_record(self.home, "gateway.lock", {"pid": 11104, "start_time": 100})
        write_record(self.home, "gateway_state.json",
                     {"pid": 11104, "start_time": 100, "gateway_state": "running"})
        decision = guard.assess_gateway_start(
            self.home, **SESSION1_USER, alive=lambda pid: False,
            process_start_time=lambda pid: None, session_of=lambda pid: 1)
        self.assertTrue(decision["allowed"])
        self.assertEqual(sorted(decision["cleared"]),
                         ["gateway.lock", "gateway.pid", "gateway_state.json"])
        self.assertEqual(decision["kept"], [])
        for name in guard.RECORD_NAMES:
            self.assertFalse((self.home / name).exists())

    def test_recycled_pid_is_cleared(self):
        write_record(self.home, "gateway.pid", {"pid": 4242, "start_time": 100})
        decision = guard.assess_gateway_start(
            self.home, **SESSION1_USER, alive=lambda pid: True,
            process_start_time=lambda pid: 999, session_of=lambda pid: 1)
        self.assertTrue(decision["allowed"])
        self.assertEqual(decision["cleared"], ["gateway.pid"])
        self.assertFalse((self.home / "gateway.pid").exists())

    def test_invalid_and_bare_zero_records_are_cleared(self):
        write_record(self.home, "gateway.pid", "{not json")
        write_record(self.home, "gateway.lock", {"pid": 0, "start_time": 1})
        write_record(self.home, "gateway_state.json", "[]")
        decision = guard.assess_gateway_start(
            self.home, **SESSION1_USER, alive=lambda pid: True,
            process_start_time=lambda pid: 1, session_of=lambda pid: 1)
        self.assertTrue(decision["allowed"])
        self.assertEqual(sorted(decision["cleared"]),
                         ["gateway.lock", "gateway.pid", "gateway_state.json"])

    def test_bare_integer_pid_dead_is_cleared(self):
        write_record(self.home, "gateway.pid", "12345")
        decision = guard.assess_gateway_start(
            self.home, **SESSION1_USER, alive=lambda pid: False,
            process_start_time=lambda pid: None, session_of=lambda pid: 1)
        self.assertEqual(decision["cleared"], ["gateway.pid"])
        self.assertTrue(decision["allowed"])

    def test_missing_home_files_are_fine(self):
        decision = guard.assess_gateway_start(
            self.home, **SESSION1_USER, alive=lambda pid: False,
            process_start_time=lambda pid: None, session_of=lambda pid: 1)
        self.assertTrue(decision["allowed"])
        self.assertEqual(decision["cleared"], [])
        self.assertEqual(decision["kept"], [])

    def test_no_spawn_callback_when_refused(self):
        # The gate sits before the spawn: a refused client never calls the spawn function.
        calls = []

        def spawn_if_allowed(decision):
            if decision["allowed"]:
                calls.append(1)
                return "spawned"
            return "refused"

        self.assertEqual(spawn_if_allowed(guard.assess_gateway_start(
            self.home, **SESSION0_SSH, alive=lambda pid: False,
            process_start_time=lambda pid: None, session_of=lambda pid: 0)), "refused")
        self.assertEqual(calls, [])
        self.assertEqual(spawn_if_allowed(guard.assess_gateway_start(
            self.home, **SESSION1_USER, alive=lambda pid: False,
            process_start_time=lambda pid: None, session_of=lambda pid: 1)), "spawned")
        self.assertEqual(calls, [1])


class LiveOwnerTests(TempHome):
    def test_live_same_session_owner_is_never_cleared(self):
        write_record(self.home, "gateway.pid", {"pid": 13488, "start_time": 555})
        write_record(self.home, "gateway.lock", {"pid": 13488, "start_time": 555})
        decision = guard.assess_gateway_start(
            self.home, **SESSION1_USER, alive=lambda pid: True,
            process_start_time=lambda pid: 555, session_of=lambda pid: 1)
        self.assertTrue(decision["allowed"])
        self.assertEqual(decision["cleared"], [])
        self.assertEqual(decision["kept"], ["gateway.pid", "gateway.lock"])
        self.assertEqual(decision["live_owner"],
                         {"pid": 13488, "session": 1, "other_session": False})
        self.assertTrue((self.home / "gateway.pid").exists())

    def test_live_other_session_owner_is_reported_not_cleared(self):
        write_record(self.home, "gateway.pid", {"pid": 9376, "start_time": 555})
        write_record(self.home, "gateway.lock", {"pid": 9376, "start_time": 555})
        decision = guard.assess_gateway_start(
            self.home, **SESSION1_USER, alive=lambda pid: True,
            process_start_time=lambda pid: 555, session_of=lambda pid: 0)
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["reason"], guard.REASON_OTHER_SESSION_OWNER)
        self.assertEqual(decision["cleared"], [])
        self.assertIn("9376", decision["detail"])
        self.assertIn("session 0", decision["detail"])
        self.assertTrue((self.home / "gateway.pid").exists())
        self.assertTrue((self.home / "gateway.lock").exists())

    def test_live_record_with_unreadable_start_time_is_kept(self):
        write_record(self.home, "gateway.pid", {"pid": 777, "start_time": 42})
        decision = guard.assess_gateway_start(
            self.home, **SESSION1_USER, alive=lambda pid: True,
            process_start_time=lambda pid: None, session_of=lambda pid: 1)
        self.assertEqual(decision["cleared"], [])
        self.assertTrue((self.home / "gateway.pid").exists())

    def test_malformed_start_time_is_kept(self):
        # Review note 3: an alive pid whose start_time cannot be parsed as an int stays live.
        write_record(self.home, "gateway.pid", {"pid": 777, "start_time": "not-a-time"})
        decision = guard.assess_gateway_start(
            self.home, **SESSION1_USER, alive=lambda pid: True,
            process_start_time=lambda pid: 42, session_of=lambda pid: 1)
        self.assertEqual(decision["cleared"], [])
        self.assertEqual(decision["kept"], ["gateway.pid"])
        self.assertTrue((self.home / "gateway.pid").exists())
        self.assertEqual(decision["live_owner"],
                         {"pid": 777, "session": 1, "other_session": False})

    def test_float_start_time_string_is_kept(self):
        # Review note 3: a float string such as "42.0" is not an int, so the record stays live.
        write_record(self.home, "gateway.pid", {"pid": 777, "start_time": "42.0"})
        self.assertEqual(
            guard.record_verdict({"pid": 777, "start_time": "42.0"},
                                 alive=lambda pid: True, process_start_time=lambda pid: 42),
            ("live", 777))
        decision = guard.assess_gateway_start(
            self.home, **SESSION1_USER, alive=lambda pid: True,
            process_start_time=lambda pid: 42, session_of=lambda pid: 1)
        self.assertEqual(decision["cleared"], [])
        self.assertEqual(decision["kept"], ["gateway.pid"])
        self.assertTrue((self.home / "gateway.pid").exists())

    def test_float_start_time_value_is_kept(self):
        write_record(self.home, "gateway.pid", {"pid": 777, "start_time": 42.5})
        decision = guard.assess_gateway_start(
            self.home, **SESSION1_USER, alive=lambda pid: True,
            process_start_time=lambda pid: 42, session_of=lambda pid: 1)
        self.assertEqual(decision["cleared"], [])
        self.assertTrue((self.home / "gateway.pid").exists())


class ErrorPageTests(unittest.TestCase):
    """The 'why' of the bug in the remedy wording."""
    def test_background_remedy_mentions_desktop_and_attach(self):
        self.assertIn("signed-in user", guard.BACKGROUND_SESSION_REMEDY)
        self.assertIn("gateway_other_session", guard.BACKGROUND_SESSION_REMEDY)

    def test_other_session_remedy_names_pid_and_session(self):
        text = guard.remedy_for(guard.REASON_OTHER_SESSION_OWNER, pid=11104, owner_session=0)
        self.assertIn("11104", text)
        self.assertIn("session 0", text)
        self.assertIn("hermes gateway stop", text)


class SshLoginGuardTests(TempHome):
    """An SSH login must never auto-start a gateway, whatever session id it landed in."""

    def test_ssh_session_in_user_session_is_still_refused(self):
        reason = guard.gateway_spawn_refusal(platform="win32", session_id=1, elevated=False,
                                              elevation_type=3, ssh_session=True)
        self.assertEqual(reason, guard.REASON_SSH_SESSION)

    def test_ssh_env_markers_detected(self):
        self.assertEqual(guard.ssh_session_markers({"SSH_CONNECTION": "127.0.0.1 1 127.0.0.1 22"}), ("SSH_CONNECTION",))
        self.assertEqual(guard.ssh_session_markers({"SSH_CLIENT": "127.0.0.1 1 22"}), ("SSH_CLIENT",))
        self.assertEqual(guard.ssh_session_markers({"SSH_TTY": "/dev/pts/1"}), ("SSH_TTY",))
        self.assertEqual(guard.ssh_session_markers({}), ())
        self.assertEqual(guard.ssh_session_markers({"SSH_CONNECTION": "", "SSH_CLIENT": ""}), ())

    def test_in_ssh_session_env_marker_true_without_ancestor_probe(self):
        self.assertTrue(guard.in_ssh_session({"SSH_CONNECTION": "a b c d"},
                                             ancestor_probe=lambda: (), platform="win32"))

    def test_in_ssh_session_sshd_ancestors_true(self):
        self.assertTrue(guard.in_ssh_session({}, ancestor_probe=lambda: ("powershell.exe", "sshd-session.exe"), platform="win32"))
        self.assertTrue(guard.in_ssh_session({}, ancestor_probe=lambda: ("sshd.exe",), platform="win32"))
        self.assertFalse(guard.in_ssh_session({}, ancestor_probe=lambda: ("explorer.exe", "pythonw.exe"), platform="win32"))
        self.assertFalse(guard.in_ssh_session({}, ancestor_probe=lambda: (_ for _ in ()).throw(OSError("probe failed")), platform="win32"))

    def test_assess_refuses_ssh_env_and_keeps_live_owner(self):
        write_record(self.home, "gateway.pid", {"pid": 13488, "start_time": 555})
        decision = guard.assess_gateway_start(
            self.home, **SESSION1_USER,
            env={"SSH_CONNECTION": "127.0.0.1 52500 127.0.0.1 2223"},
            ancestor_probe=lambda: (), alive=lambda pid: True,
            process_start_time=lambda pid: 555, session_of=lambda pid: 1)
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["reason"], guard.REASON_SSH_SESSION)
        self.assertEqual(decision["cleared"], [])
        self.assertEqual(decision["kept"], ["gateway.pid"])
        self.assertTrue((self.home / "gateway.pid").exists())

    def test_each_ssh_signal_blocks_start_without_any_gateway_record(self):
        signals = [({key: "present"}, ()) for key in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")]
        signals.extend([({}, ("sshd.exe",)), ({}, ("powershell.exe", "sshd-session.exe"))])
        for env, ancestors in signals:
            with self.subTest(env=env, ancestors=ancestors):
                decision = guard.assess_gateway_start(
                    self.home, **SESSION1_USER, env=env, ancestor_probe=lambda: ancestors)
                self.assertFalse(decision["allowed"])
                self.assertEqual(decision["reason"], guard.REASON_SSH_SESSION)

    def test_assess_allows_user_session_without_ssh(self):
        decision = guard.assess_gateway_start(
            self.home, **SESSION1_USER, env={}, ancestor_probe=lambda: (),
            alive=lambda pid: False, process_start_time=lambda pid: None, session_of=lambda pid: None)
        self.assertTrue(decision["allowed"])
        self.assertIsNone(decision["reason"])

    def test_ssh_remedy_mentions_gateway_other_session_and_attach(self):
        text = guard.remedy_for(guard.REASON_SSH_SESSION)
        self.assertIn("gateway_other_session", text)
        self.assertIn("attach", text)

    def test_linux_ssh_auto_starts(self):
        # The SSH/session-0 hazard is Windows-only: over SSH on Unix a gateway must auto-start.
        self.assertIsNone(guard.gateway_spawn_refusal(platform="linux", ssh_session=False))
        self.assertIsNone(guard.gateway_spawn_refusal(
            platform="linux", session_id=0, elevated=True, elevation_type=1, ssh_session=True))
        self.assertIsNone(guard.gateway_spawn_refusal(platform="darwin", ssh_session=True))
        decision = guard.assess_gateway_start(
            self.home, platform="linux", session_id=0, elevated=True, elevation_type=1,
            env={"SSH_CONNECTION": "127.0.0.1 1 127.0.0.1 22"},
            ancestor_probe=lambda: ("sshd",), alive=lambda pid: False,
            process_start_time=lambda pid: None, session_of=lambda pid: 0)
        self.assertTrue(decision["allowed"])
        self.assertIsNone(decision["reason"])

    def test_in_ssh_session_false_on_unix(self):
        self.assertFalse(guard.in_ssh_session(
            {"SSH_CONNECTION": "127.0.0.1 1 127.0.0.1 22"}, ancestor_probe=lambda: ("sshd",),
            platform="linux"))
        self.assertFalse(guard.in_ssh_session({}, ancestor_probe=lambda: ("sshd",),
                                              platform="darwin"))
        self.assertTrue(guard.in_ssh_session(
            {"SSH_CONNECTION": "127.0.0.1 1 127.0.0.1 22"}, ancestor_probe=lambda: (),
            platform="win32"))

    def test_windows_ssh_session_still_refused(self):
        self.assertEqual(
            guard.gateway_spawn_refusal(platform="win32", session_id=1, elevated=False,
                                        elevation_type=3, ssh_session=True),
            guard.REASON_SSH_SESSION)
        self.assertEqual(
            guard.gateway_spawn_refusal(platform="win32", session_id=0, elevated=True,
                                        elevation_type=1, ssh_session=True),
            guard.REASON_SSH_SESSION)


class ProbeFailureTests(TempHome):
    """Review note 1: a failed liveness probe is unknown, never 'dead'."""

    def test_alive_probe_returns_none_keeps_record(self):
        write_record(self.home, "gateway.pid", {"pid": 777, "start_time": 42})
        write_record(self.home, "gateway.lock", {"pid": 777, "start_time": 42})
        write_record(self.home, "gateway_state.json",
                     {"pid": 777, "start_time": 42, "gateway_state": "running"})
        decision = guard.assess_gateway_start(
            self.home, **SESSION1_USER, alive=lambda pid: None,
            process_start_time=lambda pid: None, session_of=lambda pid: 1)
        self.assertEqual(decision["cleared"], [])
        self.assertEqual(sorted(decision["kept"]), sorted(guard.RECORD_NAMES))
        for name in guard.RECORD_NAMES:
            self.assertTrue((self.home / name).exists())

    def test_alive_probe_exception_keeps_record(self):
        write_record(self.home, "gateway.pid", {"pid": 777, "start_time": 42})

        def broken_alive(pid):
            raise OSError("probe failed")

        decision = guard.assess_gateway_start(
            self.home, **SESSION1_USER, alive=broken_alive,
            process_start_time=lambda pid: None, session_of=lambda pid: 1)
        self.assertEqual(decision["cleared"], [])
        self.assertEqual(decision["kept"], ["gateway.pid"])
        self.assertTrue((self.home / "gateway.pid").exists())
        self.assertEqual(guard.record_verdict(
            {"pid": 777}, alive=broken_alive, process_start_time=lambda pid: None),
            ("live", 777))

    def test_default_alive_returns_none_on_import_error(self):
        with mock.patch.dict(sys.modules, {"gateway.status": None}):
            self.assertIsNone(guard._default_alive(12345))

    def test_default_alive_returns_none_on_probe_error(self):
        fake = types.ModuleType("gateway.status")

        def broken(pid):
            raise OSError("access denied")
        fake._pid_exists = broken
        with mock.patch.dict(sys.modules, {"gateway.status": fake}):
            self.assertIsNone(guard._default_alive(12345))

    def test_default_alive_returns_real_bool_when_checked(self):
        fake = types.ModuleType("gateway.status")
        fake._pid_exists = lambda pid: pid == 4242
        with mock.patch.dict(sys.modules, {"gateway.status": fake}):
            self.assertIs(guard._default_alive(4242), True)
            self.assertIs(guard._default_alive(1), False)


    def test_live_owner_with_unknown_session_is_refused(self):
        write_record(self.home, "gateway.pid", {"pid": 9376, "start_time": 555})

        def broken_session(pid):
            raise OSError("session probe failed")

        decision = guard.assess_gateway_start(
            self.home, **SESSION1_USER, alive=lambda pid: True,
            process_start_time=lambda pid: 555, session_of=broken_session)
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["reason"], guard.REASON_OTHER_SESSION_OWNER)
        self.assertEqual(decision["cleared"], [])
        self.assertTrue((self.home / "gateway.pid").exists())

    def test_stated_platform_with_omitted_facts_refused(self):
        decision = guard.assess_gateway_start(
            self.home, platform="win32", alive=lambda pid: False,
            process_start_time=lambda pid: None, session_of=lambda pid: None)
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["reason"], guard.REASON_SESSION_UNKNOWN)


class UnreadableRecordTests(TempHome):
    """Review note 2: an unreadable record (OSError/locked/permission denied) is kept."""

    def test_unreadable_lock_file_is_kept(self):
        (self.home / "gateway.lock").mkdir()  # read_text raises IsADirectoryError (OSError)
        decision = guard.assess_gateway_start(
            self.home, **SESSION1_USER, alive=lambda pid: False,
            process_start_time=lambda pid: None, session_of=lambda pid: 1)
        self.assertIn("gateway.lock", decision["kept"])
        self.assertNotIn("gateway.lock", decision["cleared"])
        self.assertTrue((self.home / "gateway.lock").exists())

    def test_read_record_unreadable_is_kept(self):
        write_record(self.home, "gateway.pid", {"pid": 777, "start_time": 42})
        real_read = guard._read_record

        def fake_read(path):
            if Path(path).name == "gateway.pid":
                return "unreadable", None, ""
            return real_read(path)

        with mock.patch.object(guard, "_read_record", side_effect=fake_read):
            report = guard.clear_stale_gateway_records(
                self.home, alive=lambda pid: False, process_start_time=lambda pid: None)
        self.assertEqual(report["cleared"], [])
        self.assertEqual(report["kept"], ["gateway.pid"])
        self.assertTrue((self.home / "gateway.pid").exists())


class MalformedRecordTests(TempHome):
    """Review note 2: malformed lock/state cleared only when the owner is proven gone."""

    def test_malformed_records_kept_while_sibling_record_live(self):
        write_record(self.home, "gateway.pid", {"pid": 777, "start_time": 42})
        write_record(self.home, "gateway.lock", "")
        write_record(self.home, "gateway_state.json", {"gateway_state": "running"})
        decision = guard.assess_gateway_start(
            self.home, **SESSION1_USER, alive=lambda pid: True,
            process_start_time=lambda pid: 42, session_of=lambda pid: 1)
        self.assertEqual(decision["cleared"], [])
        self.assertEqual(sorted(decision["kept"]), sorted(guard.RECORD_NAMES))
        for name in guard.RECORD_NAMES:
            self.assertTrue((self.home / name).exists())

    def test_malformed_records_cleared_when_no_live_owner(self):
        write_record(self.home, "gateway.lock", "")
        write_record(self.home, "gateway_state.json", {"gateway_state": "running"})
        decision = guard.assess_gateway_start(
            self.home, **SESSION1_USER, alive=lambda pid: False,
            process_start_time=lambda pid: None, session_of=lambda pid: 1)
        self.assertEqual(sorted(decision["cleared"]),
                         ["gateway.lock", "gateway_state.json"])
        self.assertEqual(decision["kept"], [])
        self.assertFalse((self.home / "gateway.lock").exists())
        self.assertFalse((self.home / "gateway_state.json").exists())

    def test_truncated_record_with_live_pid_is_kept(self):
        (self.home / "gateway.pid").write_text('{"pid": 777, "start_time": 4', encoding="utf-8")
        decision = guard.assess_gateway_start(
            self.home, **SESSION1_USER, alive=lambda pid: True,
            process_start_time=lambda pid: 42, session_of=lambda pid: 1)
        self.assertEqual(decision["cleared"], [])
        self.assertEqual(decision["kept"], ["gateway.pid"])
        self.assertEqual(decision["live_owner"],
                         {"pid": 777, "session": 1, "other_session": False})
        self.assertTrue((self.home / "gateway.pid").exists())

    def test_truncated_record_with_dead_pid_is_cleared(self):
        (self.home / "gateway.pid").write_text('{"pid": 777, "start_time": 4', encoding="utf-8")
        decision = guard.assess_gateway_start(
            self.home, **SESSION1_USER, alive=lambda pid: False,
            process_start_time=lambda pid: None, session_of=lambda pid: 1)
        self.assertEqual(decision["cleared"], ["gateway.pid"])
        self.assertFalse((self.home / "gateway.pid").exists())

    def test_dict_without_pid_is_malformed(self):
        write_record(self.home, "gateway_state.json", {"gateway_state": "running"})
        self.assertEqual(guard._read_record(self.home / "gateway_state.json")[0], "invalid")


class FailClosedFactsTests(TempHome):
    """Review note 4: unknown session/elevation facts refuse the spawn (fail closed)."""

    def test_missing_session_id_refused(self):
        decision = guard.assess_gateway_start(
            self.home, platform="win32", session_id=None, elevated=True, elevation_type=1,
            alive=lambda pid: False, process_start_time=lambda pid: None,
            session_of=lambda pid: 1)
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["reason"], guard.REASON_SESSION_UNKNOWN)

    def test_missing_session_id_even_non_elevated_refused(self):
        self.assertEqual(
            guard.gateway_spawn_refusal(platform="win32", session_id=None, elevated=False,
                                        elevation_type=3),
            guard.REASON_SESSION_UNKNOWN)

    def test_unknown_elevation_refused(self):
        decision = guard.assess_gateway_start(
            self.home, platform="win32", session_id=1, elevated=None, elevation_type=None,
            alive=lambda pid: False, process_start_time=lambda pid: None,
            session_of=lambda pid: 1)
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["reason"], guard.REASON_ELEVATION_UNKNOWN)

    def test_elevated_default_token_with_unknown_elevation_type_refused(self):
        self.assertEqual(
            guard.gateway_spawn_refusal(platform="win32", session_id=1, elevated=True,
                                        elevation_type=None),
            guard.REASON_ELEVATION_UNKNOWN)

    def test_assess_live_mode_with_unknown_facts_refused(self):
        with mock.patch.object(guard, "current_facts", return_value={
                "platform": "win32", "session_id": None, "elevated": None,
                "elevation_type": None}):
            decision = guard.assess_gateway_start(
                self.home, ssh_session=False, alive=lambda pid: False,
                process_start_time=lambda pid: None, session_of=lambda pid: None)
        self.assertFalse(decision["allowed"])
        self.assertEqual(decision["reason"], guard.REASON_SESSION_UNKNOWN)

    @unittest.skipUnless(os.name == "nt", "Windows current_facts path")
    def test_current_facts_probe_failure_is_unknown_not_permissive(self):
        with mock.patch.dict(sys.modules, {
                "hermes_platform.host": None, "hermes_dir_acl": None}):
            facts = guard.current_facts()
        self.assertEqual(facts, {"platform": "win32", "session_id": None,
                                 "elevated": None, "elevation_type": None})
        self.assertEqual(
            guard.gateway_spawn_refusal(platform="win32", session_id=facts["session_id"],
                                        elevated=facts["elevated"],
                                        elevation_type=facts["elevation_type"]),
            guard.REASON_SESSION_UNKNOWN)

    def test_unknown_facts_remedy_mentions_desktop(self):
        self.assertIn("signed-in user", guard.remedy_for(guard.REASON_SESSION_UNKNOWN))
        self.assertIn("normal", guard.remedy_for(guard.REASON_ELEVATION_UNKNOWN))


if __name__ == "__main__":
    unittest.main()
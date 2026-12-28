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
import sys
import tempfile
import unittest
from pathlib import Path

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

    def test_malformed_start_time_is_stale(self):
        write_record(self.home, "gateway.pid", {"pid": 777, "start_time": "not-a-time"})
        decision = guard.assess_gateway_start(
            self.home, **SESSION1_USER, alive=lambda pid: True,
            process_start_time=lambda pid: 42, session_of=lambda pid: 1)
        self.assertEqual(decision["cleared"], ["gateway.pid"])
        self.assertFalse((self.home / "gateway.pid").exists())
        self.assertTrue(decision["allowed"])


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
                                             ancestor_probe=lambda: ()))

    def test_in_ssh_session_sshd_ancestors_true(self):
        self.assertTrue(guard.in_ssh_session({}, ancestor_probe=lambda: ("powershell.exe", "sshd-session.exe")))
        self.assertTrue(guard.in_ssh_session({}, ancestor_probe=lambda: ("sshd.exe",)))
        self.assertFalse(guard.in_ssh_session({}, ancestor_probe=lambda: ("explorer.exe", "pythonw.exe")))
        self.assertFalse(guard.in_ssh_session({}, ancestor_probe=lambda: (_ for _ in ()).throw(OSError("probe failed"))))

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

    def test_linux_ssh_also_refused(self):
        self.assertIsNone(guard.gateway_spawn_refusal(platform="linux", ssh_session=False))
        self.assertEqual(guard.gateway_spawn_refusal(platform="linux", ssh_session=True),
                         guard.REASON_SSH_SESSION)


if __name__ == "__main__":
    unittest.main()
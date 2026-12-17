"""Round 4 Unreal regressions. Run with python3 tests/test_r4_u.py."""
import json
import unittest
from unittest.mock import patch

from test_r3_u import D, TMP, NOW, NOHEALTH, make_cfg, states3, st


class UnrealTests(unittest.TestCase):
    def test_retry(self):
        shared = TMP / "shared"
        state = TMP / "state.json"
        jobs = {key: dict(id=key, title="Menu", kind="coding", state="queued", difficulty="easy")
                for key in ("game", "docs", "finished")}
        jobs["finished"]["state"] = "done"
        state.write_text(json.dumps({"jobs": jobs}), encoding="utf-8")
        with patch.multiple(D, STATEF=state, SHARED=shared, JOBS_LOCAL=TMP / "local", _STATE_JOBS=None):
            d = D.D()
            d.save()
            def saved():
                return json.loads(state.read_text(encoding="utf-8"))["jobs"]
            self.assertNotIn("unreal", saved()["game"])
            self.assertEqual(saved()["finished"].get("unreal_pending"), None)
            d = D.D()
            devices = states3(nuc=st(90))
            d.device_states = lambda *_: devices
            def pick(key):
                return d.route_job(make_cfg(), d.jobs[key], NOW, NOHEALTH)["device"]
            self.assertEqual(pick("game"), "scar")
            devices["scar"] = st(90)
            self.assertEqual(pick("game"), "acer")
            devices["scar"] = st(50)
            for key, body in (("game", "Open MyGame.uproject"), ("docs", "Write docs")):
                (shared / key).mkdir(parents=True, exist_ok=True)
                (shared / key / "brief.md").write_text(body, encoding="utf-8")
            self.assertEqual(pick("game"), "scar")
            self.assertEqual(pick("docs"), "acer")
            self.assertIs(saved()["game"]["unreal"], True)
            self.assertIs(saved()["docs"]["unreal"], False)

    def test_parents_and_warnings(self):
        jobs = {"live": {"unreal": True}, "self": {"parent": "self"},
                "a": {"parent": "b"}, "b": {"parent": "a"}}
        with patch.multiple(D, _STATE_JOBS=jobs, _UNREAL_WARNED=set()), patch.object(D, "log") as log:
            with patch.object(D, "lj", return_value={"jobs": {"live": {"unreal": False}}}) as read:
                self.assertTrue(D.is_unreal_job({}, "live"))
                self.assertFalse(D.is_unreal_job({}, "self"))
                self.assertFalse(D.is_unreal_job({}, "a"))
                read.assert_not_called()
            with patch.object(D, "lj", return_value={}):
                for _ in range(3):
                    self.assertFalse(D.is_unreal_job({}, "missing"))
                    self.assertTrue(D.is_unreal_job(dict(id="no", unreal=False, title="UE5")))
                    self.assertFalse(D.is_unreal_job(dict(id="maybe", unreal="maybe")))
            self.assertEqual(log.call_count, 3)
            self.assertIn("missing", log.call_args_list[0].args[0])

    def test_markers(self):
        for title in ("fix_unreal_engine_menu", "unreal_engine_menu", "UnrealEngine5",
                      "unreal-engine5", "unreal projects", "unreal-package", "unreal-packaging"):
            self.assertTrue(D.detect_unreal(title)[0], title)
        for title in ("myUnrealEngineWidget", "unreal results this week", "unreal-packagin"):
            self.assertFalse(D.detect_unreal(title)[0], title)


if __name__ == "__main__":
    unittest.main()

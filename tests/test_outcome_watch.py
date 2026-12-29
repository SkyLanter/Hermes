"""Repo-side tests for the approve-once drift-checking goals watcher (PR #3).

Runs against files in this repo plus temp copies only: no live machine, no
network, no vault or cron writes. Every test points the watcher's env paths at
a temp folder and any check command is a tiny python -c printer.

Usage: python tests/test_outcome_watch.py   (or python -m unittest -v)
"""
import importlib.util
import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
TOOL = ROOT / "scripts" / "outcome_watch.py"
SKILL = ROOT / "skills" / "watched-outcome" / "SKILL.md"
DESIGN = ROOT / "design" / "approve-once-drift-goals.md"

spec = importlib.util.spec_from_file_location("outcome_watch", TOOL)
ow = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ow)

ENV_KEYS = (
    "OUTCOME_WATCH_REGISTRY",
    "OUTCOME_WATCH_QUEUE",
    "OUTCOME_WATCH_DAILY_DIR",
    "OUTCOME_WATCH_LOG",
    "OUTCOME_WATCH_HOME",
    "OUTCOME_WATCH_VAULT",
)


def clean_env(**extra):
    env = dict(os.environ)
    for key in ENV_KEYS:
        env.pop(key, None)
    env.update(extra)
    return env


class WatcherCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.registry = self.dir / "watched-outcomes.json"
        self.queue = self.dir / "BOSS-QUEUE.md"
        self.daily = self.dir / "01-DAILY"
        self.log = self.dir / "logs" / "outcome-watch.log"
        self.project = self.dir / "project"
        self.project.mkdir()
        self.env = {
            "OUTCOME_WATCH_REGISTRY": str(self.registry),
            "OUTCOME_WATCH_QUEUE": str(self.queue),
            "OUTCOME_WATCH_DAILY_DIR": str(self.daily),
            "OUTCOME_WATCH_LOG": str(self.log),
        }

    def run_tool(self, *args, env=None):
        e = clean_env()
        e.update(env or self.env)
        return subprocess.run([sys.executable, str(TOOL), *args], capture_output=True, text=True, env=e)

    def cmd_code(self, code):
        import hashlib
        py = sys.executable.replace("\\", "/")
        name = "metric_" + hashlib.sha1(code.encode("utf-8")).hexdigest()[:10] + ".py"
        script = self.project / name
        script.write_text(code + "\n", encoding="utf-8")
        return " ".join(shlex.quote(a) for a in (py, str(script).replace("\\", "/")))

    def cmd_print(self, text):
        return self.cmd_code(f"print({text!r})")

    def goal(self, **over):
        g = {
            "id": "tests-green",
            "goal": "Keep the tests green",
            "metric": self.cmd_print("0"),
            "target": 0,
            "most": True,
            "keep": True,
            "folder": str(self.project),
            "budget": 0,
            "approved": True,
            "timeout_s": 60,
            "drift_streak": 0,
            "fix_ref": "",
        }
        g.update(over)
        if "approval" not in over:
            g["approval"] = ow.fingerprint(g)
        return g

    def write_goals(self, goals):
        self.registry.parent.mkdir(parents=True, exist_ok=True)
        self.registry.write_text(json.dumps(goals, indent=2), encoding="utf-8")

    def read_goals(self):
        return json.loads(self.registry.read_text(encoding="utf-8"))

    def queue_lines(self):
        if not self.queue.exists():
            return []
        return self.queue.read_text(encoding="utf-8").splitlines()

    def daily_files(self):
        if not self.daily.exists():
            return []
        return sorted(self.daily.glob("*.md"))

    def log_text(self):
        if not self.log.exists():
            return ""
        return self.log.read_text(encoding="utf-8")


class FingerprintTests(unittest.TestCase):
    def base(self):
        return {
            "id": "g",
            "goal": "Goal text",
            "metric": "python -c print(0)",
            "target": 0,
            "most": True,
            "keep": True,
            "folder": "C:/p",
            "budget": 0,
        }

    def test_fingerprint_is_stable_and_binds_each_of_the_six_terms(self):
        g = self.base()
        fp = ow.fingerprint(g)
        self.assertEqual(len(fp), 16)
        self.assertEqual(fp, ow.fingerprint(dict(g)))
        # non-bound fields never change the yes
        for key, val in (("goal", "Changed wording"), ("id", "other"), ("approved", False), ("note", "x")):
            self.assertEqual(fp, ow.fingerprint({**g, key: val}), key)
        # each bound term breaks the yes
        changes = {
            "metric": "python -c print(1)",
            "target": 5,
            "most": False,
            "keep": False,
            "folder": "C:/other",
            "budget": 100,
            "timeout_s": 9,
        }
        for key, val in changes.items():
            self.assertNotEqual(fp, ow.fingerprint({**g, key: val}), key)

    def test_fingerprint_normalizes_equivalent_numbers_and_flags(self):
        g = self.base()
        self.assertEqual(ow.fingerprint(g), ow.fingerprint({**g, "target": 0.0, "budget": 0.0}))
        g2 = dict(g)
        g2.pop("keep")
        g3 = dict(g)
        g3.pop("budget")
        self.assertEqual(ow.fingerprint(g3), ow.fingerprint(g))
        self.assertNotEqual(ow.fingerprint(g2), ow.fingerprint(g))

    def test_fingerprint_cli_prints_object_list_and_stdin(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        g = {**self.base(), "target": 3, "most": False}
        obj = d / "goal.json"
        obj.write_text(json.dumps(g), encoding="utf-8")
        r = subprocess.run([sys.executable, str(TOOL), "fingerprint", str(obj)], capture_output=True, text=True)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, ow.fingerprint(g)))
        r = subprocess.run([sys.executable, str(TOOL), "fingerprint", "-"], input=json.dumps([g, {**g, "id": "h"}]), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)
        self.assertIn("g\t" + ow.fingerprint(g), r.stdout)
        self.assertIn("h\t" + ow.fingerprint({**g, "id": "h"}), r.stdout)
        r = subprocess.run([sys.executable, str(TOOL), "fingerprint", "-"], input="{not json", capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        r = subprocess.run([sys.executable, str(TOOL), "bogus"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)


class PathTests(unittest.TestCase):
    def test_default_paths_are_the_staged_live_targets(self):
        saved = {k: os.environ.pop(k, None) for k in ENV_KEYS}
        try:
            p = ow.paths()
        finally:
            for k, v in saved.items():
                if v is not None:
                    os.environ[k] = v
        vault = Path(r"C:\Users\skyla\Documents\HermesVault")
        home = Path(r"C:\hermes\home")
        self.assertEqual(os.path.normcase(str(p["registry"])), os.path.normcase(str(vault / "06-SYSTEM" / "watched-outcomes.json")))
        self.assertEqual(os.path.normcase(str(p["queue"])), os.path.normcase(str(vault / "Hermes" / "BOSS-QUEUE.md")))
        self.assertEqual(os.path.normcase(str(p["daily_dir"])), os.path.normcase(str(vault / "01-DAILY")))
        self.assertEqual(os.path.normcase(str(p["log"])), os.path.normcase(str(home / "cache" / "scratch" / "outcome-watch.log")))


class ApprovalTests(WatcherCase):
    def test_unapproved_goal_never_runs_and_marks_needs_approval(self):
        g = self.goal(approved=False, metric=self.cmd_code(
            "import pathlib;pathlib.Path('ran.txt').write_text('x',encoding='utf-8');print(0)"))
        self.write_goals([g])
        r = self.run_tool()
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "")
        self.assertFalse((self.project / "ran.txt").exists())
        self.assertTrue(self.read_goals()[0]["needs_approval"])
        self.assertIn("tests-green: needs approval, skipped", self.log_text())
        self.assertFalse(self.queue.exists())
        self.assertEqual(self.daily_files(), [])

    def test_editing_any_bound_term_breaks_the_single_yes(self):
        marker_code = "import pathlib;pathlib.Path('ran.txt').write_text('x',encoding='utf-8');print(0)"
        edits = {
            "metric": self.cmd_code("import pathlib;pathlib.Path('ran2.txt').write_text('x',encoding='utf-8');print(0)"),
            "target": 5,
            "most": False,
            "keep": False,
            "folder": str(self.project / "missing"),
            "budget": 50,
        }
        for key, val in edits.items():
            with self.subTest(key=key):
                sub = tempfile.TemporaryDirectory()
                self.addCleanup(sub.cleanup)
                d = Path(sub.name)
                env = {
                    "OUTCOME_WATCH_REGISTRY": str(d / "r.json"),
                    "OUTCOME_WATCH_QUEUE": str(d / "q.md"),
                    "OUTCOME_WATCH_DAILY_DIR": str(d / "daily"),
                    "OUTCOME_WATCH_LOG": str(d / "log.txt"),
                }
                g = self.goal(metric=self.cmd_code(marker_code))
                g[key] = val
                (d / "r.json").write_text(json.dumps([g]), encoding="utf-8")
                r = self.run_tool(env=env)
                self.assertEqual(r.returncode, 0)
                self.assertFalse((self.project / "ran.txt").exists())
                self.assertFalse((self.project / "ran2.txt").exists())
                saved = json.loads((d / "r.json").read_text(encoding="utf-8"))
                self.assertTrue(saved[0]["needs_approval"], key)
                self.assertFalse((d / "q.md").exists(), key)

    def test_reapproving_with_new_fingerprint_runs_again(self):
        g = self.goal(metric=self.cmd_code(
            "import pathlib;pathlib.Path('ran.txt').write_text('x',encoding='utf-8');print(0)"))
        g["target"] = 1
        self.write_goals([g])
        self.run_tool()
        self.assertFalse((self.project / "ran.txt").exists())
        g["approval"] = ow.fingerprint(g)
        self.write_goals([g])
        self.run_tool()
        self.assertTrue((self.project / "ran.txt").exists())
        self.assertFalse(self.read_goals()[0]["needs_approval"])


class RunTests(WatcherCase):
    def test_in_range_run_is_quiet_and_updates_state(self):
        g = self.goal()
        self.write_goals([g])
        r = self.run_tool()
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        saved = self.read_goals()[0]
        self.assertEqual(saved["last_value"], 0.0)
        self.assertEqual(saved["last_error"], "")
        self.assertEqual(saved["drift_streak"], 0)
        self.assertFalse(saved["needs_approval"])
        self.assertTrue(saved["last_check"].endswith("PT"))
        self.assertFalse(self.queue.exists())
        self.assertEqual(self.daily_files(), [])
        self.assertIn("tests-green", self.log_text())

    def test_one_drift_look_opens_nothing(self):
        g = self.goal(metric=self.cmd_print("5"))
        self.write_goals([g])
        self.run_tool()
        saved = self.read_goals()[0]
        self.assertEqual(saved["drift_streak"], 1)
        self.assertEqual(saved["fix_ref"], "")
        self.assertFalse(self.queue.exists())
        self.assertEqual(self.daily_files(), [])

    def test_two_drift_looks_open_exactly_one_fix_row_and_one_daily_line(self):
        g = self.goal(metric=self.cmd_print("5"))
        self.write_goals([g])
        self.run_tool()
        self.assertFalse(self.queue.exists())
        self.run_tool()
        lines = self.queue_lines()
        self.assertEqual(len(lines), 1)
        row = lines[0]
        self.assertTrue(row.startswith("- [ ] outcome-watch-tests-green: Keep the tests green"))
        self.assertIn("gives 5", row)
        self.assertIn("approved target <= 0", row)
        self.assertIn("keep it there", row)
        self.assertIn(f"folder `{self.project}`", row)
        self.assertIn("Open one fix job through the normal handoff path. Do not change what is measured.", row)
        saved = self.read_goals()[0]
        self.assertEqual(saved["fix_ref"], "outcome-watch-tests-green")
        self.assertEqual(saved["drift_streak"], 2)
        dailies = self.daily_files()
        self.assertEqual(len(dailies), 1)
        text = dailies[0].read_text(encoding="utf-8")
        self.assertIn("- Watched outcome tests-green drifted (value 5); fix row outcome-watch-tests-green queued locally.", text)

    def test_more_drift_looks_never_open_a_second_row(self):
        g = self.goal(metric=self.cmd_print("5"))
        self.write_goals([g])
        for _ in range(4):
            r = self.run_tool()
            self.assertEqual(r.returncode, 0)
        self.assertEqual(len(self.queue_lines()), 1)
        dailies = self.daily_files()
        self.assertEqual(len(dailies), 1)
        self.assertEqual(dailies[0].read_text(encoding="utf-8").count("Watched outcome"), 1)
        self.assertEqual(self.read_goals()[0]["drift_streak"], 4)

    def test_back_in_range_keeps_fix_ref_and_no_new_row(self):
        self.write_goals([self.goal(metric=self.cmd_print("5"))])
        self.run_tool()
        self.run_tool()
        saved = self.read_goals()
        saved[0]["metric"] = self.cmd_print("0")
        saved[0]["approval"] = ow.fingerprint(saved[0])
        self.write_goals(saved)
        self.run_tool()
        state = self.read_goals()[0]
        self.assertEqual(state["drift_streak"], 0)
        self.assertEqual(state["fix_ref"], "outcome-watch-tests-green")
        self.assertIn("tests-green: back in range, existing fix ref kept outcome-watch-tests-green", self.log_text())
        self.assertEqual(len(self.queue_lines()), 1)
        state["metric"] = self.cmd_print("5")
        state["approval"] = ow.fingerprint(state)
        self.write_goals([state])
        self.run_tool()
        self.run_tool()
        self.assertEqual(len(self.queue_lines()), 1)
        self.assertEqual(self.read_goals()[0]["fix_ref"], "outcome-watch-tests-green")

    def test_failed_check_resets_streak_and_never_opens_a_row(self):
        self.write_goals([self.goal(metric=self.cmd_print("5"))])
        self.run_tool()
        self.assertEqual(self.read_goals()[0]["drift_streak"], 1)
        self.write_goals([self.goal(metric=self.cmd_code("import sys;sys.exit(3)"))])
        r = self.run_tool()
        self.assertEqual(r.returncode, 0)
        saved = self.read_goals()[0]
        self.assertEqual(saved["drift_streak"], 0)
        self.assertEqual(saved["last_error"], "check exit 3")
        self.assertFalse(self.queue.exists())
        self.assertIn("tests-green: check exit 3", self.log_text())
        # one drift look after the failure is only a streak of one
        self.write_goals([self.goal(metric=self.cmd_print("5"))])
        self.run_tool()
        self.assertEqual(self.read_goals()[0]["drift_streak"], 1)
        self.assertFalse(self.queue.exists())

    def test_bad_output_is_an_error_and_not_a_drift(self):
        cases = [
            (self.cmd_print("abc"), "check printed not a number"),
            (self.cmd_print("nan"), "check printed not a number"),
            (self.cmd_print("inf"), "check printed not a number"),
            (self.cmd_code("pass"), "check printed no number"),
        ]
        for metric, message in cases:
            with self.subTest(message=message, metric=metric):
                self.write_goals([self.goal(metric=metric)])
                r = self.run_tool()
                self.assertEqual(r.returncode, 0)
                saved = self.read_goals()[0]
                self.assertEqual(saved["last_error"], message)
                self.assertEqual(saved["drift_streak"], 0)
                self.assertFalse(self.queue.exists())

    def test_last_non_blank_line_is_the_value(self):
        cases = [
            ("noise\n7", 7.0),
            ("1,234", 1234.0),
            ("-2.5", -2.5),
            ("start\n  +4.25  \n\n", 4.25),
        ]
        for text, value in cases:
            with self.subTest(text=text):
                self.write_goals([self.goal(metric=self.cmd_print(text), target=100)])
                self.run_tool()
                saved = self.read_goals()[0]
                self.assertEqual(saved["last_error"], "")
                self.assertEqual(saved["last_value"], value)

    def test_at_least_direction_when_most_is_false(self):
        g = self.goal(metric=self.cmd_print("5"), target=10, most=False, keep=False)
        self.assertTrue(ow.is_drift(g, 5))
        self.assertFalse(ow.is_drift(g, 12))
        self.write_goals([g])
        self.run_tool()
        self.run_tool()
        lines = self.queue_lines()
        self.assertEqual(len(lines), 1)
        self.assertIn("approved target >= 10", lines[0])
        self.assertIn("gives 5", lines[0])
        self.assertNotIn("keep it there", lines[0])

    def test_check_runs_inside_the_goal_folder(self):
        (self.project / "ok.txt").write_text("yes", encoding="utf-8")
        code = "import os;print(0 if os.path.exists('ok.txt') else 9)"
        self.write_goals([self.goal(metric=self.cmd_code(code))])
        self.run_tool()
        saved = self.read_goals()[0]
        self.assertEqual(saved["last_value"], 0.0)
        self.assertEqual(saved["drift_streak"], 0)

    def test_queue_append_preserves_existing_rows_byte_for_byte(self):
        old = "- [ ] keep me\n- [x] done row"
        self.queue.write_bytes(old.encode("utf-8"))
        self.write_goals([self.goal(metric=self.cmd_print("5"))])
        self.run_tool()
        self.run_tool()
        raw = self.queue.read_bytes().decode("utf-8")
        self.assertTrue(raw.startswith(old + "\n"))
        self.assertEqual(raw.count("- [ ] outcome-watch-tests-green:"), 1)
        self.assertEqual(raw.count("keep me"), 1)
        self.assertEqual(raw.count("done row"), 1)

    def test_missing_registry_is_a_silent_noop(self):
        r = self.run_tool()
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        self.assertFalse(self.queue.exists())
        self.assertIn("registry missing, nothing to watch", self.log_text())

    def test_invalid_registry_returns_1(self):
        self.registry.write_text("{broken", encoding="utf-8")
        r = self.run_tool()
        self.assertEqual(r.returncode, 1)
        self.assertIn("registry unreadable", self.log_text())
        self.registry.write_text('{"id": "x"}', encoding="utf-8")
        r = self.run_tool()
        self.assertEqual(r.returncode, 1)
        self.assertIn("registry is not a list", self.log_text())

    def test_entry_without_id_is_skipped_and_good_entry_still_runs(self):
        bad = self.goal(id="")
        good = self.goal(metric=self.cmd_print("2"))
        self.write_goals([bad, good])
        r = self.run_tool()
        self.assertEqual(r.returncode, 0)
        self.assertIn("skipped entry with no id", self.log_text())
        self.assertEqual(self.read_goals()[1]["last_value"], 2.0)

    def test_missing_folder_and_missing_metric_are_errors(self):
        self.write_goals([self.goal(id="nofolder", folder=str(self.project / "nope"))])
        self.run_tool()
        saved = self.read_goals()[0]
        self.assertEqual(saved["last_error"], f"folder missing: {self.project / 'nope'}")
        self.assertEqual(saved["drift_streak"], 0)
        self.assertFalse(self.queue.exists())
        self.write_goals([self.goal(id="nometric", metric="")])
        self.run_tool()
        self.assertEqual(self.read_goals()[0]["last_error"], "no metric")

    def test_bad_target_is_an_error_not_a_crash(self):
        g = self.goal(target="abc")
        self.write_goals([g])
        r = self.run_tool()
        self.assertEqual(r.returncode, 0)
        saved = self.read_goals()[0]
        self.assertEqual(saved["last_error"], "bad target")
        self.assertEqual(saved["drift_streak"], 0)
        self.assertFalse(self.queue.exists())

    def test_stdout_stays_empty_even_when_drift_is_opened(self):
        self.write_goals([self.goal(metric=self.cmd_print("5"))])
        r1 = self.run_tool()
        r2 = self.run_tool()
        self.assertEqual((r1.stdout, r1.stderr, r2.stdout, r2.stderr), ("", "", "", ""))


class ReviewFixTests(WatcherCase):
    def test_backslash_path_metric_keeps_its_backslashes(self):
        # Review P2: shlex.split in POSIX mode ate Windows backslashes in a metric command.
        py = sys.executable.replace("/", "\\")
        script = self.project / "metric_bs.py"
        script.write_text("print(0)\n", encoding="utf-8")
        g = self.goal(metric=py + " " + str(script).replace("/", "\\"))
        self.write_goals([g])
        r = self.run_tool()
        self.assertEqual(r.returncode, 0)
        saved = self.read_goals()[0]
        self.assertEqual(saved["last_value"], 0.0, saved.get("last_error", ""))
        args = ow.split_command(py + " script.py")
        self.assertEqual(args[0], py)
        self.assertIn("\\", args[0])

    def test_newlines_in_goal_text_never_split_the_queue_row(self):
        g = self.goal(metric=self.cmd_print("5"), goal="Line one\nLine two\r\n- [ ] fake row")
        self.write_goals([g])
        self.run_tool()
        self.run_tool()
        lines = self.queue_lines()
        self.assertEqual(len(lines), 1, lines)
        self.assertNotIn("\r", lines[0])
        self.assertIn("Line one Line two - [ ] fake row", lines[0])

    def test_one_watcher_at_a_time_lock(self):
        self.write_goals([self.goal()])
        lock = self.registry.with_name(self.registry.name + ".lock")
        lock.write_text("99999", encoding="utf-8")
        r = self.run_tool()
        self.assertEqual(r.returncode, 1)
        self.assertIn("another run holds the lock, skipped", self.log_text())
        # a lock left by a crashed run (older than 10 minutes) is taken over and removed after the run
        old = time.time() - 3600
        os.utime(lock, (old, old))
        r = self.run_tool()
        self.assertEqual(r.returncode, 0)
        self.assertFalse(lock.exists())

    def test_pacific_fallback_dst_boundaries_are_utc(self):
        fb = ow.PacificFallback()
        n = datetime(2026, 3, 8, 9, 59, tzinfo=timezone.utc).astimezone(fb)
        self.assertEqual((n.hour, n.utcoffset()), (1, timedelta(hours=-8)))
        n = datetime(2026, 3, 8, 10, 0, tzinfo=timezone.utc).astimezone(fb)
        self.assertEqual((n.hour, n.utcoffset()), (3, timedelta(hours=-7)))
        n = datetime(2026, 11, 1, 8, 59, tzinfo=timezone.utc).astimezone(fb)
        self.assertEqual((n.hour, n.utcoffset()), (1, timedelta(hours=-7)))
        # 09:00 UTC is the first 01:00 PST (the repeated hour); one hour later is unambiguous
        n = datetime(2026, 11, 1, 10, 0, tzinfo=timezone.utc).astimezone(fb)
        self.assertEqual((n.hour, n.utcoffset()), (2, timedelta(hours=-8)))
        self.assertFalse(fb._dst_utc(datetime(2026, 11, 1, 9, 0)))
        self.assertTrue(fb._dst_utc(datetime(2026, 11, 1, 8, 59, 59)))
        self.assertEqual(fb.tzname(datetime(2026, 7, 1, tzinfo=fb)), "PDT")
        self.assertEqual(fb.tzname(datetime(2026, 1, 1, tzinfo=fb)), "PST")


class DocTests(unittest.TestCase):
    def test_skill_and_design_files_exist_with_the_required_rules(self):
        self.assertTrue(TOOL.exists())
        self.assertTrue(SKILL.exists())
        self.assertTrue(DESIGN.exists())
        skill = SKILL.read_text(encoding="utf-8")
        for needle in (
            "name: watched-outcome",
            "outcome_watch.py",
            "approves it once",
            "fingerprint",
            "Two consecutive out-of-range looks open one fix row",
            "No second fix opens while `fix_ref` is set",
            "no_agent=True",
            "deliver=local",
            "never starts a NUC 1 worker",
            "SOUL.md is never modified",
        ):
            self.assertIn(needle, skill)
        design = DESIGN.read_text(encoding="utf-8")
        for needle in ("outcome_watch.py", "fingerprint", "staged", "no live change", "test_outcome_watch.py"):
            self.assertIn(needle.lower(), design.lower())

    def test_no_placeholder_or_secret_like_text_in_the_new_files(self):
        placeholder = "." + "todo"
        secretish = ("s" + "k-", "ghp" + "_", "xoxb" + "-", "AI" + "za", "AK" + "IA", "HF" + "_",
                     "PRIVATE" + " KEY", "password" + "=", "api_key" + " =")
        for path in (TOOL, SKILL, DESIGN, HERE / "test_outcome_watch.py"):
            text = path.read_text(encoding="utf-8")
            self.assertFalse(placeholder in text, path.name)
            for pat in secretish:
                self.assertFalse(pat in text, f"{path.name}: {pat}")


class MetricGuardTests(unittest.TestCase):
    def test_metric_must_be_one_plain_read_only_command(self):
        for bad in ("rm -rf tmp", "curl https://example.com", "git push origin HEAD",
                    "git -C . push --force", "echo 0", "python -c print(0)",
                    "python x.py && echo 0", "env rm -rf /tmp/x", "powershell -enc abc", "cat x"):
            self.assertFalse(ow.check_metric_command(bad)[0], bad)
        for good in ("python check.py", "python -m unittest tests.test_x", "cargo test"):
            self.assertTrue(ow.check_metric_command(good)[0], good)

    def test_lock_default_stale_exceeds_default_measure_timeout(self):
        import inspect
        defaults = inspect.signature(ow.acquire_lock).parameters["stale_s"].default
        self.assertTrue(defaults is None or defaults > 600)

    def test_metric_guard_refuses_wrappers_aliases_and_writes(self):
        for bad in ("python -m http.server 80", "test -e", "python -Bc \"print(1)\"",
                    "python3.12 -c \"print(1)\"", "npm.cmd install x", "timeout 5 rm x",
                    "git pull", "git add x", "git worktree remove x", "powershell Remove-Item -Recurse x",
                    "env -u FOO rm -rf x", "bash -lc \"rm x\"", "sh -c pytest", "cmd /c del x",
                    "node --eval 1", "python -m pip install evil", "python -m venv .v"):
            self.assertFalse(ow.check_metric_command(bad)[0], bad)
        for good in ("python -m pytest -q tests/test_x.py", "python scripts/score.py", "pytest -q",
                     "npm test", "git diff --exit-code HEAD", "python -m unittest tests.test_x"):
            self.assertTrue(ow.check_metric_command(good)[0], good)


class ReviewFix2Tests(WatcherCase):
    def test_nan_target_is_an_error_not_a_drift(self):
        self.write_goals([self.goal(target="nan")])
        r = self.run_tool()
        self.assertEqual(r.returncode, 0, r.stderr)
        g = self.read_goals()[0]
        self.assertIn("bad target", g.get("last_error", ""))
        self.assertEqual(g.get("drift_streak", 0), 0)

    def test_lock_owned_by_another_pid_is_not_released(self):
        lock = self.registry.with_name(self.registry.name + ".lock")
        lock.write_text("99999:abc", encoding="utf-8")
        ow.release_lock(lock)
        self.assertTrue(lock.exists())
        lock.write_text(f"{os.getpid()}:abc", encoding="utf-8")
        ow.release_lock(lock)
        self.assertFalse(lock.exists())

    def test_goal_added_while_measuring_is_kept_and_watcher_fields_merge(self):
        # The metric script adds a second goal to the registry while the first is being measured.
        add = ("import json, pathlib\n"
               "p = pathlib.Path(r'" + str(self.registry) + "')\n"
               "goals = json.loads(p.read_text(encoding='utf-8'))\n"
               "if len(goals) == 1:\n"
               "    goals.append({'id': 'new-goal', 'goal': 'added mid run', 'metric': 'x', 'target': 1})\n"
               "    p.write_text(json.dumps(goals, indent=2), encoding='utf-8')\n"
               "print(0)\n")
        self.write_goals([self.goal(metric=self.cmd_code(add))])
        r = self.run_tool()
        self.assertEqual(r.returncode, 0, r.stderr)
        goals = self.read_goals()
        ids = [g.get("id") for g in goals]
        self.assertIn("new-goal", ids)
        first = [g for g in goals if g.get("id") == "tests-green"][0]
        self.assertEqual(first.get("last_value"), 0.0)

    def test_reapproved_goal_is_not_overwritten_by_the_run(self):
        # Boss re-approves with a new target while the run is measuring: the run must not write
        # its old computed state over Boss's entry.
        change = ("import json, pathlib\n"
                  "p = pathlib.Path(r'" + str(self.registry) + "')\n"
                  "goals = json.loads(p.read_text(encoding='utf-8'))\n"
                  "if goals[0].get('target') == 0:\n"
                  "    goals[0]['target'] = 5\n"
                  "    p.write_text(json.dumps(goals, indent=2), encoding='utf-8')\n"
                  "print(0)\n")
        self.write_goals([self.goal(metric=self.cmd_code(change))])
        r = self.run_tool()
        self.assertEqual(r.returncode, 0, r.stderr)
        g = self.read_goals()[0]
        self.assertEqual(g.get("target"), 5)
        self.assertNotIn("last_value", g)


class MetricNumberTests(unittest.TestCase):
    def test_number_re_accepts_scientific_and_percent(self):
        for good in ("42", "-3.5", "1,234.5", ".5", "1e3", "1.5e-2", "12.5%"):
            self.assertTrue(ow.NUMBER_RE.fullmatch(good), good)
        for bad in ("abc", "nan", "inf", "1 2", ""):
            self.assertFalse(ow.NUMBER_RE.fullmatch(bad), bad)

    def test_measure_parses_scientific_and_percent(self):
        import tempfile
        d = tempfile.mkdtemp(prefix="ow_num_")
        script = Path(d) / "m.py"
        script.write_text("print('1e3')\n", encoding="utf-8")
        g = {"metric": "python m.py", "folder": d}
        self.assertEqual(ow.measure(g), 1000.0)
        script.write_text("print('12.5%')\n", encoding="utf-8")
        self.assertEqual(ow.measure(g), 12.5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
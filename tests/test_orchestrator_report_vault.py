#!/usr/bin/env python3
"""Tests for orchestrator report-to-vault: blocked/finished notices go to the vault note, no chat payload.

Run: python -m unittest discover -s tests -p "test_orchestrator_report_vault.py" -v
"""
import datetime, importlib.util, json, re, sys, tempfile, types, unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "orchestrator"
ORCH = SRC / "orchestrator.py"
LINE_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2} PT \| W-[A-Za-z0-9_-]+ \| (?:blocked|finished) \| .+$")


def load_orchestrator():
    """orchestrator.py imports review_gate, which is not shipped beside it; stub it without leaking into other tests."""
    if "orch_report_vault_mod" in sys.modules:
        return sys.modules["orch_report_vault_mod"]
    gate, runner = types.ModuleType("review_gate"), types.ModuleType("review_runner")
    gate.sticky = lambda plan: False
    gate.reason = lambda plan: ""
    gate.filter_reports = lambda plan, reports, cfg, name: reports
    gate.load_settings = lambda path: None
    old = {k: sys.modules.get(k) for k in ("review_gate", "review_runner")}
    old_path = list(sys.path)
    sys.modules["review_gate"], sys.modules["review_runner"] = gate, runner
    sys.path.insert(0, str(SRC))
    try:
        spec = importlib.util.spec_from_file_location("orch_report_vault_mod", ORCH)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        sys.path[:] = old_path
        for k, v in old.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
    sys.modules["orch_report_vault_mod"] = mod
    return mod


o = load_orchestrator()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.od = self.root / "orchestrator"
        self.od.mkdir(parents=True)
        self.note = self.root / "vault" / "03-NOTES" / "HERMES-ORCH-REPORT.md"
        self.addCleanup(self.tmp.cleanup)

    def plan(self, wid, state, note="", decided_at="2030-01-01T00:00:00"):
        (self.od / "plans").mkdir(exist_ok=True)
        body = {"work_id": wid, "goal": "job " + wid, "label": "job " + wid, "state": state, "note": note,
                "count": 0, "briefs": [], "decided_at": decided_at}
        (self.od / "plans" / f"{wid}.json").write_text(json.dumps(body), encoding="utf-8")


class Tests(Base):
    def test_line_format_mapping_and_pt_time(self):
        when = datetime.datetime(2026, 12, 26, 14, 5, tzinfo=o.PT)
        self.assertEqual(o.report_line("W-20261226-111103-c1af3e", "done", "PR opened", when=when),
                         "2026-12-26 14:05 PT | W-20261226-111103-c1af3e | finished | PR opened")
        self.assertEqual(o.report_line("W-1", "blocked", "piece 1 did not finish", when=when),
                         "2026-12-26 14:05 PT | W-1 | blocked | piece 1 did not finish")
        self.assertIn("| finished |", o.report_line("W-1", "already-done", "x", when=when))
        self.assertIn("| blocked |", o.report_line("W-1", "rejected", "bad instruction", when=when))
        self.assertEqual(o.report_line("W-1", "pr_opened", "#5 x: y", when=when), "")
        # 22:30 UTC is 14:30 PT at UTC-8.
        utc = datetime.datetime(2026, 12, 26, 22, 30, tzinfo=datetime.timezone.utc)
        self.assertTrue(o.report_line("W-1", "done", "ok", when=utc).startswith("2026-12-26 14:30 PT | W-1 | finished | ok"))
        self.assertTrue(LINE_RE.match(o.report_line("W-1", "blocked", "x", when=when)))

    def test_default_note_path_and_override(self):
        self.assertEqual(str(o.report_note_path(self.od)).replace("\\", "/"),
                         "C:/Users/skyla/Documents/HermesVault/03-NOTES/HERMES-ORCH-REPORT.md")
        (self.od / "report-note.txt").write_text("C:/tmp/other-note.md\n", encoding="utf-8")
        self.assertEqual(str(o.report_note_path(self.od)).replace("\\", "/"), "C:/tmp/other-note.md")

    def test_queue_report_appends_one_plain_line_and_dedupes(self):
        self.assertTrue(o.queue_report(self.od, "W-20261226-111103-c1af3e", "blocked", "piece 1 did not finish", note=self.note))
        self.assertFalse(o.queue_report(self.od, "W-20261226-111103-c1af3e", "blocked", "piece 1 did not finish", note=self.note))
        lines = self.note.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        self.assertTrue(LINE_RE.match(lines[0]), lines[0])
        self.assertIn("W-20261226-111103-c1af3e | blocked | piece 1 did not finish", lines[0])
        self.assertFalse((self.od / "reports").exists())

    def test_send_reports_writes_note_and_emits_no_chat_payload(self):
        self.plan("W-DONE", "done")
        self.plan("W-BLOCKED", "blocked", note="manager could not plan it: boom")
        self.plan("W-OLD", "done", decided_at="2020-01-01T00:00:00")
        (self.od / "notify.json").write_text(json.dumps({"python": "x", "chat": "y"}), encoding="utf-8")
        calls = []
        real_run = o.subprocess.run
        o.subprocess.run = lambda *a, **k: calls.append(a) or (_ for _ in ()).throw(AssertionError("chat send attempted"))
        self.addCleanup(lambda: setattr(o.subprocess, "run", real_run))
        logs = []
        o.send_reports(self.root, logs.append, note=self.note)
        o.send_reports(self.root, logs.append, note=self.note)  # dedupe across runs
        self.assertEqual(calls, [])
        self.assertEqual([x for x in logs if "REPORT" in x], [])
        lines = self.note.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2, lines)
        self.assertTrue(all(LINE_RE.match(x) for x in lines), lines)
        states = {x.split(" | ")[1]: x.split(" | ")[2] for x in lines}
        self.assertEqual(states, {"W-DONE": "finished", "W-BLOCKED": "blocked"})
        self.assertIn("planning failed", [x for x in lines if "W-BLOCKED" in x][0])
        self.assertFalse((self.od / "reports").exists())
        self.assertTrue((self.od / "report-since.txt").exists())

    def test_append_creates_missing_folders_and_marker_kept(self):
        self.assertFalse(self.note.parent.exists())
        o.append_report_note(self.note, "2026-12-26 14:05 PT | W-1 | finished | done")
        self.assertEqual(len(self.note.read_text(encoding="utf-8").splitlines()), 1)
        self.assertEqual(o.report_since(self.od), o.report_since(self.od))


if __name__ == "__main__":
    unittest.main()

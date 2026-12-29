r"""Integration test: apply the patch to a real gateway tree and import the patched modules.

The PR does not carry gateway/status.py, gateway/control_socket.py or gateway/run_startup.py
(they live in the deployed hermes-agent tree), so a unit test that mocks the imports can pass
while the real imports are broken. This test finds a hermes-agent tree, copies the three
files into a temp overlay, applies gateway_state_selfheal.patch, then runs a subprocess that
imports the PATCHED gateway.status and gateway.control_socket and asserts:

* _get_process_hermes_home(), _live_pid_from_record(record) and _build_pid_record() exist and
  accept the exact arguments the patched control_socket passes;
* in_memory_runtime_status() exists;
* build_identify_payload() answers served_profiles after gateway_state.json is missing,
  healing the file from the live in-memory snapshot.

The tree comes from HERMES_AGENT_ROOT, then the repo payload dir, then the deployed Windows
path C:\hermes\payload\hermes-agent, and finally the committed stub tree under
fixtures/gateway-tree so hosted CI (no hermes-agent checkout, HERMES_AGENT_ROOT unset) runs the
patched-import tests instead of skipping them. When HERMES_AGENT_ROOT is set but invalid the
test fails.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
PATCH = HERE / "gateway_state_selfheal.patch"
MODULE = HERE.parent / "gateway" / "gateway_state_selfheal.py"
FILES = ("status.py", "control_socket.py", "run_startup.py")
FIXTURE_TREE = HERE / "fixtures" / "gateway-tree"
REAL_TREE_CANDIDATES = [HERE.parent, Path(r"C:\hermes\payload\hermes-agent")]


def _has_gateway_files(root):
    return all((root / "gateway" / name).is_file() for name in FILES)


def find_agent_tree():
    override = os.environ.get("HERMES_AGENT_ROOT")
    if override:
        root = Path(override)
        if _has_gateway_files(root):
            return root
        raise AssertionError(f"HERMES_AGENT_ROOT={override} has no gateway/{list(FILES)}")
    for root in [*REAL_TREE_CANDIDATES, FIXTURE_TREE]:
        if _has_gateway_files(root):
            return root
    return None


PROBE = r"""
import inspect
import json
import os
import sys

from gateway import status as st
from gateway import control_socket as cs
from gateway import gateway_state_selfheal as heal

for name in ("_get_process_hermes_home", "_live_pid_from_record", "_build_pid_record",
             "in_memory_runtime_status"):
    assert callable(getattr(st, name, None)), f"gateway.status.{name} missing"

inspect.signature(st._get_process_hermes_home).bind()
inspect.signature(st._live_pid_from_record).bind({"pid": os.getpid()})
inspect.signature(st._build_pid_record).bind()
inspect.signature(st.in_memory_runtime_status).bind()

record = st._build_pid_record()
for key in ("pid", "hermes_home", "start_time", "argv"):
    assert key in record, f"_build_pid_record() missing {key!r}, read by the startup self-heal"
home = st._get_process_hermes_home()
served = [
    {"home": str(home), "profile_id": "default"},
    {"home": str(home / "profiles" / "hermes-slave"), "profile_id": "hermes-slave"},
]
record["hermes_home"] = str(home)
record["gateway_state"] = "running"
record["served_profiles"] = served
record["updated_at"] = "2026-12-27T21:00:00+00:00"
assert st._live_pid_from_record(record) == os.getpid(), "liveness probe did not accept live record"
st._runtime_status_state = record
state_file = st._get_runtime_status_path()
assert state_file == home / "gateway_state.json", (
    f"_get_runtime_status_path()={state_file} differs from <home>/gateway_state.json={home / 'gateway_state.json'}")
assert heal.state_path(home) == state_file, (
    f"heal.state_path({home})={heal.state_path(home)} != status path {state_file}")
assert not state_file.exists(), "test home must start with no gateway_state.json"

payload = cs.build_identify_payload()
first_ok = payload.get("served_profiles") == served and state_file.exists()

# A valid state file carrying served_profiles: [] is "no usable served set": identify must
# fall through to the proven-live snapshot and backfill the file.
empty_record = dict(record)
empty_record["served_profiles"] = []
state_file.write_text(json.dumps(empty_record), encoding="utf-8")
payload = cs.build_identify_payload()
backfilled = json.loads(state_file.read_text(encoding="utf-8")).get("served_profiles")

report = {
    "served_profiles": payload.get("served_profiles"),
    "expected": served,
    "state_healed": first_ok,
    "empty_list_backfilled": backfilled == served and payload.get("served_profiles") == served,
    "state_path": str(state_file),
    "heal_state_path": str(heal.state_path(home)),
    "has_identify": callable(getattr(cs, "build_identify_payload", None)),
}
print("PROBE_JSON:" + json.dumps(report))
"""


STARTUP_PROBE = r"""
import ast
import json
import logging
import os
import sys
import textwrap
from pathlib import Path

import gateway.status as st

startup_path = Path(os.environ["STARTUP_SRC"])
source = startup_path.read_text(encoding="utf-8")
tree = ast.parse(source)

block = None
for node in ast.walk(tree):
    if isinstance(node, ast.Try):
        for stmt in node.body:
            if isinstance(stmt, ast.ImportFrom) and stmt.module == "gateway.gateway_state_selfheal":
                # get_source_segment strips the first line's indent; restore it so
                # textwrap.dedent removes the method indent from every line.
                block = " " * node.col_offset + ast.get_source_segment(source, node)
                break
    if block:
        break
assert block, "startup self-heal try block not found in patched run_startup.py"
code = compile(textwrap.dedent(block), str(startup_path), "exec")

logger = logging.getLogger("startup-selfheal-test")
records = []


class Capture(logging.Handler):
    def emit(self, record):
        records.append(record)


logger.addHandler(Capture())
logger.setLevel(logging.DEBUG)

state_file = Path(os.environ["HERMES_HOME"]) / "gateway_state.json"


def run_block():
    ns = {"logger": logger, "os": os, "__name__": "startup_selfheal_probe"}
    exec(code, ns)


# 1. Normal start: missing state file is rebuilt from the real status helpers.
assert not state_file.exists(), "temp home must start without gateway_state.json"
run_block()
assert state_file.is_file(), "startup self-heal did not rebuild gateway_state.json"
record = json.loads(state_file.read_text(encoding="utf-8"))
assert record.get("pid") == os.getpid(), record
assert record.get("gateway_state") == "starting", record
assert Path(record.get("hermes_home", "")).resolve() == Path(os.environ["HERMES_HOME"]).resolve(), record
assert record.get("updated_at"), record
assert not any(r.levelno >= logging.WARNING for r in records), [r.getMessage() for r in records]

# 2. Helper drift: _build_pid_record without pid/hermes_home must not raise KeyError or disable
#    the heal; the block falls back to the live pid and the launch home.
state_file.unlink()
original_builder = st._build_pid_record
try:
    st._build_pid_record = lambda: {"argv": ["hermes", "gateway"], "start_time": None}
    run_block()
finally:
    st._build_pid_record = original_builder
assert state_file.is_file(), "startup self-heal silently failed when _build_pid_record lacked pid"
record2 = json.loads(state_file.read_text(encoding="utf-8"))
assert record2.get("pid") == os.getpid(), record2
assert record2.get("gateway_state") == "starting", record2
assert not any(r.levelno >= logging.WARNING for r in records), [r.getMessage() for r in records]
print("STARTUP_PROBE_OK:" + json.dumps({"normal_pid": record["pid"], "drift_pid": record2["pid"]}))
"""


SELFHEAL_FAILURE_PROBE = r"""
import json
import logging
import os

from gateway import status as st
from gateway import control_socket as cs

records = []


class Capture(logging.Handler):
    def emit(self, record):
        records.append(record.getMessage())


cs.logger.addHandler(Capture())
cs.logger.setLevel(logging.WARNING)

home = os.environ["HERMES_HOME"]
st._runtime_status_state = {
    "pid": os.getpid(), "kind": "hermes-gateway", "start_time": 7,
    "hermes_home": home, "gateway_state": "running",
    "served_profiles": [{"home": home, "profile_id": "default"}],
    "updated_at": "2026-12-27T21:00:00+00:00",
}
first = cs.build_identify_payload()
second = cs.build_identify_payload()
warnings = [m for m in records if "self-heal" in m]
print("PROBE_JSON:" + json.dumps({
    "payload_ok": isinstance(first, dict) and isinstance(second, dict),
    "warnings": warnings,
}))
"""


class PatchedGatewayIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tree = find_agent_tree()
        if self.tree is None:
            self.fail("no gateway tree found (real or fixture) and HERMES_AGENT_ROOT is unset")

    def _overlay(self, tmp, selfheal_stub=None):
        overlay = Path(tmp) / "overlay"
        gw = overlay / "gateway"
        gw.mkdir(parents=True)
        for name in FILES:
            shutil.copy2(self.tree / "gateway" / name, gw / name)
        if selfheal_stub is not None:
            (gw / "gateway_state_selfheal.py").write_text(selfheal_stub, encoding="utf-8")
        else:
            shutil.copy2(MODULE, gw / "gateway_state_selfheal.py")
        (gw / "__init__.py").write_text(
            "from pathlib import Path\n"
            f"__path__ = [str(Path(__file__).resolve().parent), {str(self.tree / 'gateway')!r}]\n",
            encoding="utf-8")
        patch_tool = shutil.which("patch")
        if patch_tool:
            applied = subprocess.run(
                [patch_tool, "-p1", "--batch", "-i", str(PATCH)],
                cwd=overlay, capture_output=True, text=True)
        else:
            applied = subprocess.run(
                ["git", "apply", "-p1", str(PATCH)],
                cwd=overlay, capture_output=True, text=True)
        self.assertEqual(applied.returncode, 0,
                         f"patch failed: {applied.stdout}{applied.stderr}")
        return overlay

    def _probe_env(self, overlay, home):
        env = dict(os.environ)
        extra_sites = [
            self.tree.parent / "pm-runtime" / "Lib" / "site-packages",
            self.tree.parent / "venv" / "Lib" / "site-packages",
        ]
        python_path = [str(overlay), str(self.tree)]
        python_path += [str(p) for p in extra_sites if p.is_dir()]
        env["PYTHONPATH"] = os.pathsep.join(python_path)
        env["HERMES_HOME"] = str(home)
        env["NO_PROXY"] = "*"
        return env

    def test_failed_selfheal_import_and_call_log_one_time_warning(self):
        stubs = {
            "missing_module_import": "raise ImportError('gateway_state_selfheal is not deployed')\n",
            "call_signature_drift": (
                "def served_profiles_for_identify(*args, **kwargs):\n"
                "    raise TypeError('served_profiles_for_identify() got an unexpected keyword argument')\n"),
        }
        for label, stub in stubs.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as tmp:
                overlay = self._overlay(tmp, selfheal_stub=stub)
                probe_file = Path(tmp) / "probe.py"
                probe_file.write_text(SELFHEAL_FAILURE_PROBE, encoding="utf-8")
                home = Path(tmp) / "hermes-home"
                home.mkdir()
                proc = subprocess.run(
                    [sys.executable, str(probe_file)], cwd=tmp,
                    env=self._probe_env(overlay, home),
                    capture_output=True, text=True, timeout=120)
                self.assertEqual(proc.returncode, 0,
                                 f"{label} probe failed rc={proc.returncode}\n"
                                 f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
                line = next((l for l in proc.stdout.splitlines() if l.startswith("PROBE_JSON:")), None)
                self.assertIsNotNone(line, f"{label} no probe report:\n{proc.stdout}\n{proc.stderr}")
                report = json.loads(line[len("PROBE_JSON:"):])
                self.assertTrue(report["payload_ok"])
                self.assertEqual(
                    len(report["warnings"]), 1,
                    f"{label}: expected exactly one warning across two identify calls, "
                    f"got {report['warnings']}")
                self.assertIn("Identify gateway state self-heal failed", report["warnings"][0])

    def test_patch_applies_and_patched_modules_import_with_served_profiles(self):
        with tempfile.TemporaryDirectory() as tmp:
            overlay = Path(tmp) / "overlay"
            gw = overlay / "gateway"
            gw.mkdir(parents=True)
            for name in FILES:
                shutil.copy2(self.tree / "gateway" / name, gw / name)
            shutil.copy2(MODULE, gw / "gateway_state_selfheal.py")
            (gw / "__init__.py").write_text(
                "from pathlib import Path\n"
                f"__path__ = [str(Path(__file__).resolve().parent), {str(self.tree / 'gateway')!r}]\n",
                encoding="utf-8")

            patch_tool = shutil.which("patch")
            if patch_tool:
                applied = subprocess.run(
                    [patch_tool, "-p1", "--batch", "-i", str(PATCH)],
                    cwd=overlay, capture_output=True, text=True)
            else:
                applied = subprocess.run(
                    ["git", "apply", "-p1", str(PATCH)],
                    cwd=overlay, capture_output=True, text=True)
            self.assertEqual(applied.returncode, 0,
                             f"patch failed: {applied.stdout}{applied.stderr}")
            cs_src = (gw / "control_socket.py").read_text(encoding="utf-8")
            self.assertRegex(
                cs_src,
                r"with contextlib\.suppress\(Exception\):\n"
                r"        # served_profiles[^\n]*\n"
                r"        served = \(read_runtime_status\(\) or \{\}\)\.get\(\"served_profiles\"\)\n"
                r"    try:\n",
                "served_profiles parsing must stay suppressed while the self-heal runs in its own try")
            self.assertNotRegex(
                cs_src,
                r"with contextlib\.suppress\(Exception\):\n(?:        [^\n]*\n)*?        from gateway\.gateway_state_selfheal",
                "self-heal import must not sit inside contextlib.suppress")
            self.assertIn("_warn_identify_selfheal_failed(exc)", cs_src)
            startup_src = (gw / "run_startup.py").read_text(encoding="utf-8")
            guarded = re.search(
                r"        try:\n((?:            .*\n)+)"
                r"        except Exception:\n((?:            .*\n)+)"
                r"        try:\n            from gateway\.status import write_runtime_status\n",
                startup_src)
            self.assertIsNotNone(guarded, "startup self-heal is not in its own guarded try/except")
            self.assertIn("ensure_startup_state", guarded.group(1))
            self.assertIn("_build_pid_record", guarded.group(1))
            self.assertIn("_get_process_hermes_home", guarded.group(1))
            self.assertNotIn('_selfheal_identity["hermes_home"]', guarded.group(1))
            self.assertNotIn("_selfheal_identity['hermes_home']", guarded.group(1))
            self.assertNotIn('_selfheal_identity["pid"]', guarded.group(1))
            self.assertNotIn("_selfheal_identity['pid']", guarded.group(1))
            self.assertIn('_selfheal_identity.get("pid")', guarded.group(1))
            self.assertIn('_selfheal_identity.get("hermes_home")', guarded.group(1))
            self.assertIn("logger.warning", guarded.group(2))
            self.assertIn("exc_info=True", guarded.group(2))

            probe_file = Path(tmp) / "probe.py"
            probe_file.write_text(PROBE, encoding="utf-8")
            home = Path(tmp) / "hermes-home"
            home.mkdir()
            env = dict(os.environ)
            extra_sites = [
                self.tree.parent / "pm-runtime" / "Lib" / "site-packages",
                self.tree.parent / "venv" / "Lib" / "site-packages",
            ]
            python_path = [str(overlay), str(self.tree)]
            python_path += [str(p) for p in extra_sites if p.is_dir()]
            env["PYTHONPATH"] = os.pathsep.join(python_path)
            env["HERMES_HOME"] = str(home)
            env["NO_PROXY"] = "*"
            proc = subprocess.run(
                [sys.executable, str(probe_file)], cwd=tmp, env=env,
                capture_output=True, text=True, timeout=120)
            self.assertEqual(proc.returncode, 0,
                             f"probe failed rc={proc.returncode}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
            line = next((l for l in proc.stdout.splitlines() if l.startswith("PROBE_JSON:")), None)
            self.assertIsNotNone(line, f"no probe report in stdout:\n{proc.stdout}\n{proc.stderr}")
            report = json.loads(line[len("PROBE_JSON:"):])
            self.assertTrue(report["has_identify"])
            self.assertEqual(report["served_profiles"], report["expected"])
            self.assertTrue(report["state_healed"], "missing gateway_state.json was not healed")
            self.assertTrue(report["empty_list_backfilled"],
                            "served_profiles: [] did not fall through to the live-snapshot backfill")
            self.assertEqual(report["state_path"], report["heal_state_path"],
                             "heal path differs from gateway.status._get_runtime_status_path()")

    def test_startup_self_heal_block_executes_and_rebuilds_missing_state_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            overlay = Path(tmp) / "overlay"
            gw = overlay / "gateway"
            gw.mkdir(parents=True)
            for name in FILES:
                shutil.copy2(self.tree / "gateway" / name, gw / name)
            shutil.copy2(MODULE, gw / "gateway_state_selfheal.py")
            (gw / "__init__.py").write_text(
                "from pathlib import Path\n"
                f"__path__ = [str(Path(__file__).resolve().parent), {str(self.tree / 'gateway')!r}]\n",
                encoding="utf-8")
            patch_tool = shutil.which("patch")
            if patch_tool:
                applied = subprocess.run(
                    [patch_tool, "-p1", "--batch", "-i", str(PATCH)],
                    cwd=overlay, capture_output=True, text=True)
            else:
                applied = subprocess.run(
                    ["git", "apply", "-p1", str(PATCH)],
                    cwd=overlay, capture_output=True, text=True)
            self.assertEqual(applied.returncode, 0,
                             f"patch failed: {applied.stdout}{applied.stderr}")
            probe_file = Path(tmp) / "startup_probe.py"
            probe_file.write_text(STARTUP_PROBE, encoding="utf-8")
            home = Path(tmp) / "hermes-home"
            home.mkdir()
            env = dict(os.environ)
            extra_sites = [
                self.tree.parent / "pm-runtime" / "Lib" / "site-packages",
                self.tree.parent / "venv" / "Lib" / "site-packages",
            ]
            python_path = [str(overlay), str(self.tree)]
            python_path += [str(p) for p in extra_sites if p.is_dir()]
            env["PYTHONPATH"] = os.pathsep.join(python_path)
            env["HERMES_HOME"] = str(home)
            env["STARTUP_SRC"] = str(gw / "run_startup.py")
            env["NO_PROXY"] = "*"
            proc = subprocess.run(
                [sys.executable, str(probe_file)], cwd=tmp, env=env,
                capture_output=True, text=True, timeout=120)
            self.assertEqual(proc.returncode, 0,
                             f"startup probe failed rc={proc.returncode}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
            line = next((l for l in proc.stdout.splitlines() if l.startswith("STARTUP_PROBE_OK:")), None)
            self.assertIsNotNone(line, f"no startup probe report:\n{proc.stdout}\n{proc.stderr}")


class FixtureTreeTests(unittest.TestCase):
    """The committed stub tree must be complete and usable when no real tree exists."""

    def test_fixture_tree_is_used_when_no_real_tree_is_present(self):
        import unittest.mock as mock
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HERMES_AGENT_ROOT", None)
            with mock.patch.dict(globals(), {"REAL_TREE_CANDIDATES": []}):
                tree = find_agent_tree()
        self.assertEqual(tree, FIXTURE_TREE)
        self.assertTrue(_has_gateway_files(tree), "fixture gateway tree is incomplete")
        patch_tool = shutil.which("patch")
        if patch_tool:
            cmd = [patch_tool, "-p1", "--batch", "--dry-run", "-i", str(PATCH)]
        else:
            cmd = ["git", "apply", "-p1", "--check", str(PATCH)]
        dry_run = subprocess.run(cmd, cwd=tree, capture_output=True, text=True)
        self.assertEqual(dry_run.returncode, 0, dry_run.stdout + dry_run.stderr)
        git = shutil.which("git")
        if git:
            env = dict(os.environ)
            env["GIT_CEILING_DIRECTORIES"] = str(tree.resolve().parent)
            git_check = subprocess.run([git, "apply", "-p1", "--check", str(PATCH)],
                                       cwd=tree, capture_output=True, text=True, env=env)
            self.assertEqual(git_check.returncode, 0, git_check.stdout + git_check.stderr)

    def test_fixture_liveness_probe_does_not_kill_own_pid(self):
        # On Windows os.kill(pid, 0) terminates the target; the stub must not use it there.
        stub = FIXTURE_TREE / "gateway" / "status.py"
        code = (
            "import importlib.util, os, sys\n"
            f"spec = importlib.util.spec_from_file_location('stub_status', r'{stub}')\n"
            "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)\n"
            "got = mod._live_pid_from_record({'pid': os.getpid()})\n"
            "print('ALIVE' if got == os.getpid() else 'WRONG', flush=True)\n"
        )
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("ALIVE", proc.stdout, proc.stdout + proc.stderr)


class InstallerGateTests(unittest.TestCase):
    """The one-step installer must stay behind the Boss OK gate."""

    def _run_installer(self, *args):
        return subprocess.run(
            [sys.executable, str(HERE / "install_gateway_state_selfheal.py"), *args],
            capture_output=True, text=True, timeout=60)

    def test_apply_refuses_without_boss_ok_and_changes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)
            (target / "gateway").mkdir()
            for name in FILES:
                (target / "gateway" / name).write_text("# placeholder\n", encoding="utf-8")
            proc = self._run_installer("--hermes-agent", str(target))
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)
            self.assertIn("Boss", proc.stderr)
            self.assertFalse((target / "gateway" / "gateway_state_selfheal.py").exists())
            self.assertEqual((target / "gateway" / "status.py").read_text(encoding="utf-8"), "# placeholder\n")

    def test_check_fails_on_missing_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = self._run_installer("--hermes-agent", str(Path(tmp) / "absent"), "--check")
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)

    def test_check_accepts_relative_patch_path(self):
        # A relative --patch must resolve against the caller's cwd, not the target tree.
        tree = find_agent_tree()
        if tree is None:
            self.skipTest("no gateway tree")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "target"
            (target / "gateway").mkdir(parents=True)
            for name in FILES:
                shutil.copy2(tree / "gateway" / name, target / "gateway" / name)
            shutil.copy2(PATCH, root / "rel.patch")
            proc = subprocess.run(
                [sys.executable, str(HERE / "install_gateway_state_selfheal.py"),
                 "--hermes-agent", str(target), "--patch", "rel.patch", "--check"],
                cwd=root, capture_output=True, text=True, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


class InstallerApplyTests(unittest.TestCase):
    def setUp(self):
        self.tree = find_agent_tree()
        if self.tree is None:
            self.skipTest("no hermes-agent gateway tree on this host and HERMES_AGENT_ROOT is unset")

    def test_installer_applies_and_verifies_on_a_copy_of_the_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)
            (target / "gateway").mkdir()
            for name in FILES:
                shutil.copy2(self.tree / "gateway" / name, target / "gateway" / name)
            proc = subprocess.run(
                [sys.executable, str(HERE / "install_gateway_state_selfheal.py"),
                 "--hermes-agent", str(target), "--i-have-boss-ok"],
                capture_output=True, text=True, timeout=120)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertTrue((target / "gateway" / "gateway_state_selfheal.py").is_file())
            self.assertIn("in_memory_runtime_status", (target / "gateway" / "status.py").read_text(encoding="utf-8"))
            self.assertIn("served_profiles_for_identify", (target / "gateway" / "control_socket.py").read_text(encoding="utf-8"))
            self.assertIn("ensure_startup_state", (target / "gateway" / "run_startup.py").read_text(encoding="utf-8"))
            check = subprocess.run(
                [sys.executable, str(HERE / "install_gateway_state_selfheal.py"),
                 "--hermes-agent", str(target), "--check"],
                capture_output=True, text=True, timeout=60)
            # Already patched: --check must say so (not silently pass via patch auto-reverse).
            self.assertEqual(check.returncode, 1, check.stdout + check.stderr)
            self.assertIn("previously applied", check.stdout + check.stderr)
            # A second apply must refuse, never reverse-apply the patch and strip the fix.
            again = subprocess.run(
                [sys.executable, str(HERE / "install_gateway_state_selfheal.py"),
                 "--hermes-agent", str(target), "--i-have-boss-ok"],
                capture_output=True, text=True, timeout=120)
            self.assertNotEqual(again.returncode, 0, again.stdout + again.stderr)
            self.assertIn("in_memory_runtime_status", (target / "gateway" / "status.py").read_text(encoding="utf-8"))
            self.assertIn("served_profiles_for_identify", (target / "gateway" / "control_socket.py").read_text(encoding="utf-8"))


    def test_apply_works_in_nested_git_repo_without_patch_tool(self):
        # git apply inside an outer work tree skips paths outside the subdir and exits 0;
        # the installer must still patch the files (GIT_CEILING_DIRECTORIES + content check).
        git = shutil.which("git")
        if not git:
            self.skipTest("git not on PATH")
        with tempfile.TemporaryDirectory() as tmp:
            outer = Path(tmp) / "outer"
            target = outer / "sub" / "target"
            (target / "gateway").mkdir(parents=True)
            for name in FILES:
                shutil.copy2(self.tree / "gateway" / name, target / "gateway" / name)
            subprocess.run([git, "init", "-q"], cwd=outer, check=True, capture_output=True)
            # Run the installer in a child process with shutil.which("patch") hidden, so it
            # takes the git apply fallback without touching PATH (which also holds git).
            installer = HERE / "install_gateway_state_selfheal.py"
            code = (
                "import importlib.util, shutil, sys\n"
                f"spec = importlib.util.spec_from_file_location('inst', r'{installer}')\n"
                "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
                "_which = shutil.which\n"
                "shutil.which = lambda name, *a, **k: None if name == 'patch' else _which(name, *a, **k)\n"
                f"sys.exit(m.main(['--hermes-agent', r'{target}', '--i-have-boss-ok']))\n"
            )
            proc = subprocess.run([sys.executable, "-c", code],
                                  capture_output=True, text=True, timeout=120)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("in_memory_runtime_status", (target / "gateway" / "status.py").read_text(encoding="utf-8"))
            self.assertIn("served_profiles_for_identify", (target / "gateway" / "control_socket.py").read_text(encoding="utf-8"))
            self.assertIn("ensure_startup_state", (target / "gateway" / "run_startup.py").read_text(encoding="utf-8"))


    def test_apply_in_place_from_deployed_tree_does_not_hit_same_file(self):
        # Installer living inside the target tree: source module == destination module.
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)
            (target / "gateway").mkdir()
            for name in FILES:
                shutil.copy2(self.tree / "gateway" / name, target / "gateway" / name)
            shutil.copy2(HERE.parent / "gateway" / "gateway_state_selfheal.py",
                         target / "gateway" / "gateway_state_selfheal.py")
            tool_dir = target / "gateway-state-selfheal"
            tool_dir.mkdir()
            shutil.copy2(HERE / "install_gateway_state_selfheal.py", tool_dir / "install_gateway_state_selfheal.py")
            shutil.copy2(PATCH, tool_dir / "gateway_state_selfheal.patch")
            proc = subprocess.run(
                [sys.executable, str(tool_dir / "install_gateway_state_selfheal.py"),
                 "--hermes-agent", str(target), "--i-have-boss-ok"],
                capture_output=True, text=True, timeout=120)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("in_memory_runtime_status", (target / "gateway" / "status.py").read_text(encoding="utf-8"))


class InstallerReadOnlyTests(unittest.TestCase):
    """Note 4: --check must write nothing, apply must not leave .pyc, rollback cleans bytecode."""

    def setUp(self):
        self.tree = find_agent_tree()
        if self.tree is None:
            self.skipTest("no hermes-agent gateway tree on this host and HERMES_AGENT_ROOT is unset")
        self._tmp = tempfile.TemporaryDirectory()
        self.target = Path(self._tmp.name) / "target"
        (self.target / "gateway").mkdir(parents=True)
        self.originals = {}
        for name in FILES:
            src = self.tree / "gateway" / name
            dst = self.target / "gateway" / name
            shutil.copy2(src, dst)
            self.originals[name] = dst.read_bytes()
        self.installer = HERE / "install_gateway_state_selfheal.py"
        self.module_dir = MODULE.parent

    def tearDown(self):
        self._tmp.cleanup()

    def _snapshot(self, root):
        return sorted(
            str(p.relative_to(root)) for p in Path(root).rglob("*")
            if p.is_file() and "__pycache__" not in p.parts
        )

    def _pycache_files(self, root):
        return sorted(
            str(p) for p in Path(root).rglob("*")
            if p.is_file() and p.suffix in (".pyc", ".pyo")
        )

    def _run(self, *args):
        return subprocess.run(
            [sys.executable, str(self.installer), "--hermes-agent", str(self.target), *args],
            capture_output=True, text=True, timeout=120)

    def test_check_writes_nothing_into_source_trees(self):
        before_target = self._snapshot(self.target)
        before_module = self._snapshot(self.module_dir)
        before_pyc = self._pycache_files(self.target) + self._pycache_files(self.module_dir)
        proc = self._run("--check")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self._snapshot(self.target), before_target)
        self.assertEqual(self._snapshot(self.module_dir), before_module)
        self.assertEqual(self._pycache_files(self.target) + self._pycache_files(self.module_dir), before_pyc)
        self.assertFalse((self.target / "gateway" / "__pycache__").exists())

    def test_check_fails_on_syntax_error_without_writing_bytecode(self):
        bad_dir = Path(self._tmp.name) / "badmodule" / "gateway"
        bad_dir.mkdir(parents=True)
        bad_module = bad_dir / "gateway_state_selfheal.py"
        bad_module.write_text("def broken(:\n    pass\n", encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, str(self.installer), "--hermes-agent", str(self.target),
             "--module", str(bad_module), "--check"],
            capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertIn("does not compile", proc.stdout)
        self.assertEqual(self._pycache_files(bad_dir.parent), [])
        self.assertFalse((bad_dir / "__pycache__").exists())

    def test_apply_success_leaves_no_bytecode_in_target(self):
        proc = self._run("--i-have-boss-ok")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(self._pycache_files(self.target), [])
        self.assertFalse((self.target / "gateway" / "__pycache__").exists())

    def test_rollback_removes_generated_bytecode_and_restores_files(self):
        import importlib.util
        from unittest import mock
        spec = importlib.util.spec_from_file_location("installer_under_test", self.installer)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        def fake_compile(path):
            cache = Path(path).parent / "__pycache__"
            cache.mkdir(exist_ok=True)
            pyc = cache / (Path(path).stem + ".cpython-314.pyc")
            pyc.write_bytes(b"generated")
            raise RuntimeError("simulated compile failure")

        with mock.patch.object(mod, "_compile_verified", fake_compile):
            ok, messages = mod.apply(self.target, HERE / "gateway_state_selfheal.patch", MODULE)
        self.assertFalse(ok)
        self.assertIn("rolled back", messages[0])
        self.assertEqual(self._pycache_files(self.target), [])
        self.assertFalse((self.target / "gateway" / "__pycache__").exists())
        for name, data in self.originals.items():
            self.assertEqual((self.target / "gateway" / name).read_bytes(), data, name)
        self.assertFalse((self.target / "gateway" / "gateway_state_selfheal.py").exists())


if __name__ == "__main__":
    unittest.main()

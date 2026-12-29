"""Import regression test for hermes_cli.gateway_runtime_start (worker gateway start).

PR review note: gateway_runtime_start imported windows_detach_flags_without_breakaway
from hermes_cli._subprocess_compat, a helper the PR did not add. On a base whose
_subprocess_compat has no such name the whole module failed at import, breaking every
gateway auto-start. The module now derives the fallback flags locally from
windows_detach_popen_kwargs()["creationflags"].

This test stubs the sibling modules the payload overlay does not ship (_subprocess_compat
WITHOUT windows_detach_flags_without_breakaway, gateway_launchd_runtime,
gateway_runtime_service, _startup_fast), imports hermes_cli.gateway_runtime_start, and
checks that it loads and that the local fallback helper clears CREATE_BREAKAWAY_FROM_JOB.
Stdlib unittest, runs on any OS.
"""
import importlib
import sys
import types
import unittest
from pathlib import Path

PAYLOAD_ROOT = str(Path(__file__).resolve().parents[1])
if PAYLOAD_ROOT not in sys.path:
    sys.path.insert(0, PAYLOAD_ROOT)

CREATE_BREAKAWAY_FROM_JOB = 0x01000000
DETACH_FLAGS = 0x08000200 | CREATE_BREAKAWAY_FROM_JOB
FALLBACK_FLAGS = 0x08000200

STUB_NAMES = (
    "hermes_cli._subprocess_compat",
    "hermes_cli.gateway_launchd_runtime",
    "hermes_cli.gateway_runtime_service",
    "hermes_cli._startup_fast",
)


def _module(name, **attrs):
    mod = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(mod, key, value)
    return mod


class GatewayRuntimeStartImportTest(unittest.TestCase):
    def setUp(self):
        self._saved = {name: sys.modules.get(name) for name in (*STUB_NAMES, "hermes_cli", "hermes_cli.gateway_runtime_start")}
        for name in ("hermes_cli.gateway_runtime_start", *(n for n in STUB_NAMES if n == "hermes_cli._subprocess_compat")):
            sys.modules.pop(name, None)
        # Base-branch _subprocess_compat: has windows_detach_popen_kwargs, deliberately
        # has NO windows_detach_flags_without_breakaway.
        compat = _module(
            "hermes_cli._subprocess_compat",
            _WINDOWS_GATEWAY_BREAKAWAY_ENV="_HERMES_GATEWAY_BREAKAWAY",
            windows_detach_popen_kwargs=lambda: {"creationflags": DETACH_FLAGS},
            reap_in_background=lambda proc: None,
        )
        self.assertFalse(hasattr(compat, "windows_detach_flags_without_breakaway"))

        class GatewayJob:
            pass

        class RuntimeStartError(Exception):
            def __init__(self, reason, detail=None):
                super().__init__(reason)
                self.reason = reason
                self.detail = detail

        sys.modules["hermes_cli._subprocess_compat"] = compat
        sys.modules["hermes_cli.gateway_launchd_runtime"] = _module(
            "hermes_cli.gateway_launchd_runtime", GatewayJob=GatewayJob, start_gateway_job=lambda *a, **k: None)
        sys.modules["hermes_cli.gateway_runtime_service"] = _module(
            "hermes_cli.gateway_runtime_service", RuntimeStartError=RuntimeStartError, remaining=lambda deadline: None)
        sys.modules["hermes_cli._startup_fast"] = _module(
            "hermes_cli._startup_fast", project_root_str=lambda: ".")

    def tearDown(self):
        for name in (*STUB_NAMES, "hermes_cli.gateway_runtime_start"):
            sys.modules.pop(name, None)
        for name, mod in self._saved.items():
            if mod is not None:
                sys.modules[name] = mod

    def test_imports_without_helper_on_subprocess_compat(self):
        mod = importlib.import_module("hermes_cli.gateway_runtime_start")
        self.assertTrue(callable(mod.spawn_unmanaged_gateway))
        self.assertTrue(callable(mod._fallback_detach_flags))
        # The import test is only meaningful if the stubbed base lacked the helper.
        self.assertNotIn("windows_detach_flags_without_breakaway", vars(sys.modules["hermes_cli._subprocess_compat"]))

    def test_fallback_flags_clears_breakaway_from_popen_kwargs(self):
        mod = importlib.import_module("hermes_cli.gateway_runtime_start")
        detach_kwargs = sys.modules["hermes_cli._subprocess_compat"].windows_detach_popen_kwargs()
        flags = mod._fallback_detach_flags(detach_kwargs)
        self.assertEqual(flags, FALLBACK_FLAGS)
        self.assertFalse(flags & CREATE_BREAKAWAY_FROM_JOB)
        self.assertEqual(mod._fallback_detach_flags({"start_new_session": True}), 0)


if __name__ == "__main__":
    unittest.main()

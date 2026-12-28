"""Manual real-SSH check: an SSH login must never auto-start a Hermes gateway.

Run this file from inside an OpenSSH login (for example a throwaway local sshd on a free
port, or a real ssh login to the worker), once with PYTHONPATH pointing at the unpatched
hermes-agent tree and once at the patched tree (patch applied, gateway_session_guard.py next to
hermes_dir_acl.py at the hermes-agent root, same top-level import style). subprocess.Popen is replaced by a recorder, so NO daemon is ever launched; the
result says whether the module tried to spawn (old code: bug reproduced) or refused before any
spawn (patched: outcome REFUSED, reason ssh_session_refused, popen_calls 0).

Usage (inside the SSH login, PowerShell default shell):
  $env:PYTHONPATH='<hermes-agent>;C:/hermes/payload/venv/Lib/site-packages'
  $env:HERMES_HOME='<temp home>'
  & 'C:/hermes/payload/tools/python-3.14.9+20261021-win32-x64/python.exe' ssh_login_repro.py
"""
import json, os, subprocess, sys, tempfile, time
from pathlib import Path

calls = []


class FakePopen:
    def __init__(self, *a, **k):
        calls.append(a[0] if a else k.get("args"))
        self.pid = 424242
        self.returncode = None

    def poll(self):
        return None

    def wait(self, timeout=None):
        return 0


subprocess.Popen = FakePopen

import hermes_cli.gateway_runtime_start as grs

spawn_unmanaged_gateway = grs.spawn_unmanaged_gateway
MODFILE = grs.__file__
try:
    from hermes_cli.gateway_runtime_service import RuntimeStartError
except Exception:
    class RuntimeStartError(Exception):
        def __init__(self, reason, detail=None):
            super().__init__(reason)
            self.reason = reason

home = Path(tempfile.mkdtemp(prefix="gateway_ssh_probe_"))
out = {"ssh_connection": os.environ.get("SSH_CONNECTION"),
       "ssh_client": os.environ.get("SSH_CLIENT"),
       "module_file": MODFILE, "session_id": None, "elevated": None}
try:
    from hermes_platform.host import windows_session_id
    out["session_id"] = windows_session_id()
except Exception as exc:
    out["session_id_err"] = type(exc).__name__
try:
    from hermes_dir_acl import process_is_elevated
    out["elevated"] = bool(process_is_elevated())
except Exception as exc:
    out["elevated_err"] = type(exc).__name__
try:
    try:
        import gateway_session_guard as gsg
    except ImportError:
        import hermes_cli.gateway_session_guard as gsg
    out["in_ssh"] = gsg.in_ssh_session()
    out["decision"] = {k: gsg.assess_gateway_start(home).get(k) for k in ("allowed", "reason")}
except Exception as exc:
    out["guard_err"] = type(exc).__name__
try:
    spawn_unmanaged_gateway(home, deadline=time.monotonic() + 15, idle_exit=True, sessions_only=True)
    out["outcome"] = "SPAWNED"
    out["spawn_command"] = calls[-1] if calls else None
except RuntimeStartError as exc:
    out["outcome"] = "REFUSED"
    out["reason"] = getattr(exc, "reason", str(exc))
except Exception as exc:
    out["outcome"] = "ERROR"
    out["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
out["popen_calls"] = len(calls)
out["pid_file_written"] = (home / "gateway.pid").exists()
out["home"] = str(home)
print(json.dumps(out))

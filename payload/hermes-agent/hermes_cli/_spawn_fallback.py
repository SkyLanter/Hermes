"""Detached-process launch with a Windows job-object breakaway fallback (stdlib only).

A process that sits inside a Windows Job Object without
``JOB_OBJECT_LIMIT_BREAKAWAY_OK`` cannot ``CreateProcess`` with
``CREATE_BREAKAWAY_FROM_JOB``: the kernel answers ``ERROR_ACCESS_DENIED``
(WinError 5). The device-router starts every worker job inside such a job, so a job's
own Hermes CLI must fall back to launching its gateway inside that job instead of
failing with ``windows_breakaway_unavailable``.

Only ``ERROR_ACCESS_DENIED`` triggers the fallback. Every other spawn error (a missing
interpreter, a bad argv, a denied file) propagates unchanged so the caller does not
blame the job object for it.
"""
from __future__ import annotations

import subprocess
import sys

ERROR_ACCESS_DENIED = 5
CREATE_BREAKAWAY_FROM_JOB = 0x01000000


def spawn_detached_with_fallback(argv, *, cwd, env, stdio, detach_kwargs,
                                 fallback_flags, on_fallback=None, platform=None):
    """Start *argv* detached; retry without job breakaway when Windows refuses that bit.

    ``detach_kwargs`` is the first launch's Popen flags (on Windows the detach flags with
    ``CREATE_BREAKAWAY_FROM_JOB``; on POSIX ``start_new_session=True``). ``fallback_flags``
    is the Windows ``creationflags`` without the breakaway bit. ``on_fallback`` runs right
    before the retry so the caller can record that the child stayed in the parent's job.
    Returns the ``subprocess.Popen`` of whichever launch succeeded; raises ``OSError`` if
    the first launch failed for another reason or the fallback launch failed too.
    """
    plat = sys.platform if platform is None else platform

    def launch(**extra):
        return subprocess.Popen(argv, cwd=cwd, env=env, close_fds=True,
                                stdin=subprocess.DEVNULL, stdout=stdio, stderr=stdio, **extra)

    try:
        return launch(**detach_kwargs)
    except OSError as exc:
        if plat != "win32" or getattr(exc, "winerror", None) != ERROR_ACCESS_DENIED:
            raise
        if on_fallback is not None:
            on_fallback()
        return launch(creationflags=fallback_flags)

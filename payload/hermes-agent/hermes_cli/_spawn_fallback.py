"""Detached-process launch with a Windows job-object breakaway fallback (stdlib only).

A process that sits inside a Windows Job Object without
``JOB_OBJECT_LIMIT_BREAKAWAY_OK`` cannot ``CreateProcess`` with
``CREATE_BREAKAWAY_FROM_JOB``: the kernel answers ``ERROR_ACCESS_DENIED``
(WinError 5). The device-router starts every worker job inside such a job, so a job's
own Hermes CLI must fall back to launching its gateway inside that job instead of
failing with ``windows_breakaway_unavailable``.

WinError 5 is not proof of a job-object refusal on its own: ``CreateProcess`` also
returns access denied for an executable ACL or a security-software block. The retry
only runs after Windows confirms (``IsProcessInJob`` on the current process) that the
parent really is inside a job object. Every other spawn error, and an access-denied
refusal outside a job object, propagates unchanged with the OS's own code and message
so the caller does not blame the job object for it.
"""
from __future__ import annotations

import subprocess
import sys

ERROR_ACCESS_DENIED = 5
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
JOB_BREAKAWAY_REASON = "windows_breakaway_unavailable"


def process_in_job_object() -> bool:
    """True only when Windows confirms the current process is inside a job object.

    Uses ``IsProcessInJob(GetCurrentProcess(), NULL, ...)``. Any failure to ask the
    kernel, or a non-Windows platform, returns False so a plain access-denied refusal
    is never retried or relabeled as a job-object refusal.
    """
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE,
                                            ctypes.POINTER(wintypes.BOOL)]
        kernel32.IsProcessInJob.restype = wintypes.BOOL
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        in_job = wintypes.BOOL(0)
        ok = kernel32.IsProcessInJob(kernel32.GetCurrentProcess(), None, ctypes.byref(in_job))
        return bool(ok) and bool(in_job.value)
    except Exception:
        return False


def is_job_object_breakaway_refusal(exc: BaseException, *, parent_in_job=None) -> bool:
    """True only for an access-denied spawn refusal that the job object can explain.

    ``parent_in_job`` overrides the live ``IsProcessInJob`` check (used by tests). When
    it is None the kernel is asked; if that cannot confirm a job object the answer is
    False and the original OS refusal stands.
    """
    if getattr(exc, "winerror", None) != ERROR_ACCESS_DENIED:
        return False
    in_job = process_in_job_object() if parent_in_job is None else bool(parent_in_job)
    return in_job


def fallback_detach_kwargs(detach_kwargs, fallback_flags):
    """The retry's Popen kwargs: every first-launch key kept, only creationflags replaced."""
    retry_kwargs = dict(detach_kwargs)
    retry_kwargs["creationflags"] = fallback_flags
    return retry_kwargs


def spawn_detached_with_fallback(argv, *, cwd, env, stdio, detach_kwargs,
                                 fallback_flags, on_fallback=None, platform=None,
                                 parent_in_job=None):
    """Start *argv* detached; retry without job breakaway when Windows refuses that bit.

    ``detach_kwargs`` is the first launch's Popen flags (on Windows the detach flags with
    ``CREATE_BREAKAWAY_FROM_JOB``; on POSIX ``start_new_session=True``). ``fallback_flags``
    is the Windows ``creationflags`` without the breakaway bit. The retry copies
    ``detach_kwargs`` and replaces only ``creationflags`` so every other detach option
    (for example ``startupinfo``) reaches the fallback launch unchanged. ``on_fallback``
    runs right before the retry so the caller can record that the child stayed in the
    parent's job. The retry happens only for WinError 5 while the parent is confirmed to
    be inside a job object (``parent_in_job`` overrides that check; None asks Windows).
    Returns the ``subprocess.Popen`` of whichever launch succeeded; raises ``OSError`` if
    the first launch failed for another reason or the fallback launch failed too.
    """
    plat = sys.platform if platform is None else platform

    def launch(kwargs):
        return subprocess.Popen(argv, cwd=cwd, env=env, close_fds=True,
                                stdin=subprocess.DEVNULL, stdout=stdio, stderr=stdio,
                                **kwargs)

    try:
        return launch(detach_kwargs)
    except OSError as exc:
        if plat != "win32" or getattr(exc, "winerror", None) != ERROR_ACCESS_DENIED:
            raise
        in_job = process_in_job_object() if parent_in_job is None else bool(parent_in_job)
        if not in_job:
            raise
        if on_fallback is not None:
            on_fallback()
        return launch(fallback_detach_kwargs(detach_kwargs, fallback_flags))

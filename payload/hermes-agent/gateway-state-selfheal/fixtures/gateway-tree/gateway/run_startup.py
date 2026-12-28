"""Minimal stub of hermes-agent gateway/run_startup.py used by CI patch-integration tests.

Only the startup status-write hunk context is modelled here.
"""

import asyncio
import contextlib
import logging

logger = logging.getLogger(__name__)


def get_active_profile_name():
    return "default"


async def write_initial_status():
    if True:
        with contextlib.suppress(Exception):
            _profile = get_active_profile_name()  # launch profile, pre-identity (boot log)
            if _profile and _profile != "default":
                logger.info("Active profile: %s", _profile)
        try:
            from gateway.status import write_runtime_status
            persisted = await asyncio.to_thread(
                write_runtime_status, {"gateway_state": "starting"})
        except Exception:
            logger.warning("initial status write failed", exc_info=True)
            persisted = None
        return persisted

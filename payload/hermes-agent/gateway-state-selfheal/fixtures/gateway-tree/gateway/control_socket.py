"""Minimal stub of hermes-agent gateway/control_socket.py used by CI patch-integration tests.

Only build_identify_payload and its hunk context are modelled here.
"""

import contextlib
import logging

from gateway.status import read_runtime_status

logger = logging.getLogger(__name__)

CONTROL_PROTOCOL_VERSION = 1
_SOCKET_FILENAME = "gateway.sock"
_POINTER_FILENAME = "gateway.sock.path"


def identity_fields():
    return {"pid": 1}


def _get_code_identity_fields():
    return {}


def build_identify_payload():
    supervisor = None
    payload = {
        "supervisor": supervisor, "launch_supervisor": supervisor, **_get_code_identity_fields()}
    from gateway.run_sessions_only import identity_fields
    payload.update(identity_fields())  # ``sessions_only: true`` only on such a gateway
    with contextlib.suppress(Exception):
        # served_profiles (multiplex mode) is stamped into runtime status by the runner.
        served = (read_runtime_status() or {}).get("served_profiles")
        if isinstance(served, list) and served:
            payload["served_profiles"] = served
    return payload



"""Local channel platform plugin.

The gateway treats an enabled ``platforms.local`` entry in config.yaml as a normal
platform: boot and the reconcile loop look it up in the platform registry, then in
the builtin table (gateway/run_adapters.py ``_instantiate_adapter``). Local
conversations are actually served by the runtime-owned ``LocalSessionAdapter``
(gateway/session_local.py), which is normally built lazily by
``gateway/session_local_recovery.local_adapter(authority)`` and never registered as
a platform. Without this plugin that lookup returns None, the reconcile logs
"No adapter available for local", stamps ``retrying`` / ``adapter_unavailable`` and
retries forever.

This plugin registers the ``local`` platform. Its adapter is a LocalSessionAdapter
that resolves the gateway runner's active session authority on each access, because
the registry builds adapters before the session authority exists. No credentials or
extra dependencies are needed.
"""
from __future__ import annotations

from gateway.config import Platform, PlatformConfig
from gateway.platforms.base import BasePlatformAdapter
from gateway.session_local import LocalSessionAdapter

# Config key in config.yaml (``platforms.local``) and Platform enum value.
PLATFORM_NAME = Platform.LOCAL.value


def _active_authority(runner):
    """The runner's current session authority for the active runtime scope, or None."""
    if runner is None:
        return None
    from gateway.session_authorities import active_authority
    try:
        return active_authority(runner)
    except Exception:  # a bare or shutting-down runner has no authority yet
        return None


class LocalChannelAdapter(LocalSessionAdapter):
    """Runtime-owned local adapter exposed through the platform registry.

    LocalSessionAdapter.__init__ takes an authority, which does not exist yet when the
    gateway builds platform adapters. This subclass keeps LocalSessionAdapter behavior
    (isinstance checks in gateway/session_local_recovery.publish_local_session and
    gateway/session_policy require it) and resolves the authority from the runner.
    """

    def __init__(self, config: PlatformConfig | None = None):
        BasePlatformAdapter.__init__(self, config or PlatformConfig(enabled=True), Platform.LOCAL)
        self.gateway_runner = None
        self.sources: dict = {}
        self.policies: dict = {}
        self._authority_override = None

    @property
    def authority(self):
        override = self._authority_override
        if override is not None:
            return override
        return _active_authority(self.gateway_runner)

    @authority.setter
    def authority(self, value):
        # LocalSessionAdapter.__init__ assigns self.authority; keep an explicit value
        # (e.g. a runtime restore) instead of silently dropping it.
        self._authority_override = value


def check_dependencies() -> bool:
    """Passive probe: the gateway local modules imported at module load."""
    return True


def validate_config(config) -> bool:
    return bool(getattr(config, "enabled", True))


def is_connected(config) -> bool:
    return True


def _adapter_factory(config):
    return LocalChannelAdapter(config)


def register(ctx) -> None:
    """Plugin entry point: register the local platform with the gateway registry."""
    ctx.register_platform(
        name=PLATFORM_NAME,
        label="Local",
        adapter_factory=_adapter_factory,
        check_fn=check_dependencies,
        validate_config=validate_config,
        is_connected=is_connected,
        emoji="🖥",
        max_message_length=0,
        allow_update_command=False,
        platform_hint="",
    )
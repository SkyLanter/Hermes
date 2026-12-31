"""Tests for the local-channel platform plugin.

Run with the Hermes agent package importable (gateway source on sys.path):
  python -m unittest discover -s plugins/local-channel/tests -p "test_local_*.py" -v

The gateway tests are skipped when the Hermes agent package is not installed.
"""
import asyncio
import importlib.util
import sys
import types
import unittest
from pathlib import Path

_PLUGIN_DIR = Path(__file__).resolve().parents[1]

try:
    from gateway.config import Platform, PlatformConfig
    from gateway.platform_registry import PlatformEntry, platform_registry
    from gateway.session import SessionSource
    from gateway.session_local import LocalSessionAdapter
    from gateway.platforms.base import SendResult

    HAVE_GATEWAY = True
except Exception:  # pragma: no cover - CI image without the Hermes agent package
    HAVE_GATEWAY = False


def _load_plugin():
    spec = importlib.util.spec_from_file_location("local_channel_adapter", _PLUGIN_DIR / "adapter.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _RecordingCtx:
    def __init__(self):
        self.registered = None

    def register_platform(self, **kwargs):
        self.registered = kwargs


def _gateway_method(runner_cls, name):
    for cls in runner_cls.__mro__:
        if name in cls.__dict__:
            return cls.__dict__[name]
    raise AssertionError(f"GatewayRunner has no {name}")


@unittest.skipUnless(HAVE_GATEWAY, "Hermes agent gateway package is not installed")
class LocalChannelPluginTests(unittest.TestCase):
    def setUp(self):
        self.plugin = _load_plugin()
        self.ctx = _RecordingCtx()
        self.plugin.register(self.ctx)
        self.registered = self.ctx.registered

    def _register_in_registry(self):
        entry = PlatformEntry(
            name=self.registered["name"],
            label=self.registered["label"],
            adapter_factory=self.registered["adapter_factory"],
            check_fn=self.registered["check_fn"],
            validate_config=self.registered.get("validate_config"),
            is_connected=self.registered.get("is_connected"),
            source="plugin",
            plugin_name="local-channel",
        )
        platform_registry.unregister("local")
        platform_registry.register(entry)
        self.addCleanup(platform_registry.unregister, "local")

    def test_register_platform_exposes_enabled_local(self):
        self.assertEqual(self.registered["name"], "local")
        self.assertEqual(Platform.LOCAL.value, "local")
        self.assertTrue(callable(self.registered["adapter_factory"]))
        self.assertTrue(self.registered["check_fn"]())
        self.assertTrue(self.registered["validate_config"](PlatformConfig(enabled=True)))

    def test_factory_builds_local_session_adapter(self):
        given = PlatformConfig(enabled=True)
        adapter = self.registered["adapter_factory"](given)
        self.assertIsInstance(adapter, LocalSessionAdapter)
        self.assertIs(adapter.platform, Platform.LOCAL)
        self.assertTrue(adapter.config.enabled)
        self.assertIs(adapter.config, given, "the supplied platform config is kept, not replaced")

    def test_gateway_create_adapter_binds_runner_for_authority(self):
        from gateway.run import GatewayRunner

        self._register_in_registry()
        create = _gateway_method(GatewayRunner, "_create_adapter")
        authority = types.SimpleNamespace(sessions={}, retired=False)
        class _Runner:
            config = types.SimpleNamespace(group_sessions_per_user=False, thread_sessions_per_user=False)
            session_authorities = types.SimpleNamespace(active=lambda: authority)
            _instantiate_adapter = _gateway_method(GatewayRunner, "_instantiate_adapter")

        instance = _Runner()
        adapter = create(instance, Platform.LOCAL, PlatformConfig(enabled=True))
        self.assertIsNotNone(adapter)
        self.assertIs(adapter.gateway_runner, instance)
        self.assertIs(adapter.authority, authority)

    def test_enabled_local_startup_case_loads_adapter_through_reconcile_lookup(self):
        """An enabled platforms.local entry now resolves to an adapter instead of None."""
        from gateway.run import GatewayRunner

        instance = types.SimpleNamespace(
            config=types.SimpleNamespace(group_sessions_per_user=False, thread_sessions_per_user=False),
            _multiplex_on=lambda: False,
        )
        wanted = _gateway_method(GatewayRunner, "_primary_platform_wanted")
        instantiate = _gateway_method(GatewayRunner, "_instantiate_adapter")
        cfg = PlatformConfig(enabled=True)

        platform_registry.unregister("local")
        self.assertIsNone(instantiate(instance, Platform.LOCAL, cfg),
                          "precondition: without the plugin local has no adapter")

        self._register_in_registry()
        self.assertTrue(wanted(instance, Platform.LOCAL, cfg))
        adapter = instantiate(instance, Platform.LOCAL, cfg)
        self.assertIsNotNone(adapter)
        self.assertIsInstance(adapter, LocalSessionAdapter)

    def test_adapter_connects_and_sends_like_local_session_adapter(self):
        adapter = self.registered["adapter_factory"](PlatformConfig(enabled=True))
        self.assertTrue(asyncio.run(adapter.connect()))
        result = asyncio.run(adapter.send("local-chat", "hello"))
        self.assertIsInstance(result, SendResult)
        self.assertTrue(result.success)
        self.assertEqual(asyncio.run(adapter.get_chat_info("local-chat"))["type"], "dm")
        asyncio.run(adapter.disconnect())

    def test_adapter_authority_resolves_from_runner_and_accepts_sources(self):
        adapter = self.registered["adapter_factory"](PlatformConfig(enabled=True))
        authority = types.SimpleNamespace(sessions={}, retired=False)
        runner = types.SimpleNamespace(session_authorities=types.SimpleNamespace(active=lambda: authority))
        adapter.gateway_runner = runner
        self.assertIs(adapter.authority, authority)

        source = SessionSource(platform=Platform.LOCAL, chat_id="local-chat", user_id="local-user",
                               chat_type="dm")
        authority.sessions["local-chat"] = types.SimpleNamespace(source=source)
        adapter.register_source(source)
        self.assertTrue(adapter.authorize_source(source))
        self.assertIs(adapter.kept_source(source), source)

        # The runtime restore path checks this exact identity before publishing a local session.
        self.assertTrue(isinstance(adapter, LocalSessionAdapter) and adapter.authority is authority)

        # An explicit authority assignment is kept instead of being silently dropped.
        other = types.SimpleNamespace(sessions={}, retired=True)
        adapter.authority = other
        self.assertIs(adapter.authority, other)


if __name__ == "__main__":
    unittest.main()
"""Core seam tests for the wake plugin hidden flag (run against a patched hermes-agent tree).

Set HERMES_AGENT_ROOT to the patched tree (or have it first on PYTHONPATH). These tests exercise
the real patched core modules: plugins_injection, plugins manager, tui_gateway plugin_inject,
session_auto_continue queue helpers, gateway origin/admit/event metadata, response_filters,
cli hidden prompt and preview, and the TUI input display_kind ordering.
"""
from __future__ import annotations

import asyncio
import contextlib
import inspect
import io
import logging
import os
import queue
import sys
import threading
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_ROOT = os.environ.get("HERMES_AGENT_ROOT")
if _ROOT and _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


@unittest.skipUnless(os.environ.get("HERMES_AGENT_ROOT"), "core seam tests need a patched hermes-agent tree")
class PluginsInjectionSeam(unittest.TestCase):
    def _ctx(self, manager):
        class Ctx:
            _manager = manager
            plugin_id = "hermes-wake"

            def _gateway_injection_allowed(self):
                return True

        return Ctx()

    def _manager(self, **kw):
        defaults = dict(_cli_ref=None, has_tui_message_injector=False,
                        has_gateway_message_injector=False, home_path=Path("."))
        defaults.update(kw)
        return SimpleNamespace(**defaults)

    def test_classic_cli_hidden_uses_hidden_prompt(self):
        from agent.completion_notices.rendering import TimelineNotification
        from hermes_cli.cli_loops_mixin import AutomaticPrompt
        from hermes_cli.plugins_injection import inject_plugin_message
        pending = queue.Queue()
        cli = SimpleNamespace(_agent_running=False, _pending_input=pending, _interrupt_queue=queue.Queue())
        ctx = self._ctx(self._manager(_cli_ref=cli))
        self.assertTrue(inject_plugin_message(ctx, "wake body", "user", session_key=None,
                                              origin=None, hidden=True))
        item = pending.get_nowait()
        self.assertIsInstance(item, TimelineNotification)
        self.assertEqual(item.display_kind, "hidden")
        self.assertEqual(str(item), "wake body")
        self.assertEqual(item.human_text, "")
        self.assertTrue(inject_plugin_message(ctx, "visible body", "user", session_key=None,
                                              origin=None))
        visible = pending.get_nowait()
        self.assertIsInstance(visible, AutomaticPrompt)
        self.assertFalse(hasattr(visible, "display_kind"))

    def test_tui_routing_passes_hidden_keyword(self):
        from hermes_cli.plugins_injection import inject_plugin_message
        calls = []

        class Mgr:
            _cli_ref = None
            has_tui_message_injector = True
            has_gateway_message_injector = False
            home_path = Path(".")

            def inject_tui_message(self, **kw):
                calls.append(kw)
                return True

        ctx = self._ctx(Mgr())
        self.assertTrue(inject_plugin_message(ctx, "wake", "user", session_key="***",
                                              origin=None, hidden=True))
        self.assertEqual(calls[-1]["hidden"], True)
        self.assertEqual(calls[-1]["session_key"], "***")
        self.assertTrue(inject_plugin_message(ctx, "plain", "user", session_key="***", origin=None))
        self.assertEqual(calls[-1]["hidden"], False)

    def test_manager_inject_tui_message_explicit_hidden(self):
        from hermes_cli.plugins import PluginManager
        seen = []

        def old_injector(session_key, content, plugin_id):
            # An injector predating the hidden seam: accepts no hidden kwarg.
            seen.append((session_key, content, plugin_id))
            return True

        mgr = PluginManager.__new__(PluginManager)
        mgr._tui_message_injector = (object(), old_injector)
        sig = inspect.signature(PluginManager.inject_tui_message)
        self.assertIn("hidden", sig.parameters)
        self.assertFalse(sig.parameters["hidden"].default)
        # hidden=False forwards no unexpected kwarg, so the old injector still works.
        self.assertTrue(mgr.inject_tui_message(session_key="sk", content="x", plugin_id="p"))
        self.assertEqual(seen, [("sk", "x", "p")])
        # hidden=True forwards the real keyword.
        hidden_seen = []

        def new_injector(**kw):
            hidden_seen.append(kw)
            return True

        mgr._tui_message_injector = (object(), new_injector)
        self.assertTrue(mgr.inject_tui_message(session_key="sk", content="x", plugin_id="p", hidden=True))
        self.assertEqual(hidden_seen[-1].get("hidden"), True)

    def test_gateway_target_includes_hidden_only_when_set(self):
        from hermes_cli.plugins_injection import inject_plugin_message
        calls = []

        class Mgr:
            _cli_ref = None
            has_tui_message_injector = False
            has_gateway_message_injector = True
            home_path = Path(".")

            def inject_gateway_message(self, **kw):
                calls.append(kw)
                return True

        ctx = self._ctx(Mgr())
        self.assertTrue(inject_plugin_message(ctx, "wake", "user", session_key="sk",
                                              origin=None, hidden=True))
        self.assertTrue(calls[-1]["hidden"])
        self.assertEqual(calls[-1]["session_key"], "sk")
        self.assertTrue(inject_plugin_message(ctx, "plain", "user", session_key="sk", origin=None))
        self.assertNotIn("hidden", calls[-1])


@unittest.skipUnless(os.environ.get("HERMES_AGENT_ROOT"), "core seam tests need a patched hermes-agent tree")
class TuiEnqueueHidden(unittest.TestCase):
    def test_return_types_and_hidden_never_merges(self):
        import tui_gateway.session_auto_continue as sac
        session = {"history_lock": threading.Lock()}
        env1 = sac._enqueue_prompt(session, "user text", None, automatic=True)
        self.assertIsInstance(env1, dict)
        self.assertEqual(env1["text"], "user text")
        self.assertNotIn("_queued_display_kind", env1)
        env2 = sac._enqueue_prompt(session, "wake text", None, automatic=True, display_kind="hidden")
        self.assertIsInstance(env2, dict)
        self.assertIsNot(env2, env1)
        self.assertEqual(env2["_queued_display_kind"], "hidden")
        self.assertEqual(session["queued_prompt"], env1)
        self.assertEqual(env1["text"], "user text")
        self.assertEqual(session["queued_prompts"], [env2])

    def test_hidden_then_visible_stays_separate(self):
        import tui_gateway.session_auto_continue as sac
        session = {}
        hidden = sac._enqueue_prompt(session, "wake", None, automatic=True, display_kind="hidden")
        visible = sac._enqueue_prompt(session, "user", None, automatic=True)
        self.assertIsNot(hidden, visible)
        self.assertEqual(hidden["text"], "wake")
        self.assertEqual(visible["text"], "user")
        self.assertNotIn("_queued_display_kind", visible)
        self.assertEqual(session["queued_prompts"], [visible])

    def test_visible_merge_still_works(self):
        import tui_gateway.session_auto_continue as sac
        session = {}
        a = sac._enqueue_prompt(session, "one", None, automatic=True)
        b = sac._enqueue_prompt(session, "two", None, automatic=True)
        self.assertIs(a, b)
        self.assertEqual(a["text"], "one\n\ntwo")

    def test_duplicate_returns_none(self):
        import tui_gateway.session_auto_continue as sac
        session = {"inflight_turn": {"user": "same text"}}
        self.assertIsNone(sac._enqueue_prompt(session, "same text", None, automatic=True,
                                              display_kind="hidden"))
        self.assertIsNone(sac._enqueue_prompt(session, "same text", None, automatic=True))

    def test_only_hidden_batch_forwards_display_kind(self):
        import tui_gateway.session_auto_continue as sac
        self.assertEqual(sac._batch_display_kind_kwargs("hidden"), {"display_kind": "hidden"})
        for kind in (None, "", "internal_notification", "process_complete", "notice", "user"):
            self.assertEqual(sac._batch_display_kind_kwargs(kind), {})

    def test_claim_batch_splits_hidden_from_visible(self):
        import tui_gateway.session_auto_continue as sac
        session = {}
        wake = sac._enqueue_prompt(session, "wake", None, automatic=True, display_kind="hidden")
        prompt = sac._enqueue_prompt(session, "user asks", None, automatic=True)
        self.assertEqual(sac._ac_claim_batch(session), [wake])
        self.assertEqual(session["queued_prompt"], prompt)
        self.assertIsNone(session.get("queued_prompts"))
        self.assertEqual(sac._ac_claim_batch(session), [prompt])

    def test_claim_batch_visible_then_hidden(self):
        import tui_gateway.session_auto_continue as sac
        session = {}
        prompt = sac._enqueue_prompt(session, "user asks", None, automatic=True)
        wake = sac._enqueue_prompt(session, "wake", None, automatic=True, display_kind="hidden")
        wake2 = sac._enqueue_prompt(session, "wake2", None, automatic=True, display_kind="hidden")
        self.assertEqual(sac._ac_claim_batch(session), [prompt])
        self.assertEqual(sac._ac_claim_batch(session), [wake, wake2])

    def test_batch_display_kind_all_hidden_only(self):
        import tui_gateway.session_auto_continue as sac
        hidden = {"text": "wake", "_queued_display_kind": "hidden"}
        visible = {"text": "user"}
        self.assertEqual(sac._batch_display_kind([hidden]), "hidden")
        self.assertEqual(sac._batch_display_kind([hidden, dict(hidden)]), "hidden")
        self.assertIsNone(sac._batch_display_kind([hidden, visible]))
        self.assertIsNone(sac._batch_display_kind([visible, hidden]))
        self.assertIsNone(sac._batch_display_kind([visible]))
        self.assertIsNone(sac._batch_display_kind([]))

    def test_drain_mixed_queue_keeps_wake_hidden_and_prompt_visible(self):
        import tui_gateway.session_auto_continue as sac
        session = {"history_lock": threading.Lock(), "queued_prompt_generation": 1}
        sac._enqueue_prompt(session, "WAKE TEXT", None, automatic=True, display_kind="hidden")
        prompt = sac._enqueue_prompt(session, "USER TEXT", None, automatic=True)
        recorded = []

        @contextlib.contextmanager
        def admission(s, *_a, **_k):
            yield True

        def submit(rid, sid, sess, text, **kwargs):
            recorded.append((text, kwargs.get("display_kind")))
            sess["running"] = False
            return True

        with mock.patch.multiple(
            sac, create=True,
            _session_turn_admission=admission,
            _transport_is_dead=lambda t: False,
            _attach_session_transport=lambda s, t: None,
            _session_uses_compute_host=lambda s: False,
            _notif_take_for_turn=lambda sid, s: (None, None),
            _notif_release_claim=lambda s, c: None,
            _notif_log_failure=lambda m, e: None,
            _replace_batch_user_rows=lambda s, b, t, d, m=None: None,
            _persist_submit_user_row=lambda s, t, d, **k: None,
            _run_prompt_submit=submit,
            _clear_inflight_turn=lambda s: None,
        ):
            self.assertTrue(sac._drain_queued_prompt("r1", "sid", session))
            self.assertEqual(recorded, [("WAKE TEXT", "hidden")])
            self.assertEqual(session["queued_prompt"], prompt)
            self.assertTrue(sac._drain_queued_prompt("r2", "sid", session))
        self.assertEqual(recorded, [("WAKE TEXT", "hidden"), ("USER TEXT", None)])
        self.assertIsNone(session.get("queued_prompt"))


@unittest.skipUnless(os.environ.get("HERMES_AGENT_ROOT"), "core seam tests need a patched hermes-agent tree")
class TuiPluginInject(unittest.TestCase):
    def _run(self, sessions, enqueue, persist, hidden, content="wake"):
        import tui_gateway.plugin_inject as pi
        drain_called = []

        def drain(*a):
            drain_called.append(a)

        with mock.patch.multiple(
            pi, create=True,
            _sessions=sessions, _sessions_lock=threading.Lock(),
            _enqueue_prompt=enqueue, _persist_queued_user_row=persist,
            _drain_queued_prompt=drain, time=SimpleNamespace(time=lambda: 123.0),
            uuid=uuid, threading=threading, logger=logging.getLogger("seam-test"),
        ):
            ok = pi.inject_tui_session_message(session_key="sk", content=content,
                                               plugin_id="hermes-wake", hidden=hidden)
        return ok, drain_called

    def test_hidden_stamped_at_creation_and_persisted(self):
        import tui_gateway.session_auto_continue as sac
        session = {"session_key": "sk", "running": True, "last_active": 0,
                   "history_lock": threading.Lock()}
        sessions = {"s1": session}
        persisted = []

        def enqueue(s, text, transport, automatic=False, display_kind=None):
            return sac._enqueue_prompt(s, text, transport, automatic=automatic, display_kind=display_kind)

        ok, drained = self._run(sessions, enqueue, lambda s, env, dk: persisted.append((env, dk)), True)
        self.assertTrue(ok)
        env = session["queued_prompt"]
        self.assertEqual(env["_queued_display_kind"], "hidden")
        self.assertEqual(env["text"], "wake")
        self.assertEqual(persisted, [(env, "hidden")])
        self.assertEqual(drained, [])
        self.assertEqual(session["last_active"], 123.0)

    def test_hidden_duplicate_consumed_no_fallthrough(self):
        # None means the wake duplicated the live turn's own text: consume it (True) so the caller
        # never falls through to the gateway with it and it is never drained visible.
        session = {"session_key": "sk", "running": True, "last_active": 0,
                   "history_lock": threading.Lock(), "queued_prompt": {"text": "real user text"}}
        persisted = []
        ok, drained = self._run({"s1": session}, lambda *a, **k: None,
                                lambda s, env, dk: persisted.append((env, dk)), True)
        self.assertTrue(ok)
        self.assertEqual(session["queued_prompt"], {"text": "real user text"})
        self.assertEqual(persisted, [])
        self.assertEqual(drained, [])
        self.assertEqual(session["last_active"], 0)

    def test_hidden_does_not_touch_existing_visible_queue(self):
        import tui_gateway.session_auto_continue as sac
        session = {"session_key": "sk", "running": True, "last_active": 0,
                   "history_lock": threading.Lock()}
        sessions = {"s1": session}
        sac._enqueue_prompt(session, "real user text", None, automatic=True)
        persisted = []

        def enqueue(s, text, transport, automatic=False, display_kind=None):
            return sac._enqueue_prompt(s, text, transport, automatic=automatic, display_kind=display_kind)

        ok, _ = self._run(sessions, enqueue, lambda s, env, dk: persisted.append((env, dk)), True)
        self.assertTrue(ok)
        self.assertEqual(session["queued_prompt"]["text"], "real user text")
        self.assertNotIn("_queued_display_kind", session["queued_prompt"])
        hidden_env = session["queued_prompts"][0]
        self.assertEqual(hidden_env["_queued_display_kind"], "hidden")
        self.assertEqual(persisted[0][1], "hidden")

    def test_visible_injection_has_no_hidden_marker(self):
        import tui_gateway.session_auto_continue as sac
        session = {"session_key": "sk", "running": True, "last_active": 0,
                   "history_lock": threading.Lock()}
        persisted = []

        def enqueue(s, text, transport, automatic=False, display_kind=None):
            return sac._enqueue_prompt(s, text, transport, automatic=automatic, display_kind=display_kind)

        ok, _ = self._run({"s1": session}, enqueue, lambda s, env, dk: persisted.append((env, dk)), False)
        self.assertTrue(ok)
        self.assertNotIn("_queued_display_kind", session["queued_prompt"])
        self.assertEqual(persisted, [])


@unittest.skipUnless(os.environ.get("HERMES_AGENT_ROOT"), "core seam tests need a patched hermes-agent tree")
class GatewayHiddenFlow(unittest.TestCase):
    def _runner(self):
        import gateway.run_plugin_injection as rpi

        class Store:
            async def lookup_by_session_key(self, key):
                return SimpleNamespace(session_id="sid1")

        class Adapter:
            def __init__(self):
                self.events = []

            async def handle_message(self, event):
                self.events.append(event)

        adapter = Adapter()

        class Runner(rpi.GatewayPluginInjectionMixin):
            async_session_store = Store()

            def _plugin_injection_accepting(self):
                return True

            def _delivery_adapter_for(self, source):
                return adapter

            async def _authorize_source_prepared(self, source, fn):
                return True

            def _plugin_injection_authorized(self, *a, **k):
                return True

            def _session_key_for_source(self, source):
                return "sk1"

            def _plugin_injection_scope(self, source, *a, **k):
                @contextlib.asynccontextmanager
                async def cm():
                    yield

                return cm()

        return Runner(), adapter

    def _source(self):
        return SimpleNamespace(platform=SimpleNamespace(value="slack"), chat_id="c1")

    def test_plugin_event_metadata(self):
        import gateway.run_plugin_injection as rpi
        self.assertEqual(rpi.plugin_event_metadata(True), {"display_kind": "hidden"})
        self.assertEqual(rpi.plugin_event_metadata(False), {})

    def test_origin_without_authority_event_is_hidden(self):
        import gateway.run_plugin_injection as rpi
        runner, adapter = self._runner()
        with mock.patch("gateway.session_authorities.active_authority", lambda r: None):
            ok = asyncio.run(runner._dispatch_plugin_origin_injection(
                source=self._source(), content="wake", plugin_id="hermes-wake", hidden=True))
        self.assertTrue(ok)
        self.assertEqual(len(adapter.events), 1)
        event = adapter.events[0]
        self.assertTrue(event.internal)
        self.assertEqual(event.metadata["display_kind"], "hidden")
        self.assertEqual(event.metadata["hermes_plugin_id"], "hermes-wake")
        self.assertEqual(event.metadata["gateway_session_key"], "sk1")

    def test_origin_with_authority_admits_hidden_metadata(self):
        import gateway.run_plugin_injection as rpi
        runner, adapter = self._runner()
        admitted = []

        class Authority:
            async def admit_automation(self, adapter_, event, identity):
                admitted.append(event)

        with mock.patch("gateway.session_authorities.active_authority", lambda r: Authority()):
            ok = asyncio.run(runner._dispatch_plugin_origin_injection(
                source=self._source(), content="wake", plugin_id="hermes-wake", hidden=True))
        self.assertTrue(ok)
        self.assertEqual(len(admitted), 1)
        self.assertEqual(admitted[0].metadata["display_kind"], "hidden")
        self.assertEqual(adapter.events, [])

    def test_origin_visible_has_no_hidden_metadata(self):
        import gateway.run_plugin_injection as rpi
        runner, adapter = self._runner()
        with mock.patch("gateway.session_authorities.active_authority", lambda r: None):
            ok = asyncio.run(runner._dispatch_plugin_origin_injection(
                source=self._source(), content="hello", plugin_id="hermes-wake"))
        self.assertTrue(ok)
        self.assertNotIn("display_kind", adapter.events[0].metadata)

    def test_admit_hidden_in_both_paths(self):
        import gateway.run_plugin_injection as rpi
        runner, adapter = self._runner()
        captured = []

        class Authority:
            async def admit_automation(self, adapter_, event, identity):
                captured.append(event)

        for hidden in (True, False):
            with mock.patch("gateway.session_authorities.active_authority", lambda r: Authority()):
                ok = asyncio.run(runner._admit_plugin_injection(
                    adapter, self._source(), session_key="sk1", session_id="sid1",
                    content="wake", plugin_id="hermes-wake", hidden=hidden))
            self.assertTrue(ok)
            if hidden:
                self.assertEqual(captured[-1].metadata["display_kind"], "hidden")
            else:
                self.assertNotIn("display_kind", captured[-1].metadata)

    def test_schedule_forwards_hidden_to_origin_and_session_branches(self):
        import gateway.run_plugin_injection as rpi
        runner, _ = self._runner()
        seen = []

        async def fake_origin(*, source, content, plugin_id, hidden=False):
            seen.append(("origin", hidden))
            return True

        async def fake_session(*, session_key, content, plugin_id, plugin_home=None, hidden=False):
            seen.append(("session", hidden))
            return True

        runner._plugin_origin_source = lambda origin, **k: self._source()
        runner._plugin_origin_admissible = lambda source, **k: True
        runner._plugin_session_key_admissible = lambda key, **k: True
        runner._dispatch_plugin_origin_injection = fake_origin
        runner._dispatch_plugin_message_injection = fake_session
        runner._plugin_injection_context = None
        runner._background_tasks = set()

        async def go():
            runner._gateway_loop = asyncio.get_running_loop()
            runner._running = True
            self.assertTrue(runner._schedule_plugin_message_injection(
                content="wake", plugin_id="hermes-wake", origin={"chat_id": "c1"},
                plugin_home=Path("."), hidden=True))
            self.assertTrue(runner._schedule_plugin_message_injection(
                content="wake", plugin_id="hermes-wake", session_key="sk1",
                plugin_home=Path("."), hidden=True))
            await asyncio.sleep(0)
            await asyncio.sleep(0)

        asyncio.run(go())
        self.assertEqual(seen, [("origin", True), ("session", True)])

    def test_keyless_admit_forwards_hidden(self):
        import gateway.plugin_keyless_inject as pki
        captured = []

        class Store:
            async def lookup_by_session_key(self, key):
                return SimpleNamespace(session_id="sid1")

        class Runner:
            config = SimpleNamespace(multiplex_profiles=False)
            async_session_store = Store()

            def _plugin_injection_accepting(self):
                return True

            def _adapter_for_source(self, source):
                return "adapter"

            async def _admit_plugin_injection(self, adapter, source, *, session_key, session_id,
                                              content, plugin_id, hidden=False):
                captured.append(hidden)
                return True

        authority = object()
        live = SimpleNamespace(route="sk1", source="src")
        with mock.patch("gateway.session_authorities.active_authority", lambda r: authority):
            ok = asyncio.run(pki.admit(Runner(), authority, live, content="wake",
                                       plugin_id="hermes-wake", hidden=True))
        self.assertTrue(ok)
        self.assertEqual(captured, [True])


@unittest.skipUnless(os.environ.get("HERMES_AGENT_ROOT"), "core seam tests need a patched hermes-agent tree")
class ResponseFiltersHidden(unittest.TestCase):
    def test_display_kind_for_event_and_existing_kinds(self):
        import gateway.response_filters as rf
        hidden_ev = SimpleNamespace(internal=True, metadata={"display_kind": "hidden"}, message_id="m1")
        self.assertEqual(rf.display_kind_for_event(hidden_ev), "hidden")
        plain_internal = SimpleNamespace(internal=True, metadata={}, message_id=None)
        self.assertEqual(rf.display_kind_for_event(plain_internal), "internal_notification")
        user_ev = SimpleNamespace(internal=False, metadata={}, message_id=None)
        self.assertIsNone(rf.display_kind_for_event(user_ev))
        card = SimpleNamespace(internal=True, message_id=None,
                              metadata={"display_kind": "process_complete", "display_text": "done"})
        self.assertEqual(rf.display_kind_for_event(card), "process_complete")
        for kind in ("internal_notification", "process_complete", "async_delegation_complete", "hidden"):
            self.assertTrue(rf.is_machinery_display_kind(kind), kind)
        for kind in (None, "", "user", "notice", "auto_continue"):
            self.assertFalse(rf.is_machinery_display_kind(kind), repr(kind))
        self.assertTrue(rf.silence_allowed("hidden"))

    def test_existing_hidden_admission_row_still_hidden(self):
        import gateway.response_filters as rf
        from gateway.session_display import HIDDEN, display_turn_scope
        event = SimpleNamespace(internal=True, metadata={}, message_id="mid-1")
        with display_turn_scope("mid-1", {"kind": HIDDEN}):
            self.assertEqual(rf.display_kind_for_event(event), "hidden")
        # Outside the admission scope the same event is an ordinary internal notification.
        self.assertEqual(rf.display_kind_for_event(event), "internal_notification")

    def test_non_internal_hidden_metadata_is_not_hidden(self):
        import gateway.response_filters as rf
        ev = SimpleNamespace(internal=False, metadata={"display_kind": "hidden"}, message_id=None)
        self.assertIsNone(rf.display_kind_for_event(ev))


@unittest.skipUnless(os.environ.get("HERMES_AGENT_ROOT"), "core seam tests need a patched hermes-agent tree")
class CliHiddenSeam(unittest.TestCase):
    def test_hidden_prompt_shape(self):
        from agent.completion_notices.rendering import TimelineNotification
        from hermes_cli.cli_loops_mixin import hidden_prompt
        hp = hidden_prompt("wake body")
        self.assertIsInstance(hp, TimelineNotification)
        self.assertEqual(str(hp), "wake body")
        self.assertEqual(hp.display_kind, "hidden")
        self.assertEqual(hp.human_text, "")
        self.assertEqual(hp.verify_at, 0.0)

    def test_stream_preview_skips_hidden_only(self):
        from hermes_cli.cli_loops_mixin import hidden_prompt
        from hermes_cli.cli_stream_mixin import CLIStreamMixin
        with mock.patch.dict(sys.modules, {"cli": None}):
            self.assertIsNone(CLIStreamMixin._print_user_message_preview(object(), hidden_prompt("wake")))
            with self.assertRaises(ImportError):
                CLIStreamMixin._print_user_message_preview(object(), "visible text")

    def test_tui_reads_display_kind_before_unwrapping_text(self):
        from hermes_cli.cli_tui_runtime_mixin import CLITuiRuntimeMixin

        class Wrapper:
            text = "wake body"
            display_kind = "hidden"

            def __bool__(self):
                return True

        events = {}

        class Fake:
            _pending_resume_sessions = []
            _app = SimpleNamespace(invalidate=lambda: None, is_running=True)
            _program_turn_outcome = None
            _should_exit = False
            _pet_turn_error = _pet_reasoning = False

            def _tui_dock_drop_dequeued(self):
                pass

            def _tui_unwrap_input(self, value):
                return value, False, False

            def handle_bang_shell(self, value):
                return False

            def _typed_voice_stop(self, value):
                return False

            def _print_user_message_preview(self, value):
                events["preview"] = value

            def _sync_program_status(self):
                pass

            def _sync_program_resume(self):
                pass

            def _turn_summary_begin(self):
                pass

            def _turn_summary_emit(self):
                pass

            def _pet_react_turn_end(self):
                pass

            def chat(self, text, images=None, voice_input=False):
                events["chat"] = text

            def _tui_after_turn(self, *, user_message="", verify_at=0.0):
                events["reply"] = user_message
                events["verify_at"] = verify_at

        CLITuiRuntimeMixin._tui_process_one_input(Fake(), Wrapper())
        self.assertEqual(events["reply"], "")
        self.assertEqual(events["verify_at"], 0.0)
        self.assertIsInstance(events["chat"], Wrapper)

    def test_tui_hidden_timeline_notification_is_automatic(self):
        from hermes_cli.cli_loops_mixin import hidden_prompt
        from hermes_cli.cli_tui_runtime_mixin import CLITuiRuntimeMixin
        events = {}

        class Fake:
            _pending_resume_sessions = []
            _app = SimpleNamespace(invalidate=lambda: None, is_running=True)
            _program_turn_outcome = None
            _should_exit = False
            _pet_turn_error = _pet_reasoning = False

            def _tui_dock_drop_dequeued(self):
                pass

            def _tui_unwrap_input(self, value):
                return value, False, False

            def handle_bang_shell(self, value):
                return False

            def _typed_voice_stop(self, value):
                return False

            def _print_user_message_preview(self, value):
                events["preview"] = value

            def _sync_program_status(self):
                pass

            def _sync_program_resume(self):
                pass

            def _turn_summary_begin(self):
                pass

            def _turn_summary_emit(self):
                pass

            def _pet_react_turn_end(self):
                pass

            def chat(self, text, images=None, voice_input=False):
                events["chat"] = text

            def _tui_after_turn(self, *, user_message="", verify_at=0.0):
                events["reply"] = user_message
                events["verify_at"] = verify_at

        hp = hidden_prompt("wake body")
        CLITuiRuntimeMixin._tui_process_one_input(Fake(), hp)
        self.assertEqual(events["reply"], "")
        self.assertEqual(events["verify_at"], 0.0)
        self.assertEqual(str(events["chat"]), "wake body")


if __name__ == "__main__":
    unittest.main()

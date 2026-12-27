"""Boundary checks count dispatches and terminal writes, not log intent."""
from unittest.mock import Mock

from council import adapters, engine, tmuxio
from tests.test_engine_dispatch import FakePane
from tests.test_fixes_20260930 import CODEX_IDLE

TOKEN = "CC-DONE-test"
POINTER = "[cli-council] Read the file prompt.md"
AUTO = "Usage limit reset · continuing automatically"
WAIT = "Usage limit reached · continuing automatically at 1am"


class Observed(Exception):
    """End a scripted observation after one new outer-loop poll."""


class ResendCase(FakePane):
    def setUp(self):
        super().setUp()
        self.role.cli = self.command = "codex"
        self.screen = CODEX_IDLE
        self.report = self.eng.c.workspace.parent / "role.md"
        self.resends = []
        self.eng._dispatch = self.dispatch_again
        self.eng._cli_limit_state = engine.Engine._cli_limit_state.__get__(self.eng)
        self.eng.stop_requested = lambda: self.elapsed > 140

    @property
    def elapsed(self):
        return self.clock.t - 1000

    def dispatch_again(self, role, pointer, **kwargs):
        self.resends.append((self.elapsed, pointer, kwargs))
        return False

    def observe(self, pointer=POINTER):
        try:
            return self.eng._await_completion(self.role, self.report, TOKEN, pointer)
        except Observed:
            return "observing"
        except engine.Stop as exc:
            return str(exc)


class QuotaBoundary(ResendCase):
    def setUp(self):
        super().setUp()
        self.eng._handle_limit = lambda role: 1030
        self.eng._limit_confirmed = lambda *a: True
        self.eng._session_alive = self.first_poll

    def first_poll(self, role):
        if self.elapsed:
            raise Observed()
        return True

    def inject(self, signal, at):
        self.clock.t = 1000
        self.resends.clear()
        self.report.unlink(missing_ok=True)
        self.eng.stop_requested = lambda: self.elapsed >= at and signal == "stop"
        def sleep(t):
            self.clock.t += t
            if self.elapsed >= at and signal == "report":
                self.report.write_text(TOKEN)
        self.patch(engine.time, "sleep", sleep)
        self.screen = lambda: AUTO if self.elapsed >= at and signal == "auto" else CODEX_IDLE

    def test_every_wake_including_expiry(self):
        for t in (14, 15, 16, 29, 30):
            for signal in ("stop", "report", "auto"):
                with self.subTest(t=t, signal=signal):
                    self.inject(signal, t)
                    outcome = self.observe()
                    self.assertEqual(self.resends, [])
                    if signal == "stop":
                        self.assertEqual(outcome, "user stop")

    def test_expired_on_entry_and_no_report_parameter(self):
        self.screen = WAIT
        self.assertEqual(self.eng._wait_for_reset(self.role, 0), "resumed")
        self.screen = AUTO
        self.assertEqual(self.eng._wait_for_reset(self.role, 999), "resumed")
        self.screen = CODEX_IDLE
        self.assertEqual(self.eng._wait_for_reset(self.role, 999), "ready")
        self.report.write_text(TOKEN)
        self.assertEqual(self.eng._wait_for_reset(self.role, 0, self.report, TOKEN), "resumed")

    def test_normal_once_even_with_old_marker(self):
        self.report.write_text(TOKEN + "-old")
        self.assertEqual(self.observe(), "dead")
        self.assertEqual(self.resends, [(30, POINTER + engine._RESUME_NOTE, {"redispatch": True})])

    def test_no_pointer_or_unreadable_or_busy(self):
        for frame, ptr in (("", POINTER), ("unrecognised", POINTER), ("esc to interrupt", POINTER),
                           (CODEX_IDLE, ""), (CODEX_IDLE, " ")):
            with self.subTest(frame=frame, ptr=ptr):
                self.clock.t = 1000
                self.screen = frame
                self.resends.clear()
                self.observe(ptr)
                self.assertEqual(self.resends, [])

    def test_immediate_resend_rechecks_report_and_auto_wait(self):
        def handle(role):
            self.report.write_text(TOKEN)
            return 0
        self.eng._handle_limit = handle
        self.eng._session_alive = Mock(side_effect=[True, Observed()])
        self.observe()
        self.assertEqual(self.resends, [])
        self.report.unlink()
        self.eng._session_alive = Mock(side_effect=[True, Observed()])
        self.eng._handle_limit = lambda role: setattr(self, "screen", WAIT) or 0
        self.observe()
        self.assertEqual(self.resends, [])

    def test_after_confirmed_switch_only_new_pane_gets_one_resend(self):
        self.role.fallback = ("claude:opus",)
        self.eng.c.on_rate_limit = "switch"
        def launch(role, cmd):
            self.pane, self.command = "%9", "claude"
            self.screen = "❯\n⏵⏵ bypass permissions on (shift+tab to cycle)"
            return True
        self.eng._launch_role_session = launch
        self.eng._handle_limit = engine.Engine._handle_limit.__get__(self.eng)
        self.eng._dispatch = engine.Engine._dispatch.__get__(self.eng)
        self.eng._session_alive = Mock(side_effect=[True, Observed()])
        self.patch(tmuxio, "_tmux", Mock(wraps=self.tmux))
        self.observe()
        self.assertEqual(self.writes, ["paste", "Enter"])
        writes = [c.args for c in tmuxio._tmux.call_args_list if c.args[0] in ("paste-buffer", "send-keys")]
        self.assertTrue(all("%9" in a for a in writes), writes)

    def test_replacement_during_reset_is_not_an_authorised_switch(self):
        self.eng._handle_limit = lambda r: setattr(self, "pane", "%9") or 1030
        self.observe()
        self.assertEqual(self.resends, [])

    def test_stop_or_report_at_last_write_boundary(self):
        for signal in ("stop", "report", "auto"):
            with self.subTest(signal=signal):
                self.inject("none", 0)
                self.writes.clear()
                def interrupt():
                    if signal == "stop":
                        self.eng.stop_requested = lambda: True
                    elif signal == "report":
                        self.report.write_text(TOKEN)
                    else:
                        self.screen = AUTO
                self.on_load = interrupt
                self.eng._dispatch = engine.Engine._dispatch.__get__(self.eng)
                self.observe()
                self.assertEqual(self.writes, [])


class CompactBoundary(ResendCase):
    def setUp(self):
        super().setUp()
        self.command_calls = []
        self.ready = 8
        self.patch(adapters.get("codex"), "needs_compact", lambda s:
                   ("full", "/compact") if self.elapsed < self.ready else None)
        def compact(*args, **kwargs):
            if self.command_calls:
                raise Observed()
            self.command_calls.append(args)
        self.patch(tmuxio, "dispatch_line", compact)

    def test_stop_never_resends(self):
        for ready in (8, 999):
            with self.subTest(ready=ready):
                self.command_calls.clear()
                self.resends.clear()
                self.clock.t = 1000
                self.ready = ready
                self.eng.stop_requested = lambda: self.elapsed >= 1
                self.assertEqual(self.observe(), "user stop")
                self.assertEqual(self.resends, [])

    def test_confirmed_ready_once_and_refusal_is_failure(self):
        self.assertEqual(self.observe(), "dead")
        self.assertEqual(self.resends, [(8, POINTER + engine._RESUME_NOTE, {"after_compact": True})])

    def test_empty_pointer(self):
        self.observe("   ")
        self.assertEqual(self.resends, [])

    def test_report_arrives_during_compaction(self):
        def sleep(t):
            self.clock.t += t
            if not self.report.exists():
                self.report.write_text(TOKEN)
        self.patch(engine.time, "sleep", sleep)
        self.assertEqual(self.observe(), "ok")
        self.assertEqual(self.resends, [])

    def test_missing_session_and_replacement(self):
        self.eng._session_alive = lambda r: self.elapsed < 4
        self.assertEqual(self.observe(), "dead")
        self.assertEqual(self.resends, [])

    def test_unexpected_new_target(self):
        def sleep(t):
            self.clock.t += t
            self.pane = "%33"
        self.patch(engine.time, "sleep", sleep)
        self.observe()
        self.assertEqual(self.resends, [])

    def test_self_resumed(self):
        self.screen = lambda: AUTO if self.elapsed >= 4 else CODEX_IDLE
        self.observe()
        self.assertEqual(self.resends, [])
        self.assertEqual(len(self.command_calls), 1)

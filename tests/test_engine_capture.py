"""Only fresh evidence from the same terminal can release a human wait."""
import subprocess
import unittest
from unittest.mock import Mock

from council import engine, tmuxio
from tests.test_fixes_20260930 import FakeClock, Patched, make_engine
from tests.test_oauth_expiry import EXPIRED, IDLE


class CaptureTests(Patched):
    def test_structured_and_legacy_views(self):
        call = Mock(return_value=subprocess.CompletedProcess([], 1, b"stale", b"error"))
        self.patch(tmuxio, "_tmux", call)
        self.assertEqual(tmuxio.capture("demo", "private", lines=7, esc=True), "stale")
        args = call.call_args
        frame = tmuxio.capture_result("demo", "private", lines=7, esc=True)
        self.assertEqual(call.call_args, args)
        self.assertEqual((frame.ok, frame.returncode, frame.text), (False, 1, "stale"))
        self.assertGreater(frame.at, 0)
        call.side_effect = subprocess.TimeoutExpired("capture-pane", 5)
        self.assertFalse(tmuxio.capture_result("demo").ok)


class HumanWait(Patched):
    def setUp(self):
        self.eng, self.role = make_engine("claude")
        self.clock = FakeClock()
        self.patch(engine.time, "sleep", self.clock.sleep)
        self.patch(engine, "_now", self.clock.now)
        self.notify = Mock()
        self.patch(engine, "_notify", self.notify)
        self.frame = (0, EXPIRED)
        self.pane, self.command = "%1", "claude"
        self.calls = []
        self.patch(tmuxio, "_tmux", self.tmux)
        self.eng.stop_requested = lambda: self.clock.t >= 1013

    def tmux(self, op, *args, **kwargs):
        self.calls.append(op)
        if op == "display-message":
            return subprocess.CompletedProcess([], 0, (
                f"{self.role.session}\t900\t$0\t{self.pane}\t700\tclaude\t0\t{self.command}\n").encode(), b"")
        self.assertEqual(op, "capture-pane")
        value = self.frame() if callable(self.frame) else self.frame
        if value is None:
            raise subprocess.TimeoutExpired("capture-pane", 5)
        rc, text = value
        return subprocess.CompletedProcess([], rc, text.encode(), b"")

    def events(self):
        return [x["kind"] for x in self.eng.journal_events]

    def test_bad_or_unknown_frames_never_clear(self):
        for frame in [(0, EXPIRED), (1, ""), (1, IDLE), (0, "  \n"), (0, "─┄⠴─"),
                      (0, "unrecognised screen"), None]:
            with self.subTest(frame=frame):
                self.eng.journal_events.clear()
                self.frame = frame
                self.clock.t = 1000
                with self.assertRaisesRegex(engine.Stop, "user stop"):
                    self.eng._handle_waiting(self.role, "login")
                self.assertEqual(self.events().count("waiting_human"), 1)
                self.assertNotIn("waiting_cleared", self.events())
                self.assertFalse(set(self.calls) - {"display-message", "capture-pane"})

    def test_recovery_and_one_notification(self):
        self.frame = lambda: (0, EXPIRED) if self.clock.t < 1006 else (0, IDLE)
        self.eng._handle_waiting(self.role, "login")
        self.assertEqual(self.events(), ["waiting_human", "waiting_cleared"])
        self.notify.assert_called_once()

    def test_changed_or_lost_target_is_not_a_recovery(self):
        def replace(t):
            self.clock.sleep(t)
            self.pane = "%7"
            self.command = "less"  # same session tag, unrelated foreground program
        self.patch(engine.time, "sleep", replace)
        self.frame = (0, IDLE)
        with self.assertRaises(engine.Stop):
            self.eng._handle_waiting(self.role, "login")
        self.assertNotIn("waiting_cleared", self.events())

    def test_replacement_with_the_expected_cli_can_provide_fresh_evidence(self):
        def replace(t):
            self.clock.sleep(t)
            self.pane = "%7"
        self.patch(engine.time, "sleep", replace)
        self.frame = (0, IDLE)
        self.eng._handle_waiting(self.role, "login")
        self.assertEqual(self.events(), ["waiting_human", "waiting_cleared"])
        self.assertGreaterEqual(self.clock.t, 1006)

    def test_replacement_cannot_clear_a_change_wait_against_the_old_baseline(self):
        def replace(t):
            self.clock.sleep(t)
            self.pane = "%7"
        self.patch(engine.time, "sleep", replace)
        self.frame = lambda: (0, EXPIRED if self.pane == "%1" else IDLE)
        with self.assertRaisesRegex(engine.Stop, "user stop"):
            self.eng._wait_for_screen_change(self.role, "dialog")
        self.assertNotIn("waiting_cleared", self.events())

    def test_legacy_tag_requires_confident_foreground_and_no_conflicting_session_tag(self):
        self.patch(tmuxio, "session_cli", lambda *_: "")
        self.frame = (0, IDLE)
        for cmd, tag, expected in (("claude", "", IDLE), ("node", "", ""),
                                   ("kimi", "", ""), ("claude", "kimi", "")):
            pane = tmuxio.Pane(("900", "$0", "%1", "700", tag), cmd, False)
            self.patch(tmuxio, "pane_info", lambda *_: pane)
            self.assertEqual(self.eng._target_screen(self.role, pane), expected)
        pane = tmuxio.Pane(("900", "$0", "%1", "700", ""), "claude", False)
        self.patch(tmuxio, "session_cli", lambda *_: "kimi")
        self.assertEqual(self.eng._target_screen(self.role, pane), "")

    def test_confirmed_session_loss(self):
        self.eng._session_alive = lambda role: False
        self.frame = (1, "")
        with self.assertRaises(engine.Stop):
            self.eng._handle_waiting(self.role, "login")
        self.assertIn("session_gone", self.events())
        self.assertNotIn("waiting_cleared", self.events())

    def test_missing_baseline_must_be_rebuilt(self):
        self.frame = lambda: (1, "") if self.clock.t < 1003 else (0, IDLE)
        with self.assertRaisesRegex(engine.Stop, "user stop"):
            self.eng._wait_for_screen_change(self.role, "dialog")
        self.assertNotIn("waiting_cleared", self.events())

    def test_lost_capture_is_not_a_change(self):
        self.frame = lambda: ((0, "dialog") if self.clock.t == 1000 else
                              (0, "Working… esc to interrupt") if self.clock.t >= 1009 else (1, ""))
        self.eng._wait_for_screen_change(self.role, "dialog")
        self.assertGreaterEqual(self.clock.t, 1009)
        self.assertEqual(self.events().count("waiting_cleared"), 1)

    def test_foreground_change_during_capture_cannot_clear_a_wait(self):
        def stale():
            self.command = "less"
            return 0, IDLE
        self.frame = stale
        with self.assertRaisesRegex(engine.Stop, "user stop"):
            self.eng._handle_waiting(self.role, "login")
        self.assertNotIn("waiting_cleared", self.events())

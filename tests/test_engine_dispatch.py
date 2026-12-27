"""Drive the real readiness, paste and retry paths with a fake tmux and clock."""
import subprocess
from unittest.mock import Mock

from council import engine, tmuxio
from tests.test_fixes_20260930 import (FIX, KIMI_BUSY, KIMI_LEFT, POINTER, FakeClock, Patched, make_engine)

FOOTER = "Never Ask  K3 thinking: max"
MENU = (FIX / "switch-kimi-model-dialog-2026-10-09.txt").read_text()
THINKING = (FIX / "kimi-thinking-spinner-2026-10-01.txt").read_text()


def box(text=""):
    return "╭──────────────────╮\n│ > " + text + "   │\n╰──────────────────╯\n" + FOOTER


class FakePane(Patched):
    def setUp(self):
        self.eng, self.role = make_engine("kimi")
        self.role.event_log = ""
        self.clock = FakeClock()
        self.patch(engine, "_now", self.clock.now)
        self.patch(engine.time, "sleep", self.clock.sleep)
        self.patch(engine, "_notify", lambda *a: None)
        self.patch(engine.ledger, "ensure_pane_log", lambda *a: None)
        self.patch(tmuxio, "is_shell", lambda *a, **k: False)
        self.patch(tmuxio, "_tmux", self.tmux)
        self.screen, self.rc = box(), 0
        self.pane, self.command, self.mode = "%1", "kimi", 0
        self.writes, self.loaded = [], ""
        self.on_load = self.on_paste = lambda: None
        self.eng._pause_for_decision = Mock(return_value={"choice": "stop", "value": ""})

    def tmux(self, op, *args, **kwargs):
        rc, out = 0, ""
        if op == "display-message":
            out = f"{self.role.session}\t1234\t$7\t{self.pane}\t5678\t{self.role.cli}\t{self.mode}\t{self.command}\n"
        elif op == "capture-pane":
            out = self.screen() if callable(self.screen) else self.screen
            rc = self.rc
        elif op == "load-buffer":
            self.loaded = kwargs["input_text"]
            self.on_load()
        elif op == "paste-buffer":
            self.writes.append("paste")
            self.screen = box(self.loaded)
            self.on_paste()
        elif op == "send-keys":
            self.writes.append(args[-1])
            self.screen = KIMI_BUSY
        else:
            self.assertEqual(op, "delete-buffer")
        return subprocess.CompletedProcess([], rc, out.encode(), b"")

    def dispatch(self):
        return self.eng._dispatch(self.role, POINTER)


class CancelledDispatch(FakePane):
    def test_already_stopped_and_group_cancel(self):
        self.eng.stop_requested = engine.Engine.stop_requested.__get__(self.eng)
        self.eng._group_abort = "other member stopped"
        with self.assertRaisesRegex(engine.Stop, "user stop"):
            self.dispatch()
        self.assertEqual(self.writes, [])

    def test_stop_at_first_second_and_retry_deadline(self):
        self.screen = KIMI_LEFT
        for offset in (1, 12):
            with self.subTest(offset=offset):
                self.clock.t = 1000
                self.eng.stop_requested = lambda: self.clock.t >= 1000 + offset
                with self.assertRaisesRegex(engine.Stop, "user stop"):
                    self.eng._confirm_submitted(self.role, POINTER)
                self.assertEqual(self.writes, [])

    def test_stop_after_loading_before_paste(self):
        self.on_load = lambda: setattr(self.eng, "stop_requested", lambda: True)
        with self.assertRaisesRegex(engine.Stop, "user stop"):
            self.dispatch()
        self.assertEqual(self.writes, [])

    def test_stop_during_settle(self):
        self.eng.stop_requested = lambda: self.clock.t >= 1000.25
        with self.assertRaisesRegex(engine.Stop, "user stop"):
            self.dispatch()
        self.assertEqual(self.writes, ["paste"])

    def test_no_retry_on_changed_target_error_dialog_or_history(self):
        for attr, value in (("pane", "%9"), ("command", "zsh"), ("mode", 1), ("rc", 1),
                            ("screen", POINTER + "\n" + box()), ("screen", box(POINTER + "edited")),
                            ("screen", box(POINTER) + "\nPress enter to continue")):
            with self.subTest(change=attr, value=value):
                self.writes.clear()
                self.screen = KIMI_LEFT
                old = getattr(self, attr)
                def sleep(t):
                    self.clock.sleep(t)
                    setattr(self, attr, value)
                self.patch(engine.time, "sleep", sleep)
                self.eng._confirm_submitted(self.role, POINTER)
                self.assertEqual(self.writes, [])
                setattr(self, attr, old)

    def test_stop_during_final_capture_warns_about_unsubmitted_text(self):
        def late_stop():
            self.eng.stop_requested = lambda: True
            return box(POINTER)
        self.on_paste = lambda: setattr(self, "screen", late_stop)
        with self.assertRaisesRegex(engine.Stop, "user stop"):
            self.dispatch()
        self.assertEqual(self.writes, ["paste"])
        self.assertIn("paste_unsubmitted", [e["kind"] for e in self.eng.journal_events])

    def test_capture_or_idle_timeout_can_be_stopped_at_startup(self):
        self.eng.stop_requested = lambda: self.clock.t >= 1001
        with self.assertRaisesRegex(engine.Stop, "user stop"):
            self.eng._settle_launches([self.role])
        self.assertEqual(self.clock.t, 1001)
        self.assertEqual(self.writes, [])

    def test_manual_fill_only_and_bare_shell_refusal(self):
        tmuxio.paste_text("pane", "人工草稿", submit=False)
        self.assertEqual(self.writes, ["paste"])
        self.patch(tmuxio, "is_shell", lambda *a, **k: True)
        with self.assertRaisesRegex(RuntimeError, "DEAD guard"):
            tmuxio.paste_text("pane", "anything")
        self.assertEqual(self.writes, ["paste"])


class VisibleComposerGuard(FakePane):
    def test_edit_between_paste_and_first_enter_requires_review(self):
        for cli, marker, footer in (("claude", "❯", "─" * 20 + "\nshift+tab to cycle"),
                                    ("codex", "»", "gpt-6-astra high · ~/demo"),
                                    ("agy", ">", "? for shortcuts"),
                                    ("muse", "❯", "muse-demo · ~/demo · YOLO")):
            with self.subTest(cli=cli):
                self.role.cli = self.command = cli
                self.screen = f"{marker} \n{footer}"
                self.writes.clear()
                self.on_paste = lambda: setattr(self, "screen", f"{marker} {POINTER} edit\n{footer}")
                with self.assertRaisesRegex(engine.Stop, "user stop"):
                    self.dispatch()
                self.assertEqual(self.writes, ["paste"])
                self.assertEqual(self.eng._pause_for_decision.call_args.args[0], "dispatch_review")

    def test_correct_prompt_wrapped_at_space_or_midword_still_submits(self):
        for cli, marker, fixture, placeholder in (
                ("claude", "❯", "switch-claude-after-s-2026-10-09.txt", "❯\u00a0"),
                ("codex", "»", "codex-idle-after-report-2026-09-30.txt", "» Ask Codex to do anything")):
            for cut in (POINTER.index(" Read"), POINTER.index("Read") + 2):
                with self.subTest(cli=cli, cut=cut):
                    self.role.cli = self.command = cli
                    self.screen = (FIX / fixture).read_text()
                    self.assertIn(placeholder, self.screen)
                    prompt = f"{marker} {POINTER[:cut]}\n  {POINTER[cut:]}"
                    pasted = self.screen.replace(placeholder, prompt)
                    self.on_paste = lambda: setattr(self, "screen", pasted)
                    self.writes.clear()
                    self.assertTrue(self.dispatch())
                    self.assertEqual(self.writes, ["paste", "Enter"])


class KimiGuard(FakePane):
    def blocked(self):
        self.eng.stop_requested = lambda: self.clock.t >= 1012
        try:
            self.eng.ensure_ready(self.role)
            self.dispatch()
        except engine.Stop:
            pass
        self.assertEqual(self.writes, [])
        self.assertNotIn("dispatch_refused", [e["kind"] for e in self.eng.journal_events])

    def test_existing_multiline_pointer(self):
        self.screen = KIMI_LEFT
        self.blocked()

    def test_model_menu(self):
        self.screen = MENU
        self.blocked()

    def test_chinese_draft(self):
        self.screen = box("人工草稿")
        self.blocked()

    def test_only_footer_even_when_learned_ready(self):
        self.patch(engine.guidance, "says_ready", lambda *a: True)
        self.screen = FOOTER
        self.blocked()

    def test_draft_appears_at_paste_boundary(self):
        self.on_load = lambda: setattr(self, "screen", box("人工草稿"))
        self.blocked()

    def test_thinking_waits(self):
        self.screen = THINKING
        self.blocked()

    def test_no_enter_after_user_edit(self):
        self.on_paste = lambda: setattr(self, "screen", box(POINTER + " edit"))
        with self.assertRaises(engine.Stop):
            self.dispatch()
        self.assertEqual(self.writes, ["paste"])

    def test_no_enter_after_replacement_or_shell(self):
        for attr, change in [("pane", "%3"), ("command", "zsh")]:
            with self.subTest(change=attr):
                self.writes.clear()
                self.screen = box()
                self.on_paste = lambda: setattr(self, attr, change)
                with self.assertRaises(engine.Stop):
                    self.dispatch()
                self.assertEqual(self.writes, ["paste"])

    def test_empty_and_history(self):
        self.screen = KIMI_LEFT + "\n" + box()
        self.eng.ensure_ready(self.role)
        self.assertTrue(self.dispatch())
        self.assertEqual(self.writes, ["paste", "Enter"])

    def test_clear_draft_then_submit_once(self):
        self.screen = lambda: box("旧草稿") if self.clock.t < 1006 else box()
        self.eng.ensure_ready(self.role)
        self.assertGreaterEqual(self.clock.t, 1006)
        self.assertTrue(self.dispatch())
        self.assertEqual(self.writes, ["paste", "Enter"])

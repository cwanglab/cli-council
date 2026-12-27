"""2026-10-09 — model / effort changes are applied inside the live session, not by rebuilding it.

council/switching.py drives each CLI's *session-only* path (never the one that writes the CLI's global default):
  claude  /model picker: ↑/↓ row, ←/→ effort gauge, `s` = "Set model to X for this session only [with Y effort]"
  kimi    /model dialog: type to filter, Alt+S = "Switched to X with thinking Y for this session only."
  muse    /model + /effort write the global default, but `muse resume <id> --model … -c 'reasoning_effort="…"'` restores the
          transcript with the new flags → /quit, read the id, resume in the same pane. (`--reasoning-effort` would itself
          write the global default at launch, so the adapter passes effort with -c, "for this run".)
  codex / agy: their commands write the global default (verified) → unsupported, the UI offers a relaunch instead.
The fakes below replay the real screens captured in tests/fixtures/switch-*-2026-10-09.txt; no tmux is touched.
"""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from council import adapters, switching

FIX = Path(__file__).resolve().parent / "fixtures"
CLAUDE_ROWS = ["Default (recommended)", "Opus 5.5", "Fable 5.1", "Sonnet 5.5", "Haiku 5.5", "Haiku 4.5", "Sonnet 5",
               "Opus 5", "Fable 5", "Opus 4.8", "Opus 4.7", "Opus 4.6", "Sonnet 4.6"]        # order seen 2026-10-09
GAUGE_WORD = {"low": "Low", "medium": "Medium", "high": "High", "xhigh": "xHigh", "max": "Max"}


class FakeClaude:
    """The claude 2.1.295 /model picker as a state machine; renders screens shaped like the real captures."""

    def __init__(self, current="Sonnet 5.5", effort="high", opens=True):
        self.current, self.effort, self.opens = current, effort, opens
        self.open, self.cursor, self.keys, self.lines, self.hints = False, CLAUDE_ROWS.index(current), [], [], []

    def screen(self):
        out = [f"▝▜██████▀  {self.current} with {self.effort} effort · Claude Max"] + [f"  ⎿  {h}" for h in self.hints]
        if self.open:
            out += ["  Select model"]
            for i, name in enumerate(CLAUDE_ROWS):
                cur = "❯" if i == self.cursor else " "
                tick = " ✔" if name == self.current else ""
                out.append(f"  {cur} {i + 1}.  {name}{tick}            For some kind of work")
            out += [f"  ● {GAUGE_WORD[self.effort]} effort ←/→ to adjust",
                    "  Enter to set as default · s to use this session only · Esc to cancel"]
        else:
            out += ["❯ ", "  ⏵⏵ bypass permissions on (shift+tab to cycle)" + (f"   ◉ {self.effort} ·" if self.effort != "high" else "")]
        return "\n".join(out) + "\n"

    def line(self, text):
        self.lines.append(text)
        if text == "/model" and self.opens:
            self.open = True

    def key(self, k):
        self.keys.append(k)
        if not self.open:
            return
        if k == "Down":
            self.cursor = (self.cursor + 1) % len(CLAUDE_ROWS)
        elif k == "Up":
            self.cursor = (self.cursor - 1) % len(CLAUDE_ROWS)
        elif k in ("Left", "Right"):
            i = switching.CLAUDE_EFFORTS.index(self.effort) + (1 if k == "Right" else -1)
            self.effort = switching.CLAUDE_EFFORTS[max(0, min(len(switching.CLAUDE_EFFORTS) - 1, i))]
        elif k == "s":
            self.open = False
            name = CLAUDE_ROWS[self.cursor]
            self.current = "Fable 5.1" if name.startswith("Default") else name
            self.hints.append(f"Set model to {self.current} for this session only with {self.effort} effort")
        elif k == "Escape":
            self.open = False
            self.hints.append(f"Kept model as {self.current}")

    def literal(self, text):
        raise AssertionError("claude's picker takes keys, not typed text")

    def wait(self, s):
        pass


class ClaudeSwitchesInsideTheSession(unittest.TestCase):
    def test_model_and_effort_move_the_cursor_and_the_gauge_then_press_s(self):
        io = FakeClaude(current="Sonnet 5.5", effort="high")
        self.assertEqual(switching.switch(io, "claude", "fable", "max"), "")
        self.assertEqual(io.lines, ["/model"])
        self.assertEqual(io.keys, ["Up", "Right", "Right", "s"])            # row 4 → 3; high → xhigh → max
        self.assertEqual(io.hints[-1], "Set model to Fable 5.1 for this session only with max effort")
        self.assertEqual(adapters.get("claude").identity(io.screen()), "Fable 5.1 · max")

    def test_effort_only_leaves_the_row_alone(self):
        io = FakeClaude(current="Fable 5.1", effort="max")
        self.assertEqual(switching.switch(io, "claude", "", "high"), "")
        self.assertEqual(io.keys, ["Left", "Left", "s"])
        self.assertEqual(io.current, "Fable 5.1")
        self.assertEqual(io.effort, "high")

    def test_a_family_alias_picks_the_newest_row_of_that_family(self):
        io = FakeClaude(current="Sonnet 5.5", effort="high")
        self.assertEqual(switching.switch(io, "claude", "opus", ""), "")
        self.assertEqual(io.current, "Opus 5.5")                            # row 2, not "Opus 5" (row 8)
        self.assertEqual(io.keys, ["Up", "Up", "s"])

    def test_a_full_model_id_picks_that_exact_version(self):
        io = FakeClaude(current="Sonnet 5.5", effort="high")
        self.assertEqual(switching.switch(io, "claude", "claude-sonnet-5", ""), "")
        self.assertEqual(io.current, "Sonnet 5")
        self.assertEqual(io.keys, ["Down", "Down", "Down", "s"])

    def test_a_far_row_is_reached_by_walking_down_with_wrap_around(self):
        io = FakeClaude(current="Opus 5.5", effort="high")
        self.assertEqual(switching.switch(io, "claude", "claude-sonnet-4-6", ""), "")
        self.assertEqual(io.current, "Sonnet 4.6")

    def test_an_unknown_model_name_is_refused_before_anything_is_typed(self):
        io = FakeClaude()
        why = switching.switch(io, "claude", "gpt-6-astra", "")
        self.assertIn("不认识的 claude 模型名", why)
        self.assertEqual((io.lines, io.keys), ([], []))

    def test_an_unknown_effort_is_refused_before_anything_is_typed(self):
        io = FakeClaude()
        self.assertIn("effort 只认", switching.switch(io, "claude", "fable", "ultra"))
        self.assertEqual((io.lines, io.keys), ([], []))

    def test_a_picker_that_never_opens_is_reported_and_nothing_else_is_pressed(self):
        io = FakeClaude(opens=False)
        self.assertIn("没有打开", switching.switch(io, "claude", "fable", ""))
        self.assertEqual(io.keys, [])

    def test_a_model_missing_from_the_list_closes_the_picker_with_escape(self):
        io = FakeClaude()
        why = switching.switch(io, "claude", "claude-opus-9", "")
        self.assertIn("找不到", why)
        self.assertEqual(io.keys[-1], "Escape")
        self.assertFalse(io.open)
        self.assertEqual(io.current, "Sonnet 5.5")

    def test_the_real_picker_capture_parses(self):
        rows = switching._cl_rows((FIX / "switch-claude-model-picker-2026-10-09.txt").read_text())
        self.assertEqual([r[1] for r in rows][:4], ["Default (recommended)", "Opus 5.5", "Fable 5.1", "Sonnet 5.5"])
        self.assertEqual([r[0] for r in rows if r[2]], [4])                 # ❯ on the current model
        self.assertEqual(switching._cl_pick(rows, ("fable", "")), 3)
        self.assertEqual(switching._cl_pick(rows, ("sonnet", "5")), 7)
        self.assertEqual(switching._cl_pick(rows, ("default", "")), 1)


KIMI_ROWS = ["K2.8 Preview", "K2.7 Code Highspeed", "K3", "K3-256k"]


class FakeKimi:
    LEVELS = ["low", "high", "max"]
    DEFAULT = {"K2.8 Preview": "high", "K2.7 Code Highspeed": "high", "K3": "max", "K3-256k": "high"}   # the dialog's gauge default

    def __init__(self, current="K3", thinking="max"):
        self.current, self.thinking = current, thinking
        self.open, self.filter, self.cursor, self.keys, self.lines, self.typed, self.hints = False, "", 0, [], [], [], []
        self.gauge = thinking

    def rows(self):
        return [r for r in KIMI_ROWS if self.filter.lower() in r.lower()]

    def screen(self):
        out = [f"   {h}" for h in self.hints]
        if self.open:
            out += ["  Select a model", "  Tab toggle provider · ↑↓ navigate · Enter select · Alt+S session-only · Esc cancel",
                    "   All   Kimi Code", f"  Search: {self.filter}"]
            for i, r in enumerate(self.rows()):
                out.append(f"   {'❯' if i == self.cursor else ' '} {r}  Kimi Code{' ← current' if r == self.current else ''}")
            out += [f"  {len(self.rows())} / {len(KIMI_ROWS)}", "  Thinking  (←→ to switch)",
                    "   " + "    ".join(f"[ {l.title()} ]" if l == self.gauge else l.title() for l in self.LEVELS)]
        out += ["│ >", f" Never Ask  {self.current} thinking: {self.thinking}  /tmp/ws"]
        return "\n".join(out) + "\n"

    def line(self, text):
        self.lines.append(text)
        if text == "/model":
            self.open, self.filter, self.cursor = True, "", KIMI_ROWS.index(self.current)

    def literal(self, text):
        self.typed.append(text)
        self.filter += text
        self.cursor = 0
        self.gauge = self.DEFAULT[self.rows()[0]] if self.rows() else self.gauge   # the real dialog jumps to the row's default

    def key(self, k):
        self.keys.append(k)
        if not self.open:
            return
        if k == "Down":
            self.cursor = min(self.cursor + 1, len(self.rows()) - 1)
            self.gauge = self.DEFAULT[self.rows()[self.cursor]]
        elif k == "Up":
            self.cursor = max(self.cursor - 1, 0)
            self.gauge = self.DEFAULT[self.rows()[self.cursor]]
        elif k in ("Left", "Right"):
            i = self.LEVELS.index(self.gauge) + (1 if k == "Right" else -1)
            self.gauge = self.LEVELS[max(0, min(len(self.LEVELS) - 1, i))]
        elif k == "M-s":
            self.open = False
            self.current, self.thinking = self.rows()[self.cursor], self.gauge
            self.hints.append(f"Switched to {self.current} with thinking {self.thinking} for this session only.")
        elif k == "Escape":
            self.open = False

    def wait(self, s):
        pass


class KimiSwitchesInsideTheSession(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(switching, "KIMI_CONFIG", Path("/nonexistent/kimi/config.toml"))   # display name = id tail
        p.start()
        self.addCleanup(p.stop)

    def test_type_to_filter_then_alt_s_keeping_the_sessions_thinking_level(self):
        io = FakeKimi(current="K3", thinking="max")
        self.assertEqual(switching.switch(io, "kimi", "kimi-code/k3-256k", ""), "")
        self.assertEqual(io.lines, ["/model"])
        self.assertEqual(io.typed, ["k3-256k"])
        self.assertEqual(io.keys, ["Right", "M-s"], "the gauge jumped to the row's default (high); one Right restores max")
        self.assertEqual(io.hints[-1], "Switched to K3-256k with thinking max for this session only.")
        self.assertEqual(adapters.get("kimi").identity(io.screen()), "K3-256k · max")

    def test_the_gauge_is_left_alone_when_it_already_shows_the_sessions_level(self):
        io = FakeKimi(current="K2.8 Preview", thinking="high")
        self.assertEqual(switching.switch(io, "kimi", "kimi-code/k3-256k", ""), "")
        self.assertEqual(io.keys, ["M-s"])
        self.assertEqual(io.thinking, "high")

    def test_the_real_gauge_lines_parse(self):
        self.assertEqual(switching._km_gauge("  Thinking  (←→ to switch)\n     Low    [ High ]    Max\n"), (["low", "high", "max"], "high"))
        self.assertEqual(switching._km_gauge("│  Thinking  (←→ to switch)\n│   [ Low ]    High      Max\n"), (["low", "high", "max"], "low"))
        self.assertEqual(switching._km_gauge("nothing here\n"), (None, None))

    def test_the_cursor_walks_to_the_exact_name_when_the_filter_keeps_several_rows(self):
        io = FakeKimi(current="K2.8 Preview")
        self.assertEqual(switching.switch(io, "kimi", "kimi-code/k3", ""), "")      # "k3" keeps K3 and K3-256k
        self.assertEqual(io.current, "K3")
        self.assertEqual(io.keys, ["M-s"])

    def test_the_display_name_comes_from_the_users_config_when_present(self):
        tmp = Path(tempfile.mkdtemp(prefix="cc-kimicfg-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, True))
        (tmp / "config.toml").write_text('[models."kimi-code/kimi-for-coding"]\ndisplay_name = "K2.8 Preview"\n')
        with mock.patch.object(switching, "KIMI_CONFIG", tmp / "config.toml"):
            self.assertEqual(switching._kimi_display("kimi-code/kimi-for-coding"), "K2.8 Preview")
            io = FakeKimi(current="K3")
            self.assertEqual(switching.switch(io, "kimi", "kimi-code/kimi-for-coding", ""), "")
            self.assertEqual(io.current, "K2.8 Preview")

    def test_unsupported_effort_is_refused_before_typing(self):
        io = FakeKimi()
        self.assertIn("low", switching.switch(io, "kimi", "kimi-code/k3", "ultra"))
        self.assertEqual(io.lines, [])
        with mock.patch.object(switching, "_kimi_model_config", return_value={"support_efforts": ["low"]}):
            self.assertIn("不支持", switching.switch(io, "kimi", "kimi-code/k3", "high"))
        self.assertEqual(io.lines, [])

    def test_effort_only_and_already_using_receipts_are_successes(self):
        for level in ("low", "high", "max"):
            with self.subTest(level=level):
                io = FakeKimi(thinking="max")
                send = io.key

                def key(k):
                    send(k)
                    if k == "M-s":
                        io.hints[-1] = ("Already using K3 with thinking max." if level == "max" else
                                        f"Thinking set to {level} for this session only.")

                io.key = key
                self.assertEqual(switching.switch(io, "kimi", "", level), "")
                self.assertEqual(io.thinking, level)
                self.assertEqual(io.keys[-1], "M-s")
                self.assertNotIn("Enter", io.keys)

    def test_thinking_off_is_preserved_if_picker_supports_it(self):
        io = FakeKimi(thinking="off")
        io.LEVELS = ["off", "low", "high", "max"]
        screen = io.screen
        io.screen = lambda: screen().replace(" thinking: off", "")
        self.assertEqual(switching.switch(io, "kimi", "kimi-code/k3-256k", ""), "")
        self.assertEqual(io.thinking, "off")
        self.assertEqual(io.keys, ["Left", "Left", "M-s"])

    def test_cancel_confirmation_and_the_underlying_picker(self):
        io = FakeKimi()
        screen, send = io.screen, io.key
        io.confirm = False

        def key(k):
            if k == "M-s":
                io.keys.append(k)
                io.confirm = True
            elif k == "Escape" and io.confirm:
                io.keys.append(k)
                io.confirm = False
            else:
                send(k)

        io.key = key
        io.screen = lambda: "Confirm model switch\nContinue · Esc cancel" if io.confirm else screen()
        self.assertIn("取消", switching.switch(io, "kimi", "kimi-code/k3", ""))
        self.assertEqual(io.keys, ["M-s", "Escape", "Escape"])
        self.assertFalse(io.open or io.confirm)

    def test_dom_picker_without_old_hint_uses_the_session_only_shortcut(self):
        frame = (FIX / "kimi-dom-model-picker.txt").read_text()
        self.assertTrue(switching.kimi_model_menu(frame))
        self.assertEqual(adapters.kimi_composer(frame), ("menu", []))
        self.assertEqual(switching._km_rows(frame), [("K3.2 Flash", True), ("K3.1 Pro", False)])
        io = FakeKimi()
        screen, send = io.screen, io.key
        io.screen = lambda: frame if io.open else screen()
        def key(k):
            send(k)
            if k == "M-s":
                io.hints[-1] = "Switched to K3.2 Flash with thinking max for this session only."
        io.key = key
        with mock.patch.object(switching, "_kimi_model_config",
                               return_value={"display_name": "K3.2 Flash", "support_efforts": ["max"]}):
            self.assertEqual(switching.switch(io, "kimi", "k3.2-flash", "max"), "")
        self.assertEqual(io.keys, ["M-s"])
        self.assertEqual(io.typed, [])

    def test_stale_receipt_cannot_confirm_a_persistent_change(self):
        io = FakeKimi()
        io.hints.append("Thinking set to high for this session only.")
        send = io.key
        def key(k):
            send(k)
            if k == "M-s":
                io.hints[-1] = "Thinking set to high as default."
        io.key = key
        self.assertIn("回执", switching.switch(io, "kimi", "kimi-code/k3", "high"))
        self.assertNotIn("Enter", io.keys)

    def test_a_name_the_dialog_does_not_show_closes_it_with_escape(self):
        io = FakeKimi()
        self.assertIn("找不到", switching.switch(io, "kimi", "kimi-code/k9", ""))
        self.assertEqual(io.keys[-1], "Escape")
        self.assertFalse(io.open)

    def test_the_real_dialog_captures_parse(self):
        self.assertEqual(switching._km_rows((FIX / "switch-kimi-model-dialog-2026-10-09.txt").read_text()),
                         [("K3-256k", True)])
        self.assertEqual(adapters.get("kimi").identity((FIX / "switch-kimi-after-alt-s-2026-10-09.txt").read_text()),
                         "K3-256k · low")


class FakeMuse:
    """A muse pane: /quit prints the resume hint only when the session had a prompt; `muse resume <id> …` restores it."""

    def __init__(self, model="muse-spark-1.3", effort="high", retained=True, quits=True):
        self.model, self.effort, self.retained, self.quits = model, effort, retained, quits
        self.sid = "00000000-0000-4000-8000-000000000001"
        self.running, self.resumed, self.lines, self.shell_lines, self.keys, self.history = True, False, [], [], [], ["❯ reply with exactly: PONG", "◆ PONG"]

    def screen(self):
        out = ["  Muse Code 1.4.4"]
        if self.running:
            if self.resumed:
                out.append(f"  resumed session {self.sid}")
            out += self.history if (self.retained and (self.resumed or not self.shell_lines)) else []
            out += ["❯", f"  {self.model} · {self.effort} · /tmp/w · YOLO   Git sandbox relaxation cannot resolve the active repository"]
        else:
            if self.retained:
                out.append(f"To continue this session, run muse resume {self.sid}")
            out.append("user@host:/tmp/w$ ")
        return "\n".join(out) + "\n"

    def line(self, text):
        if not self.running:
            raise RuntimeError("REFUSING to inject: bare shell (DEAD guard)")
        self.lines.append(text)
        if text == "/quit" and self.quits:
            self.running = False

    def shell_line(self, cmd):
        if self.running:
            raise RuntimeError("REFUSING to type a launch command: a CLI is running")
        self.shell_lines.append(cmd)
        import re
        m = re.match(r"muse(?: resume (\S+))? (.*)$", cmd)
        self.resumed = bool(m and m.group(1) == self.sid)
        flags = m.group(2) if m else ""
        mm = re.search(r"--model (\S+)", flags); me = re.search(r"reasoning_effort=\"(\w+)\"", flags)
        self.model, self.effort = (mm.group(1) if mm else self.model), (me.group(1) if me else "high")
        self.running = True

    def is_shell(self):
        return not self.running

    def key(self, k):
        self.keys.append(k)

    def literal(self, text):
        raise AssertionError("muse takes no typed search text")

    def wait(self, s):
        pass


class MuseResumesWithTheNewFlags(unittest.TestCase):
    CMD = "muse --model muse-spark-1.3 -c 'reasoning_effort=\"max\"' --yolo"

    def test_quit_then_resume_with_the_new_flags_keeps_the_transcript(self):
        io = FakeMuse(effort="high")
        self.assertEqual(switching.switch(io, "muse", "muse-spark-1.3", "max", launch_line=self.CMD), "")
        self.assertEqual(io.lines, ["/quit"])
        self.assertEqual(io.shell_lines, [f"muse resume {io.sid} --model muse-spark-1.3 -c 'reasoning_effort=\"max\"' --yolo"])
        self.assertTrue(io.resumed)
        s = io.screen()
        self.assertIn("◆ PONG", s)
        self.assertEqual(adapters.get("muse").identity(s), "muse-spark-1.3 · max")

    def test_a_model_change_goes_the_same_way(self):
        io = FakeMuse()
        cmd = "muse --model muse-spark-1.2 -c 'reasoning_effort=\"high\"' --yolo"
        self.assertEqual(switching.switch(io, "muse", "muse-spark-1.2", "high", launch_line=cmd), "")
        self.assertEqual(io.shell_lines, [f"muse resume {io.sid} --model muse-spark-1.2 -c 'reasoning_effort=\"high\"' --yolo"])
        self.assertEqual(adapters.get("muse").identity(io.screen()), "muse-spark-1.2 · high")

    def test_a_session_without_prompts_is_simply_relaunched(self):
        io = FakeMuse(retained=False)
        self.assertEqual(switching.switch(io, "muse", "muse-spark-1.3", "max", launch_line=self.CMD), "")
        self.assertEqual(io.shell_lines, [self.CMD], "no id on screen → plain launch with the new flags")
        self.assertFalse(io.resumed)

    def test_a_muse_that_does_not_quit_is_reported(self):
        io = FakeMuse(quits=False)
        self.assertIn("没退回 shell", switching.switch(io, "muse", "muse-spark-1.3", "max", launch_line=self.CMD))
        self.assertEqual(io.shell_lines, [])

    def test_without_a_launch_line_nothing_is_touched(self):
        io = FakeMuse()
        self.assertIn("没有新的启动命令", switching.switch(io, "muse", "muse-spark-1.3", "max"))
        self.assertEqual((io.lines, io.shell_lines), ([], []))

    def test_the_real_status_line_with_the_git_warning_counts_as_ready(self):
        ad = adapters.get("muse")
        line = "  muse-spark-1.3 · max · /tmp/cc-muse-resume3-imgsfv16 · YOLO   Git sandbox relaxation cannot resolve the active repository Git st\n"
        self.assertTrue(ad.is_ready(line))
        self.assertTrue(switching._MU_STATUS.search(line))


class OnlyClisWithASessionOnlyPathAreSupported(unittest.TestCase):
    def test_claude_kimi_and_muse_yes_the_rest_no_with_the_reason(self):
        self.assertEqual([c for c in adapters.ADAPTERS if switching.supported(c)], ["claude", "kimi", "muse"])
        self.assertIn("config.toml", switching.unsupported_reason("codex"))
        self.assertIn("settings.json", switching.unsupported_reason("agy"))
        self.assertIn("只能重启", switching.unsupported_reason("other"))

    def test_switch_on_an_unsupported_cli_returns_the_reason_without_touching_the_pane(self):
        io = FakeClaude()
        self.assertIn("config.toml", switching.switch(io, "codex", "gpt-6-astra", "ultra"))
        self.assertEqual((io.lines, io.keys), ([], []))

    def test_the_codex_capture_shows_why_it_is_unsupported(self):
        self.assertIn("Saved default model and reasoning effort",
                      (FIX / "switch-codex-picker-saves-default-2026-10-09.txt").read_text())


class OnlyModelAndEffortMayDifferForAnInPlaceSwitch(unittest.TestCase):
    def test_claude_effort_or_model_change_qualifies_a_permission_change_does_not(self):
        ad = adapters.get("claude")
        base = "claude --model fable --effort max --dangerously-skip-permissions --strict-mcp-config"
        self.assertTrue(switching.only_model_effort_changed(ad, base, base.replace("--effort max", "--effort high")))
        self.assertTrue(switching.only_model_effort_changed(ad, base, base.replace("--model fable", "--model sonnet")))
        self.assertTrue(switching.only_model_effort_changed(ad, base, "claude --model sonnet --effort high --dangerously-skip-permissions --strict-mcp-config"))
        self.assertFalse(switching.only_model_effort_changed(ad, base, base.replace("--dangerously-skip-permissions", "--permission-mode acceptEdits")))
        self.assertFalse(switching.only_model_effort_changed(ad, base, base + " --settings /x/hooks.json"))
        self.assertFalse(switching.only_model_effort_changed(ad, base, base), "identical commands have nothing to switch")
        self.assertFalse(switching.only_model_effort_changed(ad, "", base), "an untagged legacy session cannot be compared")

    def test_codex_and_agy_commands_are_compared_with_their_own_flag_shapes(self):
        cx = adapters.get("codex")
        old = "codex -m gpt-6-astra -c 'model_reasoning_effort=\"xhigh\"' --dangerously-bypass-approvals-and-sandbox"
        self.assertTrue(switching.only_model_effort_changed(cx, old, old.replace('"xhigh"', '"ultra"')))
        self.assertFalse(switching.only_model_effort_changed(cx, old, old.replace("--dangerously-bypass-approvals-and-sandbox", "--sandbox workspace-write")))
        ag = adapters.get("agy")
        old = "agy --model gemini-3.1-pro-high --effort high --dangerously-skip-permissions"
        self.assertTrue(switching.only_model_effort_changed(ag, old, "agy --model gemini-3.8-flash-high --effort max --dangerously-skip-permissions"))
        km = adapters.get("kimi")
        self.assertTrue(switching.only_model_effort_changed(km, "kimi -m kimi-code/k3 --auto", "kimi -m kimi-code/k3-256k --auto"))
        mu = adapters.get("muse")
        self.assertTrue(switching.only_model_effort_changed(mu, "muse --model muse-spark-1.3 -c 'reasoning_effort=\"high\"' --yolo",
                                                            "muse --model muse-spark-1.3 -c 'reasoning_effort=\"max\"' --yolo"))
        # a session recorded before 0.16.22 carries the old --reasoning-effort flag: still "only the effort differs"
        self.assertTrue(switching.only_model_effort_changed(mu, "muse --model muse-spark-1.3 --reasoning-effort high --yolo",
                                                            "muse --model muse-spark-1.3 -c 'reasoning_effort=\"high\"' --yolo"))
        self.assertFalse(switching.only_model_effort_changed(mu, "muse --model muse-spark-1.3 --reasoning-effort high --yolo",
                                                             "muse --model muse-spark-1.3 -c 'reasoning_effort=\"high\"' --approval-mode never --trust-workspace"))


class IdentityMergesTheNewestModelAndTheNewestEffort(unittest.TestCase):
    """After an in-session switch the newest model sits in claude's "Set model to …" hint and the newest effort in the
    footer badge; they are on different lines, so identity() takes each from its own lowest match."""

    def test_the_real_after_s_screen_reads_the_switched_model_and_effort(self):
        self.assertEqual(adapters.get("claude").identity((FIX / "switch-claude-after-s-2026-10-09.txt").read_text()),
                         "Sonnet 5.5 · xhigh")

    def test_a_model_only_hint_takes_the_effort_from_the_footer_badge(self):
        screen = ("▝▜██████▀  Fable 5.1 with max effort · Claude Max\n❯ /model\n"
                  "  ⎿  Set model to Sonnet 5.5 for this session only\n❯ \n"
                  "  ⏵⏵ bypass permissions on (shift+tab to cycle)                       ◉ xhigh ·\n")
        self.assertEqual(adapters.get("claude").identity(screen), "Sonnet 5.5 · xhigh")

    def test_a_model_only_hint_with_the_default_effort_falls_back_to_the_banner_effort(self):
        screen = ("▝▜██████▀  Fable 5.1 with high effort · Claude Max\n❯ /model\n"
                  "  ⎿  Set model to Sonnet 5.5 for this session only\n❯ \n"
                  "  ⏵⏵ bypass permissions on (shift+tab to cycle)\n")
        self.assertEqual(adapters.get("claude").identity(screen), "Sonnet 5.5 · high")

    def test_a_plain_banner_still_reads_as_before(self):
        self.assertEqual(adapters.get("claude").identity("▝▜██████▀  Fable 5.1 with max effort · Claude Max\n❯ \n"),
                         "Fable 5.1 · max")
        self.assertEqual(adapters.get("codex").identity("› Ask Codex to do anything\n  gpt-6-astra xhigh · /tmp/x\n"),
                         "gpt-6-astra · xhigh")


if __name__ == "__main__":
    unittest.main()

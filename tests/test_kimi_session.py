"""Kimi session-only controls, using synthetic TUI frames and a temporary catalog."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from council import adapters, engine, switching, tmuxio, webui
from tests.test_engine_dispatch import FakePane, box
from tests.test_fixes_20260930 import FIX

PREDICTION = (FIX / "kimi-muted-prediction.txt").read_text()


class FooterTests(unittest.TestCase):
    def test_permission_modes_versions_and_absent_thinking_badge(self):
        ad = adapters.get("kimi")
        for mode in ("Always Ask", "Ask When Needed", "Never Ask"):
            for model in ("K3.2", "K3.2-Flash", "K3.2 Flash"):
                for suffix, expected in (("", model), (" thinking: max", model + " · max")):
                    with self.subTest(mode=mode, model=model, suffix=suffix):
                        line = f"{mode}  {model}{suffix}  /tmp/demo"
                        self.assertTrue(ad.is_ready(line))
                        s = "Never Ask  K3 thinking: low\n" + box().split("Never Ask")[0] + line
                        self.assertEqual(ad.identity(s), expected)
                        self.assertEqual(adapters.kimi_composer(s)[0], "empty")
        self.assertEqual(ad.identity("K3.2 Flash thinking: max"), "K3.2 Flash · max")
        self.assertTrue(ad.is_ready("K3.2 thinking: low"))

    def test_prose_does_not_become_a_claude_model(self):
        ad = adapters.get("claude")
        self.assertEqual(ad.identity("Intro table 2 with high effort shown here\n❯ "), "")
        self.assertEqual(ad.identity("fable-5-1 with max effort"), "fable-5-1 · max")
        self.assertEqual(ad.identity("Alpha 6.1 with high effort · Claude Max"), "Alpha 6.1 · high")

    def test_conservative_prediction_filter(self):
        for style in ("2", "90", "38;5;244", "38;2;130;130;130"):
            screen = PREDICTION.replace("38;5;244", style)
            self.assertEqual(adapters.kimi_composer(adapters.kimi_visible_input(screen, (4, 1)))[0], "empty")
        for cursor, screen in (
            (None, PREDICTION), ((5, 1), PREDICTION), ((4, 2), PREDICTION),
            ((4, 1), PREDICTION.replace("38;5;244", "32")),
            ((4, 1), PREDICTION.replace("Check", "Check\x1b[0m")),
            ((4, 1), PREDICTION.replace("> ", "> a")),
            ((4, 1), PREDICTION.replace("\n╰", "\n│ additional draft │\n╰")),
        ):
            self.assertEqual(adapters.kimi_composer(adapters.kimi_visible_input(screen, cursor))[0], "draft")


class KimiSessionTests(FakePane):
    def test_prediction_with_stable_cursor_allows_dispatch(self):
        self.screen = PREDICTION
        self.patch(tmuxio, "pane_cursor", lambda _: (4, 1))
        self.eng.ensure_ready(self.role)
        self.assertTrue(self.dispatch())
        self.assertEqual(self.writes, ["paste", "Enter"])

    def test_changed_cursor_cannot_authorize_a_paste(self):
        self.screen = PREDICTION
        self.patch(tmuxio, "pane_cursor", Mock(side_effect=[(4, 1), (6, 1)]))
        self.assertEqual(self.eng._target_screen(self.role, tmuxio.pane_info(self.role.session)), "")
        self.assertEqual(self.writes, [])

    def test_startup_command_omits_effort_then_ready_session_applies_and_verifies_it(self):
        self.role.effort = "high"
        self.role.model = "kimi-code/k3.2-flash"
        self.assertIn("-m kimi-code/k3.2-flash", self.role.launch_command())
        self.assertNotIn("effort", self.role.launch_command())
        self.assertNotIn("high", self.role.launch_command())
        def apply(io, cli, model, effort):
            self.assertEqual((cli, model, effort), ("kimi", "", "high"))
            self.screen = box().replace("max", effort)
            return ""
        switch = Mock(side_effect=apply)
        self.patch(switching, "switch", switch)
        self.eng.ensure_ready(self.role)
        self.eng.ensure_ready(self.role)
        switch.assert_called_once()
        self.role.effort = "ultra"
        with self.assertRaisesRegex(ValueError, "Kimi effort"):
            self.role.launch_command()

    def test_unsuccessful_effort_change_never_dispatches(self):
        self.role.effort = "low"
        self.patch(switching, "switch", Mock(return_value="confirmation required"))
        with self.assertRaisesRegex(engine.Stop, "review required"):
            self.eng.ensure_ready(self.role)
        self.assertEqual(self.writes, [])

    def test_webui_applies_effort_only_to_idle_session(self):
        self.role.effort = "low"
        switch = Mock(return_value="")
        self.patch(switching, "switch", switch)
        self.patch(tmuxio, "session_cli", lambda _: "kimi")
        self.patch(tmuxio, "session_launch", lambda _: self.role.launch_command())
        self.patch(tmuxio, "set_launch", Mock())
        self.patch(tmuxio, "set_cli_tag", Mock())
        self.patch(webui, "_identity", lambda *_: "K3 · low")
        self.patch(webui, "_any_running", lambda *_: False)
        self.patch(webui.ledger, "record", Mock())
        self.screen = box("draft")
        self.assertEqual(webui._apply_in_place(self.eng.c, self.role, self.role.name)[0], 409)
        switch.assert_not_called()
        self.screen = box()
        self.assertEqual(webui._apply_in_place(self.eng.c, self.role, self.role.name)[0], 200)
        self.assertEqual(switch.call_args.args[1:], ("kimi", "", "low"))


class KimiCatalog(unittest.TestCase):
    def test_k32_stays_first_and_support_levels_are_model_specific(self):
        with tempfile.TemporaryDirectory() as home, patch.object(Path, "home", return_value=Path(home)):
            config = Path(home) / ".kimi-code" / "config.toml"
            config.parent.mkdir()
            src = """[models."k3.1-pro"]
display_name = "K3.1 Pro"
max_context_size = 1048576
support_efforts = ["low"]
[models."k3.2-flash"]
display_name = "K3.2 Flash"
max_context_size = 1048576
support_efforts = ["low", "high", "max"]
"""
            config.write_text(src)
            catalog = webui._kimi_catalog()
            self.assertEqual(catalog["best_model"], "k3.2-flash")
            self.assertEqual(catalog["models"][0]["support_efforts"], ["low", "high", "max"])
            self.assertEqual(catalog["models"][1]["efforts"], ["low"])
            self.assertEqual(catalog["efforts"], ["max", "high", "low"])
            self.assertFalse(catalog["effort_locked"])
            self.assertIn("Alt+S", catalog["effort_note"])
            self.assertEqual(config.read_text(), src)

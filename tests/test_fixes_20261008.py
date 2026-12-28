"""2026-10-08 — a coordinator-only "blank" template can be drafted from in the web UI.

User, drafting a fourth pass from an empty template in Studio: the page answered "至少要有一个角色" although the
coordinator was enabled and visible ("明明有个 _coordinator?"). _validate_template_data (shared by save and draft)
counted ordinary roles only. Now: no roles is fine when the coordinator is enabled (it will design the roles); a template
with neither is still refused; and starting a run from a role-less template is refused with a pointer to the draft button.
"""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from council import webui


def _tmp(prefix: str, case: unittest.TestCase) -> Path:
    tmp = Path(tempfile.mkdtemp(prefix=prefix))
    case.addCleanup(lambda: subprocess.run(["rm", "-rf", str(tmp)]))
    return tmp


class ACoordinatorOnlyTemplateIsAValidBlank(unittest.TestCase):
    BLANK = {"roles": [], "coordinator": {"enabled": True, "cli": "claude", "model": "sonnet"}, "flow": []}

    def test_no_roles_is_accepted_when_the_coordinator_is_on(self):
        self.assertIsNone(webui._validate_template_data(self.BLANK))

    def test_no_roles_and_no_coordinator_is_still_refused(self):
        self.assertIn("至少要有一个角色", webui._validate_template_data({"roles": [], "coordinator": {"enabled": False}}))
        self.assertIn("至少要有一个角色", webui._validate_template_data({"roles": []}))

    def test_the_other_checks_still_run_on_a_blank(self):
        bad = {"roles": [], "coordinator": {"enabled": True, "cli": "other", "command": ""}}
        self.assertIn("cli=other", webui._validate_template_data(bad))

    def test_saving_a_blank_is_allowed(self):
        root = _tmp("cc-blank1008-", self)
        (root / "templates").mkdir()
        with mock.patch.object(webui, "ROOT", root):
            code, j = webui._save_template({"name": "blank-x.toml", "data": self.BLANK})
        self.assertEqual((code, j.get("ok")), (200, True), j)
        text = (root / "templates" / "blank-x.toml").read_text()
        self.assertIn("[coordinator]", text)
        self.assertNotIn("[[roles]]", text)


class ARoleLessTemplateCannotBeStartedOnlyDrafted(unittest.TestCase):
    def setUp(self):
        self.root = _tmp("cc-start1008-", self)
        (self.root / "templates").mkdir()
        (self.root / "templates" / "blank.toml").write_text(
            'task = ""\n[coordinator]\nenabled = true\ncli = "echo"\n[council]\nworkspace = "./ws"\n')
        for target, name, value in ((webui, "ROOT", self.root), (webui, "_any_running", lambda *a, **k: False)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_start_is_refused_with_a_pointer_to_the_draft_button(self):
        spawned = []
        with mock.patch.object(webui, "_spawn_council", lambda ws, cmd: spawned.append(cmd) or Path("/dev/null")):
            code, j = webui._start_run({"template": "blank.toml", "workspace": str(self.root / "ws"), "confirm": True})
        self.assertEqual(code, 400)
        self.assertIn("起草", j["error"])
        self.assertEqual(spawned, [], "nothing was launched")

    def test_drafting_from_the_blank_passes_validation_and_spawns_the_planner(self):
        popen_calls = []

        class FakeProc:
            pid = 1

        def fake_popen(cmd, **kw):
            popen_calls.append(cmd)
            return FakeProc()
        plans = self.root / "plans.jsonl"
        with mock.patch.object(webui.subprocess, "Popen", fake_popen), mock.patch.object(webui, "_PLANS", plans):
            code, j = webui._start_plan({"template": "blank.toml", "workspace": str(self.root / "ws"), "task": "从空模板起草",
                                         "confirm": True, "out": "draft-test.toml",
                                         "data": {"roles": [], "coordinator": {"enabled": True, "cli": "echo"}, "flow": []}})
        self.assertEqual((code, j.get("ok"), j.get("draft")), (200, True, "draft-test.toml"), j)
        self.assertEqual(len(popen_calls), 1)
        self.assertIn("plan", popen_calls[0])
        self.assertIn("--task", popen_calls[0])
        self.assertTrue(plans.exists())


class DraftingIsNeverCutAtFiveMinutes(unittest.TestCase):
    """2026-10-08 15:31: the blank template set no turn_timeout, the engine default was 300 s, and the coordinator was
    interrupted mid-draft ("明明写好了又被 interrupt 了"). The default is now 3600 s and the planner never waits less
    than _PLAN_TIMEOUT whatever the template says."""

    def test_the_default_turn_timeout_is_an_hour(self):
        from council import engine
        tmp = _tmp("cc-tt1008-", self)
        (tmp / "t.toml").write_text('task = "t"\n[council]\n[[roles]]\nname = "r"\ncli = "echo"\n')
        council, _ = engine.load(tmp / "t.toml", workspace=tmp / "ws")
        self.assertEqual(council.turn_timeout, 3600.0)

    def test_the_planner_waits_at_least_an_hour_even_if_the_template_says_less(self):
        from council import engine
        tmp = _tmp("cc-plan1008-", self)
        (tmp / "t.toml").write_text('task = "draft me"\n[council]\nturn_timeout = 300\n[coordinator]\nenabled = true\ncli = "claude"\n')
        council, task = engine.load(tmp / "t.toml", workspace=tmp / "ws")
        eng = engine.Engine(council, task, dry=False)
        eng.status = lambda *a, **k: None
        eng.journal = lambda **kw: None
        coord = council.coordinator
        seen = {}

        def await_completion(role, draft, nonce, pointer=""):
            seen["timeout"] = eng.c.turn_timeout
            draft.write_text('task = "x"\n[[roles]]\nname = "a"\ncli = "echo"\n')
            return "ok"
        for target, name, value in ((engine.tmuxio, "session_exists", lambda s: True),
                                    (engine.tmuxio, "session_launch", lambda s: coord.launch_command()),
                                    (engine.tmuxio, "session_cli", lambda s: coord.cli),
                                    (engine.tmuxio, "is_shell", lambda s: False)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        eng.ensure_ready = lambda role: None
        eng._dispatch = lambda role, pointer, **ev: True
        eng._guard_prompt_size = lambda *a, **k: None
        eng._await_completion = await_completion
        self.assertEqual(eng.plan_template(tmp / "draft.toml"), "ok")
        self.assertEqual(seen["timeout"], 3600.0, "the planner got the floor, not the template's 300 s")
        self.assertEqual(eng.c.turn_timeout, 300.0, "restored afterwards")


class AWorkingClaudeIsBusyEvenWithoutEscToInterrupt(unittest.TestCase):
    """2026-10-09 00:03, coordinator drafting the fourth-pass template: its activity line read
    "✢ Symbioting… (5m 57s · ↓ 21.0k tokens · thinking some more with xhigh effort)" — no "esc to interrupt" — so the
    busy rule missed it, is_ready said idle, and the page counted "1 空闲" while it was writing. Real screen captured
    into tests/fixtures/claude-working-timer-2026-10-09.txt."""

    FIX = Path(__file__).resolve().parent / "fixtures" / "claude-working-timer-2026-10-09.txt"

    def test_the_real_working_screen_is_busy_not_ready(self):
        from council import adapters
        ad = adapters.get("claude")
        screen = self.FIX.read_text()
        self.assertTrue(ad.busy_re.search(screen))
        self.assertFalse(ad.is_ready(screen))

    def test_other_spinner_words_and_a_seconds_only_timer_count_too(self):
        from council import adapters
        ad = adapters.get("claude")
        for line in ("✻ Brewing… (12s · ↑ 1.2k tokens)", "* Pondering… (1m 3s · ↓ 300 tokens · thinking)", "· Thinking... (4s · esc to interrupt)"):
            self.assertTrue(ad.busy_re.search("some output\n" + line + "\n❯ \n"), line)

    def test_an_idle_screen_with_a_finished_timer_is_still_ready(self):
        from council import adapters
        ad = adapters.get("claude")
        screen = "● Bash(ls)\n  a.txt\n\n✻ Brewed for 9s · done 10:43 PM\n\n❯ \n\n  ⏵⏵ bypass permissions on (shift+tab to cycle)\n"
        self.assertFalse(ad.busy_re.search(screen), "a finished timer line is not the working line")

    def test_the_page_replaces_a_stale_draft_failure_notice_while_a_new_draft_runs(self):
        self.assertIn("s.progress.state==='planning'&&$('err').textContent.startsWith(UI.t('起草失败:'))", webui.PAGE)


class NoticesCanBeClosed(unittest.TestCase):
    """A stale draft failure notification can be dismissed. Both notice lines
    (#err and the manual-activity banner) get an × that remembers the dismissed text; the same text written back by a
    later tick stays hidden, a different text shows. Studio moves the buttons next to the notices."""

    def test_the_page_has_close_buttons_and_the_dismissal_logic(self):
        self.assertIn('id="errx"', webui.PAGE)
        self.assertIn('id="manualx"', webui.PAGE)
        self.assertIn("DISMISSED.err=$('err').textContent", webui.PAGE)
        self.assertIn("e.textContent===DISMISSED.err", webui.PAGE)
        self.assertIn("new MutationObserver(noticeSync)", webui.PAGE)

    def test_studio_moves_the_close_buttons_with_the_notices(self):
        layout = (Path(webui.__file__).resolve().parent / "studio_assets" / "layout.js").read_text()
        self.assertIn("moveId('errx','studio-notices')", layout)
        self.assertIn("moveId('manualx','studio-notices')", layout)


if __name__ == "__main__":
    unittest.main()

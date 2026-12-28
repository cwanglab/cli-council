"""2026-10-09 — "应用到终端": a model / effort change reaches the live terminal without losing its context.

Contract:
- POST /api/launch {apply:true}: a live session whose launch command differs from the template only in model/effort,
  on a CLI with a session-only switch (council/switching.py), is switched in place; its recorded launch command is
  updated so the next run reuses it instead of rebuilding. Anything else answers 409 needs_relaunch (the page asks
  before the old relaunch) or 409 busy (the pane is not idle / the engine is driving that role).
- The engine's own session reuse (start_sessions, plan_template) tries the same in-place switch before rebuilding.
- The coordinator block has the button too (it had none).
No tmux, no CLI: tmuxio and switching.switch are patched.
"""
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from council import adapters, engine, switching, webui

FIX = Path(__file__).resolve().parent / "fixtures"
IDLE = (FIX / "switch-claude-after-s-2026-10-09.txt").read_text()          # claude idle: footer, no spinner
BUSY = (FIX / "claude-working-timer-2026-10-09.txt").read_text()            # claude generating (0.16.19)
TEMPLATE = ('task = "t"\n[council]\nworkspace = "./ws"\n'
            '[coordinator]\nenabled = true\ncli = "claude"\nmodel = "sonnet"\neffort = "high"\n'
            '[[roles]]\nname = "lead"\ncli = "claude"\nmodel = "fable"\neffort = "max"\n'
            '[[roles]]\nname = "val"\ncli = "codex"\nmodel = "gpt-6-astra"\neffort = "ultra"\n'
            '[[flow]]\nrole = "lead"\nprompt = "x"\n')


def _tmp(prefix: str, case: unittest.TestCase) -> Path:
    tmp = Path(tempfile.mkdtemp(prefix=prefix))
    case.addCleanup(lambda: subprocess.run(["rm", "-rf", str(tmp)]))
    return tmp


class FakeTmux:
    """Just enough of tmuxio for one live session per role: tags, launch command, screen."""

    def __init__(self, cli="claude", old_cmd="", screen=IDLE):
        self.cli, self.old_cmd, self.screen = cli, old_cmd, screen
        self.killed, self.set_launch_calls, self.new_sessions = [], [], []
        self.cli_tags = []

    def install(self, case, target):
        for name, fn in (("session_exists", lambda s, **k: True), ("is_shell", lambda s, **k: False),
                         ("session_launch", lambda s, **k: self.old_cmd),
                         ("capture", lambda s, **k: self.screen), ("kill_session", lambda s, **k: self.killed.append(s)),
                         ("set_launch", lambda s, cmd, **k: self.set_launch_calls.append((s, cmd))),
                         ("set_cli_tag", lambda s, cli, **k: self.cli_tags.append((s, cli))),
                         ("new_session", lambda s, *a, **k: self.new_sessions.append(s)),
                         ("type_command", lambda *a, **k: None)):
            p = mock.patch.object(target, name, fn)
            p.start()
            case.addCleanup(p.stop)
        if self.cli is not None:              # one tag for every session (the web tests look at one role at a time)
            p = mock.patch.object(target, "session_cli", lambda s, **k: self.cli)
            p.start()
            case.addCleanup(p.stop)


class ApplyToTerminal(unittest.TestCase):
    def setUp(self):
        self.root = _tmp("cc-apply1009-", self)
        (self.root / "templates").mkdir()
        (self.root / "templates" / "t.toml").write_text(TEMPLATE)
        self.ws = str(self.root / "ws")
        self.switches, self.records = [], []
        for target, name, value in ((webui, "ROOT", self.root), (webui, "_any_running", lambda *a, **k: False),
                                    (webui.switching, "switch", lambda io, cli, m, e, **kw: self.switches.append((io.session, cli, m, e)) or ""),
                                    (webui.ledger, "record", lambda ws, **ev: self.records.append(ev)),
                                    (webui, "_identity", lambda s: "Fable 5.1 · max"),
                                    (webui, "_settle_async", lambda *a, **k: None), (webui, "_prepare_hooks", lambda r: None)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.council = webui._load_council("t.toml", self.ws)
        self.lead = self.council.role("lead")
        self.new_cmd = self.lead.launch_command()

    def apply(self, role="lead"):
        return webui._launch_role("t.toml", role, self.ws, apply=True)

    def test_an_effort_change_on_claude_is_switched_in_place_and_the_launch_tag_updated(self):
        tm = FakeTmux(old_cmd=self.new_cmd.replace("--effort max", "--effort high"))
        tm.install(self, webui.tmuxio)
        code, j = self.apply()
        self.assertEqual((code, j.get("switched"), j.get("identity")), (200, True, "Fable 5.1 · max"), j)
        self.assertEqual(self.switches, [(self.lead.session, "claude", "fable", "max")])
        self.assertEqual(tm.set_launch_calls, [(self.lead.session, self.new_cmd)])
        self.assertIn((self.lead.session, "claude"), tm.cli_tags)
        self.assertEqual(tm.killed, [], "the session was not rebuilt")
        self.assertEqual(self.records[-1]["kind"], "model_switch")

    def test_the_coordinator_is_a_role_like_any_other(self):
        coord = self.council.coordinator
        tm = FakeTmux(old_cmd=coord.launch_command().replace("--model sonnet", "--model fable"))
        tm.install(self, webui.tmuxio)
        code, j = self.apply("_coordinator")
        self.assertEqual((code, j.get("switched")), (200, True), j)
        self.assertEqual(self.switches[-1][1:], ("claude", "sonnet", "high"))

    def test_an_unchanged_command_is_reported_as_already_applied(self):
        FakeTmux(old_cmd=self.new_cmd).install(self, webui.tmuxio)
        code, j = self.apply()
        self.assertEqual((code, j.get("unchanged")), (200, True), j)
        self.assertEqual(self.switches, [])

    def test_a_permission_change_needs_a_relaunch_and_says_so(self):
        FakeTmux(old_cmd=self.new_cmd.replace("--dangerously-skip-permissions", "--permission-mode acceptEdits")).install(self, webui.tmuxio)
        code, j = self.apply()
        self.assertEqual((code, j.get("needs_relaunch")), (409, True), j)
        self.assertIn("不只是模型/effort", j["error"])
        self.assertEqual(self.switches, [])

    def test_a_cli_change_needs_a_relaunch(self):
        FakeTmux(cli="codex", old_cmd="codex -m gpt-6-astra").install(self, webui.tmuxio)
        code, j = self.apply()
        self.assertEqual((code, j.get("needs_relaunch")), (409, True), j)
        self.assertIn("换 CLI 只能重启", j["error"])

    def test_codex_cannot_switch_in_place_the_reason_names_its_config_file(self):
        val = self.council.role("val")
        FakeTmux(cli="codex", old_cmd=val.launch_command().replace('"ultra"', '"xhigh"')).install(self, webui.tmuxio)
        code, j = self.apply("val")
        self.assertEqual((code, j.get("needs_relaunch")), (409, True), j)
        self.assertIn("config.toml", j["error"])
        self.assertEqual(self.switches, [])

    def test_a_busy_pane_is_left_alone(self):
        FakeTmux(old_cmd=self.new_cmd.replace("--effort max", "--effort high"), screen=BUSY).install(self, webui.tmuxio)
        code, j = self.apply()
        self.assertEqual((code, j.get("busy")), (409, True), j)
        self.assertEqual(self.switches, [])

    def test_the_role_the_engine_is_driving_is_left_alone_while_a_run_is_live(self):
        FakeTmux(old_cmd=self.new_cmd.replace("--effort max", "--effort high")).install(self, webui.tmuxio)
        with mock.patch.object(webui, "_any_running", lambda *a, **k: True), \
                mock.patch.object(webui, "_progress", lambda ws: {"state": "running", "role": "lead"}):
            code, j = self.apply()
        self.assertEqual((code, j.get("busy")), (409, True), j)
        with mock.patch.object(webui, "_any_running", lambda *a, **k: True), \
                mock.patch.object(webui, "_progress", lambda ws: {"state": "running", "role": "val"}):
            code, j = self.apply()
        self.assertEqual((code, j.get("switched")), (200, True), "an idle role may be switched mid-run")

    def test_a_failed_switch_offers_the_relaunch_and_keeps_the_tag(self):
        tm = FakeTmux(old_cmd=self.new_cmd.replace("--effort max", "--effort high"))
        tm.install(self, webui.tmuxio)
        with mock.patch.object(webui.switching, "switch", lambda *a, **kw: "按 s 之后 10 秒内没看到「Set model to … for this session only」"):
            code, j = self.apply()
        self.assertEqual((code, j.get("needs_relaunch")), (409, True), j)
        self.assertIn("没成", j["error"])
        self.assertEqual(tm.set_launch_calls, [])

    def test_apply_on_a_session_that_is_not_up_just_launches_it(self):
        tm = FakeTmux(old_cmd="")
        tm.install(self, webui.tmuxio)
        with mock.patch.object(webui.tmuxio, "session_exists", lambda s, **k: False), \
                mock.patch.object(webui.ledger, "ensure_pane_log", lambda *a, **k: None):
            code, j = self.apply()
        self.assertEqual((code, j.get("ok")), (200, True), j)
        self.assertEqual(tm.new_sessions, [self.lead.session])
        self.assertEqual(self.switches, [])


class TheEngineSwitchesInPlaceBeforeRebuilding(unittest.TestCase):
    """start_sessions: a recorded launch command that differs only in model/effort used to kill the session; now the
    session is switched in place and kept (claude/kimi); a failed switch or an unsupported CLI still rebuilds."""

    def setUp(self):
        tmp = _tmp("cc-eng1009-", self)
        (tmp / "t.toml").write_text(TEMPLATE.replace('workspace = "./ws"\n', ""))
        council, _ = engine.load(tmp / "t.toml", workspace=tmp / "ws")
        self.eng = engine.Engine(council, "t", dry=False)
        self.eng.journal_events = []
        self.eng.journal = lambda **kw: self.eng.journal_events.append(kw)
        self.eng.status = lambda *a, **k: None
        self.eng._settle_launches = lambda *a, **k: None
        self.eng._prepare_hooks = lambda r: None
        self.lead = council.role("lead")
        self.switches = []
        clis = {r.session: r.cli for r in (council.coordinator, council.role("lead"), council.role("val"))}
        for target, name, value in ((engine.switching, "switch", lambda io, cli, m, e, **kw: self.switches.append((io.session, cli, m, e)) or ""),
                                    (engine.tmuxio, "pane_path", lambda s, **k: str(council.workspace)),
                                    (engine.tmuxio, "session_cli", lambda s, **k: clis.get(s, "")),
                                    (engine.time, "sleep", lambda s: None)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_an_effort_change_keeps_the_session(self):
        tm = FakeTmux(cli=None, old_cmd=self.lead.launch_command().replace("--effort max", "--effort high"))
        tm.install(self, engine.tmuxio)
        with mock.patch.object(engine.tmuxio, "session_launch",
                                  lambda s, **k: (tm.old_cmd if s == self.lead.session else "")):
            self.eng.start_sessions()
        self.assertEqual(self.switches, [(self.lead.session, "claude", "fable", "max")])
        self.assertEqual(tm.set_launch_calls, [(self.lead.session, self.lead.launch_command())])
        self.assertIn((self.lead.session, "claude"), tm.cli_tags)
        self.assertEqual(tm.killed, [])
        self.assertEqual(tm.new_sessions, [])
        self.assertIn({"kind": "launch", "role": "lead", "cli": "claude", "reused": True, "switched": True},
                      self.eng.journal_events)
        self.assertEqual([e["kind"] for e in self.eng.journal_events if e["kind"] == "role_switched"], ["role_switched"])

    def test_legacy_session_and_relaunched_shell_are_tagged_on_reuse(self):
        tm = FakeTmux(cli=None)
        tm.install(self, engine.tmuxio)
        pane = engine.tmuxio.Pane(("123", "$1", "%4", "321", ""), "claude", False)
        prior = engine.tmuxio.session_cli
        with mock.patch.object(engine.tmuxio, "session_cli", lambda s: "" if s == self.lead.session else prior(s)), \
             mock.patch.object(engine.tmuxio, "pane_info", return_value=pane), \
             mock.patch.object(engine.tmuxio, "is_shell", lambda s: s == self.eng.c.coordinator.session):
            self.eng.start_sessions()
        self.assertIn((self.lead.session, "claude"), tm.cli_tags)
        self.assertIn((self.eng.c.coordinator.session, "claude"), tm.cli_tags)
        self.assertEqual(tm.killed, [])
        self.assertEqual(tm.new_sessions, [])

    def test_a_failed_switch_falls_back_to_the_rebuild(self):
        tm = FakeTmux(cli=None, old_cmd=self.lead.launch_command().replace("--effort max", "--effort high"))
        tm.install(self, engine.tmuxio)
        with mock.patch.object(engine.switching, "switch", lambda *a, **kw: "没打开"), \
                mock.patch.object(engine.tmuxio, "session_launch",
                                  lambda s, **k: (tm.old_cmd if s == self.lead.session else "")):
            self.eng.start_sessions()
        self.assertEqual(tm.killed, [self.lead.session])
        self.assertEqual(tm.new_sessions, [self.lead.session])
        self.assertIn("switch_failed", [e["kind"] for e in self.eng.journal_events])

    def test_a_busy_pane_is_rebuilt_as_before(self):
        tm = FakeTmux(cli=None, old_cmd=self.lead.launch_command().replace("--effort max", "--effort high"), screen=BUSY)
        tm.install(self, engine.tmuxio)
        with mock.patch.object(engine.tmuxio, "session_launch",
                                  lambda s, **k: (tm.old_cmd if s == self.lead.session else "")):
            self.eng.start_sessions()
        self.assertEqual(self.switches, [])
        self.assertEqual(tm.killed, [self.lead.session])

    def test_a_permission_change_still_rebuilds(self):
        tm = FakeTmux(cli=None, old_cmd=self.lead.launch_command().replace("--dangerously-skip-permissions", "--permission-mode acceptEdits"))
        tm.install(self, engine.tmuxio)
        with mock.patch.object(engine.tmuxio, "session_launch",
                                  lambda s, **k: (tm.old_cmd if s == self.lead.session else "")):
            self.eng.start_sessions()
        self.assertEqual(self.switches, [])
        self.assertEqual(tm.killed, [self.lead.session])


class MuseEffortIsPassedPerRunNotSavedAsTheGlobalDefault(unittest.TestCase):
    """2026-10-09: `muse --reasoning-effort X` writes X into ~/.config/muse/settings.json at launch (every council launch of a
    muse role had been rewriting the user's default); `-c reasoning_effort="X"` applies for this run only."""

    def test_the_launch_command_uses_the_per_run_override(self):
        tmp = _tmp("cc-muse1009-", self)
        (tmp / "t.toml").write_text('task = "t"\n[[roles]]\nname = "editor"\ncli = "muse"\nmodel = "muse-spark-1.3"\n'
                                    'effort = "high"\n[[flow]]\nrole = "editor"\nprompt = "x"\n')
        council, _ = engine.load(tmp / "t.toml", workspace=tmp / "ws")
        cmd = council.role("editor").launch_command()
        self.assertIn("-c 'reasoning_effort=\"high\"'", cmd)
        self.assertNotIn("--reasoning-effort", cmd)
        self.assertTrue(switching.only_model_effort_changed(adapters.get("muse"), cmd, cmd.replace('"high"', '"max"')))


class ThePageHasTheButtonsAndTheConfirmBeforeARelaunch(unittest.TestCase):
    def test_role_cards_and_the_coordinator_block_apply_to_the_terminal(self):
        self.assertIn('onclick="applyRole(${i})"', webui.PAGE)
        self.assertIn('id="c_apply"', webui.PAGE)
        self.assertIn('onclick="applyCoord()"', webui.PAGE)
        self.assertEqual(webui.PAGE.count("✔ 应用到终端"), 2)
        self.assertNotIn("应用并重启", webui.PAGE)

    def test_the_page_tries_apply_first_and_confirms_only_for_a_relaunch(self):
        self.assertIn("{...body,apply:true}", webui.PAGE)
        self.assertIn("if(!j.needs_relaunch)return;", webui.PAGE)
        self.assertIn("{...body,relaunch:true}", webui.PAGE)
        self.assertLess(webui.PAGE.index("apply:true"), webui.PAGE.index("if(!confirm(UI.t(`${name}:${j.error}"))

    def test_the_preview_fixture_answers_apply_with_a_switch(self):
        from tests import studio_preview
        studio_preview.DATA.__init__()
        tpl = next(iter(studio_preview.DATA.templates))
        role = studio_preview.DATA.roles(tpl)[-1]["name"]
        h = studio_preview.PreviewHandler.__new__(studio_preview.PreviewHandler)
        code, j = h._post_fixture("/api/launch", {"template": tpl, "role": role, "apply": True})
        self.assertEqual((code, j.get("switched")), (200, True), j)


class AFinishedReportBeatsALimitLookalikeOnScreen(unittest.TestCase):
    """A rate-limit phrase in the summary of a completed turn is not a CLI quota warning."""

    NONCE = "CC-DONE-a0000005"
    SCREEN = ("● All checks are complete. Summary:\n\n"
              "  - The demo service returned HTTP 429 during a retry.\n"
              "    The test recorded the error and moved on.\n\n"
              f"  {NONCE}\n\n✻ Brewed for 2s · done 1:00 PM\n\n" + IDLE)

    def setUp(self):
        from tests.test_fixes_20260930 import FakeClock, make_engine
        self.clock = FakeClock()
        for target, name, value in ((engine, "_now", self.clock.now), (engine.time, "sleep", self.clock.sleep),
                                    (engine.tmuxio, "is_shell", lambda *a, **k: False),
                                    (engine.tmuxio, "capture", lambda *a, **k: self.SCREEN)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.eng, self.role = make_engine("claude")
        self.eng._limit_confirmed = engine.Engine._limit_confirmed.__get__(self.eng)    # the real two-beat check
        self.role.event_log = ""
        self.pauses = []
        self.eng._pause_for_decision = lambda why, reason, options, **x: self.pauses.append(reason) or {"choice": "stop", "value": ""}
        self.report = _tmp("cc-429-", self) / "lead.report.md"
        self.report.write_text("work done\nVERDICT: CHANGES\n" + self.NONCE + "\n")
        import time as _t
        self.eng._dispatched_wall = _t.time()

    def test_the_screen_really_looks_like_a_limit_and_really_is_idle(self):
        ad = adapters.get("claude")
        self.assertTrue(ad.is_rate_limited(self.SCREEN))
        self.assertTrue(ad.is_ready(self.SCREEN))
        self.assertFalse(ad.busy_re.search(self.SCREEN))

    def test_the_finished_report_is_accepted_and_nothing_pauses(self):
        self.assertEqual(self.eng._await_completion(self.role, self.report, self.NONCE), "ok")
        self.assertEqual(self.pauses, [])
        kinds = [e["kind"] for e in self.eng.journal_events]
        self.assertNotIn("rate_limit", kinds)
        self.assertLess(self.clock.t - 1000.0, 30)


if __name__ == "__main__":
    unittest.main()

"""Regressions from the long real run of 2026-10-01/02 (second pass, steps 28–34), all seen in its journal:

- the turn ceiling was reached → the run stopped silently, twice; nobody was asked
- validator (codex) ran out of quota → the fallback claude:opus could not start (its hooks settings
  file had never been written), the pane fell back to a bare shell, the turn was recorded dead
- the coordinator's own prose "Rate limit: the codex validator hit one." was taken for a
  rate-limit banner → the engine waited an hour for nothing
- validator's prompt grew to 271,233 bytes (> the 256 KB read limit): every report of every
  round was pasted in full
- kimi's "⠴ thinking…" spinner was not recognised as busy
- the page only knew running / idle; it had no paused / stuck / done / stopped
No tmux, no CLI: capture / send_key / clock / notify are patched.
"""
import json
import subprocess
import tempfile
import time
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from council import adapters, engine, quota, webui
from tests.test_fixes_20260930 import CODEX_IDLE, FakeClock, Patched, make_engine

FIX = Path(__file__).resolve().parent / "fixtures"
KIMI_THINKING = (FIX / "kimi-thinking-spinner-2026-10-01.txt").read_text()
PROSE = "  - Rate limit: the codex validator hit one."        # what the coordinator printed, 2026-10-02 02:20
BANNER = "You've hit your usage limit · resets 3pm"
OUT_OF_CREDITS = "You are out of usage credits. Purchase more credits to continue."
QUOTA_LABEL = "codex 额度提醒换模型(保持当前模型)"


def _tmp(prefix: str, case: unittest.TestCase) -> Path:
    tmp = Path(tempfile.mkdtemp(prefix=prefix))
    case.addCleanup(lambda: subprocess.run(["rm", "-rf", str(tmp)]))
    return tmp


class Pausable(Patched):
    """An engine that can pause. Answers are delivered while it waits (its first poll sleeps, then it looks):
    a decision file that already exists when a pause begins is stale and is set aside, as in real use."""

    def setUp(self):
        self.clock = FakeClock()
        self.patch(engine, "_now", self.clock.now)
        self.answers: list = []

        def sleep(s):
            self.clock.sleep(s)
            if self.answers:
                # Simulate the bound on-disk wire format (including invalid answers for revalidation).
                pause = engine.read_pause(self.eng.state_dir)
                choice, _, value = self.answers.pop(0).partition(":")
                answer = dict(choice=choice, value=value, request_id="fake", run_id=self.eng.run_id,
                              pause_id=pause["pause_id"])
                engine._save_json(self.eng.state_dir / "pause.json", dict(pause, status="received", decision=answer))
        self.patch(engine.time, "sleep", sleep)
        self.patch(engine, "_notify", lambda *a, **k: None)

    def answer(self, *texts):
        self.answers.extend(texts)

    def paused(self):
        return [e for e in self.eng.journal_events if e["kind"] == "paused"]

    def kinds(self):
        return [e["kind"] for e in self.eng.journal_events]


class KimiThinkingSpinnerIsBusy(unittest.TestCase):
    def test_spinner_screen_is_busy_and_not_ready(self):
        ad = adapters.get("kimi")
        self.assertTrue(ad.busy_re.search(KIMI_THINKING))
        self.assertFalse(ad.is_ready(KIMI_THINKING))

    def test_status_bar_alone_is_idle(self):
        idle = "\n".join(ln for ln in KIMI_THINKING.splitlines() if "thinking…" not in ln)
        ad = adapters.get("kimi")
        self.assertIn("K3 thinking: max", idle, "the status bar's 'thinking:' must stay")
        self.assertFalse(ad.busy_re.search(idle))
        self.assertTrue(ad.is_ready(idle))


class OwnProseIsNotARateLimit(Patched):
    def setUp(self):
        from tests.test_fixes_20260930 import mock_pane
        mock_pane(self, "codex")
        self.clock = FakeClock()
        self.patch(engine, "_now", self.clock.now)
        self.patch(engine.time, "sleep", self.clock.sleep)
        self.patch(engine, "_notify", lambda *a, **k: None)
        self.patch(engine.tmuxio, "dispatch_line", lambda *a, **k: None)
        self.patch(engine.ledger, "ensure_pane_log", lambda *a, **k: None)
        self.eng, self.role = make_engine("codex")
        self.eng._limit_confirmed = engine.Engine._limit_confirmed.__get__(self.eng)   # make_engine stubs it
        self.eng._confirm_submitted = lambda *a, **k: None
        self.screen = PROSE + "\n" + CODEX_IDLE
        self.patch(engine.tmuxio, "capture", lambda *a, **k: self.screen)
        self.ad = adapters.get("codex")

    def test_text_on_screen_before_dispatch_is_ignored_after_it(self):
        self.assertTrue(self.ad.is_rate_limited(self.screen), "precondition: the regex does match the prose")
        self.assertTrue(self.eng._dispatch(self.role, "[cli-council r34/r] Read the file x"))
        self.assertFalse(self.eng._limit_confirmed(self.role, self.ad))
        self.assertIn("limit_false_alarm", [e["kind"] for e in self.eng.journal_events])

    def test_the_false_alarm_is_journaled_once_per_dispatch(self):
        self.eng._dispatch(self.role, "[cli-council r34/r] Read the file x")
        for _ in range(5):                                       # one poll every 2 s for a whole turn
            self.assertFalse(self.eng._limit_confirmed(self.role, self.ad))
        alarms = [e for e in self.eng.journal_events if e["kind"] == "limit_false_alarm"]
        self.assertEqual(len(alarms), 1, "2026-10-05 resume: 11 lines per coordinator decision crowded the journal")
        self.eng._dispatch(self.role, "[cli-council r35/r] Read the file y")
        self.eng._limit_confirmed(self.role, self.ad)
        self.assertEqual(len([e for e in self.eng.journal_events if e["kind"] == "limit_false_alarm"]), 2)

    def test_a_banner_that_appears_after_dispatch_still_counts(self):
        self.eng._dispatch(self.role, "[cli-council r34/r] Read the file x")
        self.screen = self.screen + "\n" + BANNER
        self.assertTrue(self.eng._limit_confirmed(self.role, self.ad))

    def test_the_same_banner_printed_again_counts_too(self):
        self.screen = BANNER + "\n" + CODEX_IDLE                 # an old banner is still visible at dispatch
        self.eng._dispatch(self.role, "x")
        self.screen = BANNER + "\n" + self.screen                # codex answered the dispatch with it again
        self.assertTrue(self.eng._limit_confirmed(self.role, self.ad))

    def test_ensure_ready_does_not_act_on_prose_while_the_cli_is_idle(self):
        self.eng._handle_limit = lambda role: self.fail("_handle_limit must not run for prose on an idle screen")
        self.eng.ensure_ready(self.role)                         # returns once the idle screen is stable


class SharedContextStaysUnderTheReadLimit(unittest.TestCase):
    def setUp(self):
        self.eng, self.role = make_engine("codex")
        self.eng.rounds_dir.mkdir(parents=True, exist_ok=True)
        body = ("x" * 90 + "\n") * 100                            # ≈ 9 KB per report
        for r in range(1, 41):
            d = self.eng.rounds_dir / str(r)
            d.mkdir()
            (d / "r.report.md").write_text(f"# report {r}\n{body}VERDICT: CHANGES\nCC-DONE-{r:08d}\n")

    def test_context_is_capped_and_keeps_every_verdict(self):
        ctx = self.eng._shared_context(self.role, 41)
        self.assertLessEqual(len(ctx.encode()), engine._CTX_TOTAL_MAX + 500)
        self.assertEqual(ctx.count("VERDICT: CHANGES"), ctx.count("### round "), "one VERDICT line per kept report")
        self.assertIn("### round 40 · r", ctx)
        self.assertIn("已截断", ctx)

    def test_the_whole_prompt_fits_even_when_nothing_is_truncated(self):
        with mock.patch.object(engine, "_CTX_RECENT", 10_000), mock.patch.object(engine, "_CTX_OLD_KEEP", 10 ** 7), \
                mock.patch.object(engine, "_CTX_TOTAL_MAX", 10 ** 7):
            text = self.eng.compose_prompt(self.role, 41, "CC-DONE-deadbeef")
        self.assertLessEqual(len(text.encode()), engine.Engine.READ_LIMIT - 8 * 1024)
        self.assertIn("### round 40 · r", text, "the newest reports survive")
        self.assertIn("已从本摘要中省略", text)


class CeilingPausesAndAsks(Pausable):
    def setUp(self):
        super().setUp()
        self.eng, self.role = make_engine("codex")
        self.eng.state_dir.mkdir(parents=True, exist_ok=True)
        self.eng.c.max_turns_per_run = 10
        self.eng.turns_done = 10

    def test_a_decision_left_from_before_the_pause_is_stale(self):
        (self.eng.state_dir / "decision").write_text("raise:99")   # e.g. answered after the engine had died
        self.answer("raise:20")
        self.eng._check_ceiling(1)
        self.assertEqual(self.eng.c.max_turns_per_run, 20)
        self.assertTrue(any(f.name.startswith("decision.stale-") for f in self.eng.state_dir.iterdir()))

    def test_raise_continues_with_the_new_ceiling(self):
        self.answer("raise:20")
        self.eng._check_ceiling(2)
        self.assertEqual(self.eng.c.max_turns_per_run, 20)
        self.assertEqual(self.kinds(), ["ceiling_near", "paused", "pause_cleared", "ceiling_raised"])
        p = self.eng.journal_events[1]
        self.assertEqual((p["why"], p["options"], p["ceiling"]), ("turn_ceiling", ["raise", "stop"], 10))
        self.assertFalse((self.eng.state_dir / "decision").exists())
        self.assertTrue(any(f.name.startswith("decision.used-") for f in self.eng.state_dir.iterdir()), "kept, not deleted")

    def test_stop_ends_the_run_as_a_user_stop(self):
        self.answer("stop")
        with self.assertRaises(engine.Stop) as cm:
            self.eng._check_ceiling(1)
        self.assertIn("user stop", str(cm.exception), "so the keep-going supervisor does not restart it")

    def test_a_ceiling_not_higher_than_now_is_asked_again(self):
        self.answer("raise:10", "raise:30")                      # the second time round you type a real number
        self.eng._check_ceiling(1)
        self.assertEqual(self.eng.c.max_turns_per_run, 30)
        self.assertEqual(self.kinds().count("paused"), 2)

    def test_below_the_ceiling_nothing_happens(self):
        self.eng.turns_done = 3
        self.eng._check_ceiling(2)
        self.assertEqual(self.kinds(), [])

    def test_dry_run_keeps_the_old_hard_stop(self):
        self.eng.dry = True
        with self.assertRaises(engine.Stop) as cm:
            self.eng._check_ceiling(1)
        self.assertEqual(str(cm.exception), "turn ceiling")

    def test_the_stop_button_ends_a_pause(self):
        self.eng.stop_requested = lambda: True
        with self.assertRaises(engine.Stop):
            self.eng._check_ceiling(1)


class RateLimitFollowsThePolicy(Pausable):
    def setUp(self):
        super().setUp()
        self.eng, self.role = make_engine("codex")
        self.eng.state_dir.mkdir(parents=True, exist_ok=True)
        self.quota = {"cli": "codex", "used_percent": 98.0, "window_minutes": 10080,
                      "resets_at": self.clock.t + 3600, "plan": "prolite", "credits": "0"}
        self.patch(quota, "codex_status", lambda ws=None: self.quota)
        self.screen = BANNER + "\n" + CODEX_IDLE
        self.patch(engine.tmuxio, "capture", lambda *a, **k: self.screen)
        self.switched = []
        self.eng._switch_role = lambda role, spec="": (self.switched.append(spec) or True)

    def test_ask_then_continue_redispatches_at_once(self):
        self.answer("continue")
        self.assertEqual(self.eng._handle_limit(self.role), 0.0)
        p = self.paused()[0]
        self.assertEqual((p["why"], p["options"]), ("rate_limit", ["continue", "wait", "switch", "stop"]))
        self.assertEqual(p["quota"]["r"]["quota"]["used_percent"], 98.0, "the page gets each role's quota")

    def test_ask_then_wait_uses_codex_own_reset_time_when_the_banner_has_none(self):
        self.screen = "You've hit your usage limit\n" + CODEX_IDLE
        self.answer("wait")
        self.assertEqual(self.eng._handle_limit(self.role), self.quota["resets_at"] + 180)

    def test_ask_then_wait_prefers_the_time_in_the_banner(self):
        self.screen = "Usage limit reached · resets in 2 hours\n" + CODEX_IDLE
        self.answer("wait")
        self.assertEqual(self.eng._handle_limit(self.role), self.clock.t + 7200 + 180)

    def test_ask_then_switch_passes_your_choice_on(self):
        self.answer("switch:claude:opus")
        self.assertEqual(self.eng._handle_limit(self.role), 0.0)
        self.assertEqual(self.switched, ["claude:opus"])

    def test_ask_then_stop(self):
        self.answer("stop")
        with self.assertRaises(engine.Stop) as cm:
            self.eng._handle_limit(self.role)
        self.assertIn("user stop", str(cm.exception))

    def test_policy_continue_does_not_ask_until_the_third_hit(self):
        self.eng.c.on_rate_limit = "continue"
        self.assertEqual(self.eng._handle_limit(self.role), 0.0)
        self.assertEqual(self.eng._handle_limit(self.role), 0.0)
        self.assertEqual(self.paused(), [])
        self.answer("wait")
        self.assertGreater(self.eng._handle_limit(self.role), self.clock.t)
        self.assertEqual(len(self.paused()), 1, "top-up that did not help: ask")

    def test_policy_wait_asks_when_the_quota_is_exhausted(self):
        self.eng.c.on_rate_limit = "wait"
        self.screen = OUT_OF_CREDITS + "\n" + CODEX_IDLE
        self.answer("continue")
        self.assertEqual(self.eng._handle_limit(self.role), 0.0)
        self.assertTrue(self.paused()[0]["permanent"])

    def test_policy_wait_waits_silently_for_a_window_limit(self):
        self.eng.c.on_rate_limit = "wait"
        self.assertGreater(self.eng._handle_limit(self.role), self.clock.t)
        self.assertEqual(self.paused(), [])

    def test_policy_switch_asks_when_no_fallback_works(self):
        self.eng.c.on_rate_limit = "switch"
        self.eng._switch_role = lambda role, spec="": False
        self.answer("stop")
        with self.assertRaises(engine.Stop):
            self.eng._handle_limit(self.role)
        self.assertEqual(len(self.paused()), 1)

    def test_policy_stop_still_stops(self):
        self.eng.c.on_rate_limit = "stop"
        with self.assertRaises(engine.Stop) as cm:
            self.eng._handle_limit(self.role)
        self.assertEqual(str(cm.exception), "rate limit")


class QuotaWarningFollowsThePolicy(Pausable):
    def setUp(self):
        super().setUp()
        self.eng, self.role = make_engine("codex")
        self.eng.state_dir.mkdir(parents=True, exist_ok=True)
        self.quota = {"cli": "codex", "used_percent": 94.0, "window_minutes": 10080,
                      "resets_at": self.clock.t + 7200, "plan": "prolite", "credits": "0"}
        self.patch(quota, "codex_status", lambda ws=None: self.quota)

    def test_ask_pauses_once_per_role(self):
        self.answer("continue")
        self.eng._after_dismiss(self.role, QUOTA_LABEL)
        self.assertEqual(self.kinds(), ["quota_warning", "paused", "pause_cleared"])
        self.assertEqual(self.eng.journal_events[1]["why"], "quota_warning")
        self.assertIn("94%", self.eng.journal_events[1]["reason"])
        self.eng._after_dismiss(self.role, QUOTA_LABEL)            # codex shows the dialog after every turn
        self.assertEqual(self.kinds().count("paused"), 1)

    def test_other_startup_prompts_are_not_quota_warnings(self):
        self.eng._after_dismiss(self.role, "codex 升级菜单(Skip)")
        self.assertEqual(self.eng.journal_events, [])

    def test_policy_continue_only_notifies(self):
        self.eng.c.on_rate_limit = "continue"
        self.eng._after_dismiss(self.role, QUOTA_LABEL)
        self.assertEqual(self.kinds(), ["quota_warning"])

    def test_ask_then_wait_waits_until_codex_resets(self):
        self.answer("wait")
        waited = []
        self.eng._wait_for_reset = lambda role, at, *a, **k: waited.append(at) or "ready"
        self.eng._after_dismiss(self.role, QUOTA_LABEL)
        self.assertEqual(waited, [self.quota["resets_at"] + 180])


class SwitchRoleWritesHooksAndSurvivesAFailedLaunch(Patched):
    def setUp(self):
        self.clock = FakeClock()
        self.patch(engine, "_now", self.clock.now)
        self.patch(engine.time, "sleep", self.clock.sleep)
        self.patch(engine, "_notify", lambda *a, **k: None)
        self.eng, self.role = make_engine("codex")
        self.role.fallback = ("claude:opus:max", "codex:gpt-6-astra:high")
        self.role.hooks_file = str(Path(self.eng.c.workspace) / ".council" / "hooks" / "claude-r.json")
        for name in ("kill_session", "new_session", "type_command"):
            self.patch(engine.tmuxio, name, lambda *a, **k: None)
        self.patch(engine.ledger, "ensure_pane_log", lambda *a, **k: None)
        self.patch(engine.tmuxio, "capture", lambda *a, **k: "Error: Settings file not found\n$ \n")
        self.eng._settle_launches = lambda roles, timeout=30.0: None
        self.eng._launch_role_session = engine.Engine._launch_role_session.__get__(self.eng)   # real one, all tmux calls stubbed
        self.shell = []                                           # is_shell answers, one per launch
        self.patch(engine.tmuxio, "is_shell", lambda s: self.shell.pop(0))

    def test_claude_gets_its_hooks_settings_before_launch(self):
        self.shell[:] = [False]
        self.assertTrue(self.eng._switch_role(self.role, "claude:opus"))
        self.assertTrue(Path(self.role.hooks_file).is_file(), "2026-10-02: 'Settings file not found' → bare shell")
        self.assertEqual((self.role.cli, self.role.model), ("claude", "opus"))

    def test_a_fallback_that_cannot_start_is_skipped_and_no_pane_is_left_as_a_shell(self):
        self.shell[:] = [True, False, False]       # claude fails → original codex relaunched → next candidate ok
        self.assertTrue(self.eng._switch_role(self.role))
        self.assertEqual((self.role.cli, self.role.model, self.role.effort), ("codex", "gpt-6-astra", "high"))
        self.assertEqual([e["kind"] for e in self.eng.journal_events],
                         ["role_fallback", "fallback_failed", "role_fallback"])
        self.assertEqual(self.shell, [], "every launch was checked")

    def test_an_explicit_choice_that_fails_restores_the_original(self):
        self.shell[:] = [True, False]
        self.assertFalse(self.eng._switch_role(self.role, "claude:opus"))
        self.assertEqual((self.role.cli, self.role.model), ("codex", ""))


class ProgressKnowsTheFiveStates(unittest.TestCase):
    def setUp(self):
        tmp = _tmp("cc-state1003-", self)
        self.ws = tmp / "ws"
        self.run = self.ws / ".council" / "runs" / "20261003-000000-aaaaaa"
        self.run.mkdir(parents=True)
        (self.run / "state.json").write_text(json.dumps({"step": 5, "fi": 3, "turns_done": 9, "template": "x.toml"}))
        self.t = time.time() - 100

    def journal(self, *events):
        lines = []
        for e in events:
            self.t += 1
            lines.append(json.dumps({**e, "t": self.t}))
        (self.run / "journal.jsonl").write_text("\n".join(lines) + "\n")

    def progress(self, alive=True):
        with mock.patch.object(webui, "_lock_run_id", return_value=self.run.name if alive else None):
            return webui._progress(self.ws)

    RUN = ({"kind": "run_start"}, {"kind": "dispatch", "role": "r", "round": 5, "fi": 2})

    def test_no_run_at_all_is_not_started(self):
        self.assertEqual(webui._progress(self.ws.parent / "nothing")["state"], "none")

    def test_running(self):
        self.journal(*self.RUN)
        p = self.progress()
        self.assertEqual((p["state"], p["role"], p["turns_done"]), ("running", "r", 9))

    def test_stuck_waiting_for_you(self):
        self.journal(*self.RUN, {"kind": "waiting_human", "role": "r"})
        self.assertEqual(self.progress()["state"], "waiting_human")

    def test_paused_carries_the_question(self):
        self.journal(*self.RUN, {"kind": "turn_done", "role": "r", "round": 5, "status": "ok"},
                     {"kind": "paused", "why": "turn_ceiling", "reason": "已到 turn 硬顶 48", "options": ["raise", "stop"], "ceiling": 48})
        p = self.progress()
        self.assertEqual(p["state"], "paused")
        self.assertEqual((p["pause"]["why"], p["pause"]["options"], p["pause"]["ceiling"]), ("turn_ceiling", ["raise", "stop"], 48))

    def test_an_answer_clears_the_pause(self):
        self.journal(*self.RUN, {"kind": "paused", "why": "turn_ceiling", "reason": "x", "options": ["raise", "stop"]},
                     {"kind": "pause_cleared", "why": "turn_ceiling", "choice": "raise", "value": "64"})
        self.assertEqual(self.progress()["state"], "running")

    def test_done(self):
        self.journal(*self.RUN, {"kind": "turn_done", "role": "r", "round": 5, "status": "ok"}, {"kind": "converged", "step": 6})
        self.assertEqual(self.progress(alive=False)["state"], "done")

    def test_stopped_with_its_reason(self):
        self.journal(*self.RUN, {"kind": "run_stop", "reason": "turn ceiling"})
        p = self.progress(alive=False)
        self.assertEqual((p["state"], p["stop_reason"]), ("stopped", "turn ceiling"))

    def test_a_dead_engine_without_a_stop_record_is_stopped_not_running(self):
        self.journal(*self.RUN)
        p = self.progress(alive=False)
        self.assertEqual(p["state"], "stopped")
        self.assertIn("进程已退出", p["stop_reason"])
        self.assertNotIn("role", p)

    def test_a_resume_after_a_stop_is_running_again(self):
        self.journal(*self.RUN, {"kind": "run_stop", "reason": "turn ceiling"}, {"kind": "resume", "from_step": 5},
                     {"kind": "dispatch", "role": "r", "round": 6})
        p = self.progress()
        self.assertEqual((p["state"], p.get("stop_reason")), ("running", None))


class DecideEndpoint(unittest.TestCase):
    TPL = ('task = "t"\n\n[council]\nworkspace = "./ws"\norder = ["r"]\n'
           'max_turns_per_run = 48   # 18 steps + repairs\nturn_timeout = 3600\n\n[[roles]]\nname = "r"\ncli = "echo"\n')

    def setUp(self):
        tmp = _tmp("cc-decide1003-", self)
        self.root = tmp / "root"
        (self.root / "templates").mkdir(parents=True)
        self.tpl = self.root / "templates" / "x.toml"
        self.tpl.write_text(self.TPL)
        self.ws = tmp / "ws"
        self.run = self.ws / ".council" / "runs" / "20261003-000000-bbbbbb"
        self.run.mkdir(parents=True)
        (self.run / "state.json").write_text(json.dumps({"template": str(self.tpl), "turns_done": 48}))
        for target, name, value in ((webui, "ROOT", self.root), (webui, "_lock_run_id", lambda *a, **k: self.run.name)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_raise_writes_the_decision_and_edits_only_that_line_of_the_template(self):
        code, j = webui._decide({"workspace": str(self.ws), "choice": "raise", "value": "64"})
        self.assertEqual((code, j["ok"], j["template_updated"]), (200, True, True))
        self.assertEqual((self.run / "decision").read_text(), "raise:64\n")
        text = self.tpl.read_text()
        self.assertIn("max_turns_per_run = 64   # 18 steps + repairs", text, "value changed, comment kept")
        self.assertEqual(text.replace("= 64   #", "= 48   #"), self.TPL, "nothing else touched")
        self.assertEqual(tomllib.loads(text)["council"]["max_turns_per_run"], 64)

    def test_a_template_without_the_key_gets_it_under_council(self):
        self.tpl.write_text(self.TPL.replace("max_turns_per_run = 48   # 18 steps + repairs\n", ""))
        self.assertTrue(webui._set_template_ceiling(str(self.tpl), 64))
        self.assertEqual(tomllib.loads(self.tpl.read_text())["council"]["max_turns_per_run"], 64)

    def test_plain_choices_have_no_colon(self):
        code, _ = webui._decide({"workspace": str(self.ws), "choice": "continue"})
        self.assertEqual((code, (self.run / "decision").read_text()), (200, "continue\n"))

    def test_invalid_choice_is_refused(self):
        self.assertEqual(webui._decide({"workspace": str(self.ws), "choice": "skip"})[0], 400)
        self.assertEqual(webui._decide({"workspace": str(self.ws), "choice": "raise", "value": "many"})[0], 400)
        self.assertEqual(webui._decide({"workspace": str(self.ws), "choice": "switch", "value": "rm -rf /"})[0], 400)
        self.assertFalse((self.run / "decision").exists())

    def test_without_a_live_run_nothing_is_written(self):
        with mock.patch.object(webui, "_lock_run_id", return_value=None):
            self.assertEqual(webui._decide({"workspace": str(self.ws), "choice": "continue"})[0], 409)
        self.assertFalse((self.run / "decision").exists())


class CodexQuotaIsReadFromItsOwnLog(unittest.TestCase):
    def setUp(self):
        tmp = _tmp("cc-quota1003-", self)
        self.sessions = tmp / "sessions"
        day = self.sessions / "2026" / "10" / "02"
        day.mkdir(parents=True)
        self.ws = tmp / "ws"
        self.ws.mkdir()
        meta = {"timestamp": "2026-10-02T00:00:00.000Z", "type": "session_meta", "payload": {"id": "x", "cwd": str(self.ws)}}
        tc = {"timestamp": "2026-10-02T01:00:00.000Z", "type": "event_msg",
              "payload": {"type": "token_count", "info": {},
                          "rate_limits": {"limit_id": "codex", "primary": {"used_percent": 98.0, "window_minutes": 10080,
                                                                           "resets_at": 1791085985},
                                          "credits": {"balance": "0"}, "plan_type": "prolite"}}}
        (day / "rollout-2026-10-02T01-00-00-abc.jsonl").write_text(json.dumps(meta) + "\n" + json.dumps(tc) + "\n")
        p = mock.patch.object(quota, "CODEX_SESSIONS", self.sessions)
        p.start()
        self.addCleanup(p.stop)

    def test_latest_record_for_the_workspace(self):
        q = quota.codex_status(self.ws)
        self.assertEqual((q["used_percent"], q["resets_at"], q["plan"], q["credits"]), (98.0, 1791085985, "prolite", "0"))

    def test_another_workspace_has_no_record(self):
        self.assertIsNone(quota.codex_status(self.ws.parent / "other"))

    def test_describe_is_honest_about_unknowns(self):
        s = quota.describe(quota.codex_status(self.ws))
        self.assertIn("周额度已用 98%", s)
        self.assertIn("余额 0", s)
        self.assertIn("未知", quota.describe(None))

    def test_snapshot_marks_other_clis_unknown(self):
        roles = [SimpleNamespace(name="a", cli="codex", model="gpt-6-astra"), SimpleNamespace(name="b", cli="claude", model="")]
        s = quota.snapshot(roles, self.ws)
        self.assertEqual(s["a"]["quota"]["used_percent"], 98.0)
        self.assertIsNone(s["b"]["quota"])


class DefaultPolicyIsAsk(unittest.TestCase):
    def test_engine_default(self):
        tmp = _tmp("cc-policy1003-", self)
        (tmp / "t.toml").write_text('task = "t"\n[council]\n[[roles]]\nname = "r"\ncli = "echo"\n')
        council, _ = engine.load(tmp / "t.toml", workspace=tmp / "ws")
        self.assertEqual(council.on_rate_limit, "ask")

    def test_template_json_default(self):
        tmp = _tmp("cc-policy1003b-", self)
        (tmp / "templates").mkdir()
        (tmp / "templates" / "x.toml").write_text('task = "t"\n[council]\n[[roles]]\nname = "r"\ncli = "echo"\n')
        with mock.patch.object(webui, "ROOT", tmp):
            self.assertEqual(webui._template_json("x.toml")["council"]["on_rate_limit"], "ask")


if __name__ == "__main__":
    unittest.main()

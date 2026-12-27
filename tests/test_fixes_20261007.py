"""2026-10-07 — an unrecognised screen is asked about, not stopped on; the answer is remembered.

Contract (council/engine.py ensure_ready + _ask_not_ready, council/guidance.py, webui pause panel):
- a screen that keeps changing counts as busy even when no busy_re matches: the engine waits (up to turn_timeout);
- a static screen it cannot classify pauses the run after ready_timeout with the screen's tail in the journal, and
  offers ready / once / wait / relaunch / stop;
- "ready" dispatches now and records the bottom line of the screen (digits generalised) in the guidance file, so the
  same kind of screen is treated as idle next time without asking; "once" dispatches without recording;
- dry runs still stop (nobody is there to answer).
No tmux, no CLI, no desktop: capture / clock / sleep / notify / ledger are patched; _launch_role_session is stubbed.
"""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from council import adapters, engine, guidance, webui
from tests.test_fixes_20260930 import FakeClock, Patched, make_engine

AGY_IDLE = "● Bash(echo hi)\n  hi\n>\n? for shortcuts                 Gemini 3.1 Pro · high\n"
# Unclassifiable: no empty input box on screen (an overlay took it), a footer the agy rule does not know, static, not busy.
AGY_ODD = "● Bash(echo hi)\n  hi\n  ◇ Updating extensions 2/5…\n? for shortcuts    Gemini 3.1 Pro · high · 1 task(s) · /tasks · ⚡ 2 pending hooks\n"
SPIN = ["⠋ Reticulating splines\n", "⠙ Reticulating splines\n", "⠹ Reticulating splines\n"]


def make_directed_engine(case: unittest.TestCase, coord_cli: str = "echo", role_cli: str = "echo", extra: str = "", flow: int = 0):
    """A council WITH a coordinator (phase 2 runs), stubbed like make_engine: no tmux, no CLI. `flow` adds that many
    scripted outings of role r (phase 1)."""
    tmp = _tmp("cc-dir1007-", case)
    steps = "".join(f'[[flow]]\nrole = "r"\nprompt = "scripted outing {k}"\n' for k in range(1, flow + 1))
    (tmp / "t.toml").write_text('task = "t"\n[council]\nready_timeout = 30\nturn_timeout = 600\nconverge_guard = false\n'
                                f'gap_seconds = 0\n{extra}\n[coordinator]\nenabled = true\ncli = "{coord_cli}"\n'
                                f'[[roles]]\nname = "r"\ncli = "{role_cli}"\n{steps}')
    council, _ = engine.load(tmp / "t.toml", workspace=tmp / "ws")
    eng = engine.Engine(council, "t", dry=False)
    eng.journal_events = []
    eng.journal = lambda **kw: eng.journal_events.append(kw)
    eng.status = lambda *a, **k: None
    eng.stop_requested = lambda: False
    eng._cli_limit_state = lambda role: ""
    eng._limit_confirmed = lambda role, ad: False
    eng._session_alive = lambda role: True
    eng.c.workspace.mkdir(parents=True, exist_ok=True)
    eng.state_dir.mkdir(parents=True, exist_ok=True)

    def _never(*a, **k):
        raise AssertionError("tests must not launch real tmux sessions")
    eng._launch_role_session = _never
    eng._judge_turn = _never          # a real judge turn would dispatch to a CLI; tests that want one stub it
    return eng, council.role("r")


def _tmp(prefix: str, case: unittest.TestCase) -> Path:
    tmp = Path(tempfile.mkdtemp(prefix=prefix))
    case.addCleanup(lambda: subprocess.run(["rm", "-rf", str(tmp)]))
    return tmp


class Asked(Patched):
    """An agy engine whose pause can be answered: the answer is written only once the engine has journalled `paused`
    (its first poll inside _pause_for_decision sleeps, then it looks), never before — a decision file that exists when a
    pause begins is set aside as stale."""

    def setUp(self):
        self.clock = FakeClock()
        self.patch(engine, "_now", self.clock.now)
        self.patch(engine, "_notify", lambda *a, **k: None)
        self.patch(engine.ledger, "ensure_pane_log", lambda *a, **k: None)
        self.patch(guidance, "PATH", _tmp("cc-guid1007-", self) / "guidance.jsonl")
        self.eng, self.role = make_engine("agy")
        self.eng.state_dir.mkdir(parents=True, exist_ok=True)   # where the decision file lands
        self.answers: list = []
        self.delivered = 0

        def sleep(s):
            self.clock.sleep(s)
            if self.answers and len(self.paused()) > self.delivered:
                # Simulate the bound on-disk wire format (including invalid answers for revalidation).
                pause = engine.read_pause(self.eng.state_dir)
                choice, _, value = self.answers.pop(0).partition(":")
                answer = dict(choice=choice, value=value, request_id="fake", run_id=self.eng.run_id,
                              pause_id=pause["pause_id"])
                engine._save_json(self.eng.state_dir / "pause.json", dict(pause, status="received", decision=answer))
                self.delivered += 1
        self.patch(engine.time, "sleep", sleep)
        self.screen = AGY_ODD
        self.patch(engine.tmuxio, "capture", lambda *a, **k: self.screen() if callable(self.screen) else self.screen)

    def paused(self):
        return [e for e in self.eng.journal_events if e["kind"] == "paused"]

    def kinds(self):
        return [e["kind"] for e in self.eng.journal_events]

    def rules(self):
        p = guidance.PATH
        return [json.loads(ln) for ln in p.read_text().splitlines()] if p.exists() else []


class AnUnrecognisedScreenIsAskedAboutNotStoppedOn(Asked):
    def test_precondition_the_odd_footer_is_neither_ready_nor_busy_nor_waiting(self):
        ad = adapters.get("agy")
        self.assertFalse(ad.is_ready(AGY_ODD))
        self.assertFalse(ad.busy_re.search(AGY_ODD))
        self.assertFalse(ad.is_waiting_human(AGY_ODD))

    def test_after_ready_timeout_the_run_pauses_with_the_screen_instead_of_stopping(self):
        self.answers = ["stop"]
        with self.assertRaises(engine.Stop) as cm:
            self.eng.ensure_ready(self.role)
        self.assertIn("not ready", str(cm.exception))
        self.assertEqual(len(self.paused()), 1)
        pz = self.paused()[0]
        self.assertEqual(pz["why"], "not_ready")
        self.assertEqual(pz["options"], ["ready", "once", "wait", "relaunch", "stop"])
        self.assertEqual((pz["role"], pz["cli"]), ("r", "agy"))
        self.assertIn("⚡ 2 pending hooks", pz["screen"], "the operator sees what the CLI shows")
        self.assertEqual(pz["line"], "? for shortcuts    Gemini 3.1 Pro · high · 1 task(s) · /tasks · ⚡ 2 pending hooks")
        self.assertGreaterEqual(self.clock.t - 1000.0, 30, "asked only after ready_timeout, not at once")
        self.assertLess(self.clock.t - 1000.0, 45)

    def test_ready_dispatches_now_and_teaches_the_engine_the_screen(self):
        self.answers = ["ready:它在后台跑着 tail,等于空闲"]
        self.eng.ensure_ready(self.role)                      # returns: dispatch now
        self.assertEqual(len(self.paused()), 1)
        self.assertIn("guidance", self.kinds())
        rules = self.rules()
        self.assertEqual(len(rules), 1)
        r = rules[0]
        self.assertEqual((r["cli"], r["kind"], r["note"]), ("agy", "ready", "它在后台跑着 tail,等于空闲"))
        self.assertEqual(r["workspace"], str(self.eng.c.workspace))
        # the same kind of screen — other numbers — is idle from now on, for the adapter and for a fresh engine
        later = AGY_ODD.replace("1 task(s)", "3 task(s)").replace("2 pending", "7 pending")
        self.assertTrue(adapters.get("agy").is_ready(later))
        self.assertFalse(adapters.get("agy").is_ready(later + "⠋ Thinking… (esc to interrupt)\n"), "busy still vetoes")
        self.assertFalse(guidance.says_ready("codex", later), "taught for agy, not for every CLI")
        eng2, role2 = make_engine("agy")
        self.screen = later
        start = self.clock.t
        eng2.ensure_ready(role2)
        self.assertLess(self.clock.t - start, 10, "no pause, no timeout: recognised at once")
        self.assertNotIn("paused", [e["kind"] for e in eng2.journal_events])

    def test_the_same_screen_is_not_recorded_twice(self):
        self.answers = ["ready"]
        self.eng.ensure_ready(self.role)
        self.assertFalse(guidance.remember("agy", "ready", self.rules()[0]["pattern"], "x"))
        self.assertEqual(len(self.rules()), 1)

    def test_once_dispatches_without_teaching(self):
        self.answers = ["once"]
        self.eng.ensure_ready(self.role)
        self.assertEqual(len(self.paused()), 1)
        self.assertEqual(self.rules(), [])
        self.assertNotIn("guidance", self.kinds())
        self.assertFalse(adapters.get("agy").is_ready(AGY_ODD))

    def test_wait_keeps_waiting_a_whole_turn_timeout_and_dispatches_when_it_turns_idle(self):
        self.answers = ["wait"]
        t0 = self.clock.t
        self.screen = lambda: AGY_IDLE if self.clock.t - t0 > 300 else AGY_ODD   # idle 5 min later (turn_timeout=600)
        self.eng.ensure_ready(self.role)
        self.assertEqual(len(self.paused()), 1, "asked once, then waited as told")
        self.assertGreater(self.clock.t - t0, 300)
        self.assertLess(self.clock.t - t0, 330)

    def test_wait_on_a_screen_that_never_changes_asks_again_after_turn_timeout(self):
        self.answers = ["wait", "stop"]
        with self.assertRaises(engine.Stop):
            self.eng.ensure_ready(self.role)
        self.assertEqual(len(self.paused()), 2)
        self.assertGreaterEqual(self.clock.t - 1000.0, 30 + 600)

    def test_relaunch_restarts_the_role_s_terminal_and_waits_for_it(self):
        self.answers = ["relaunch"]
        launched = []

        def relaunch(role, cmd):
            launched.append(cmd)
            self.screen = AGY_IDLE
            return True
        self.eng._launch_role_session = relaunch
        self.eng.ensure_ready(self.role)
        self.assertEqual(launched, [self.role.launch_command()])
        self.assertIn("relaunch", self.kinds())

    def test_a_relaunch_that_fails_stops_with_a_reason(self):
        self.answers = ["relaunch"]
        self.eng._launch_role_session = lambda role, cmd: False
        with self.assertRaises(engine.Stop) as cm:
            self.eng.ensure_ready(self.role)
        self.assertIn("重开终端失败", str(cm.exception))

    def test_a_dry_run_still_stops_nobody_is_there_to_answer(self):
        self.eng.dry = True
        with self.assertRaises(engine.Stop) as cm:
            self.eng.ensure_ready(self.role)
        self.assertIn("not_ready", str(cm.exception))
        self.assertEqual(self.paused(), [])


class AChangingScreenIsBusyWhateverItSays(Asked):
    """compacting / thinking / a spinner in words the busy rule has never seen: the picture keeps changing, so the
    engine waits for it to settle instead of running out of patience at ready_timeout."""

    def test_an_unknown_spinner_is_waited_for_then_the_idle_screen_is_dispatched_to(self):
        t0 = self.clock.t
        self.screen = lambda: AGY_IDLE if self.clock.t - t0 > 200 else SPIN[int(self.clock.t) % 3]
        self.eng.ensure_ready(self.role)
        self.assertEqual(self.paused(), [], "never asked: it was visibly working")
        self.assertGreater(self.clock.t - t0, 200, "far beyond ready_timeout=30")
        busy = [e for e in self.eng.journal_events if e["kind"] == "wait_busy"]
        self.assertEqual([e["how"] for e in busy], ["motion"])

    def test_motion_is_bounded_by_turn_timeout_then_the_operator_is_asked(self):
        self.answers = ["stop"]
        self.screen = lambda: SPIN[int(self.clock.t) % 3]
        with self.assertRaises(engine.Stop):
            self.eng.ensure_ready(self.role)
        self.assertEqual(len(self.paused()), 1)
        self.assertGreaterEqual(self.clock.t - 1000.0, 600)
        self.assertLess(self.clock.t - 1000.0, 600 + 60)


class GuidancePatterns(unittest.TestCase):
    def test_digits_and_spacing_are_generalised_the_rest_is_literal(self):
        line, pat = guidance.fingerprint("╭──╮\n│ > │\n╰──╯\n? for shortcuts   Gemini 3.1 Pro · high · 1 task(s) · /tasks\n")
        self.assertEqual(line, "? for shortcuts   Gemini 3.1 Pro · high · 1 task(s) · /tasks")
        import re
        rx = re.compile(pat, re.I)
        self.assertTrue(rx.search("? for shortcuts Gemini 3.8 Flash · high · 12 task(s) · /tasks".replace("3.8 Flash", "3.1 Pro")))
        self.assertTrue(rx.search("  ? FOR SHORTCUTS   Gemini 3.1 Pro · high · 12 task(s) · /tasks  "))
        self.assertFalse(rx.search("? for shortcuts   Gemini 3.1 Pro · high"), "a different footer is not the taught one")
        self.assertFalse(rx.search("? for shortcuts   Gemini 3.8 Flash · high · 1 task(s) · /tasks"), "words are literal")

    def test_pure_decoration_lines_are_skipped_and_an_empty_screen_teaches_nothing(self):
        self.assertEqual(guidance.fingerprint("╭──╮\n│  │\n╰──╯\n"), ("", ""))
        self.assertEqual(guidance.fingerprint(""), ("", ""))
        self.assertFalse(guidance.remember("agy", "ready", "", "", ""))

    def test_only_the_bottom_three_telling_lines_count(self):
        with mock.patch.object(guidance, "PATH", _tmp("cc-guid1007b-", self) / "g.jsonl"):
            guidance.remember("agy", "ready", guidance.pattern_for("MAGIC FOOTER 1"), "MAGIC FOOTER 1")
            self.assertTrue(guidance.says_ready("agy", "a\nb\nMAGIC FOOTER 7\n\n╰──╯\n"))
            self.assertFalse(guidance.says_ready("agy", "MAGIC FOOTER 7\na\nb\nc\nd\n"), "scrolled away = not the footer")
            self.assertFalse(guidance.says_ready("kimi", "MAGIC FOOTER 7\n"))

    def test_a_broken_line_in_the_file_is_skipped_not_fatal(self):
        p = _tmp("cc-guid1007c-", self) / "g.jsonl"
        p.write_text('not json\n{"cli": "agy", "kind": "ready", "pattern": "(unclosed"}\n'
                     '{"cli": "agy", "kind": "ready", "pattern": "^ok$"}\n')
        with mock.patch.object(guidance, "PATH", p):
            self.assertEqual([e["pattern"] for e in guidance.load()], ["^ok$"])
            self.assertTrue(guidance.says_ready("agy", "x\nok\n"))

    def test_the_test_suite_never_reads_the_user_s_own_file(self):
        self.assertEqual(os.environ.get("COUNCIL_GUIDANCE_FILE"), "/nonexistent/cli-council-tests/guidance.jsonl")


class AnEmptyInputBoxIsIdleWhateverTheFooterSays(unittest.TestCase):
    """2026-10-07, the user on the not_ready panel screenshot: "agy 的那个 terminal 里面明明没有需要「暂停等你决定」的" —
    a bare `>` input box at the bottom is what a person looks at, not the footer's wording (adapters.Adapter.prompt_re)."""

    FIX = Path(__file__).resolve().parent / "fixtures" / "agy-background-task-2026-10-06.txt"

    def test_the_real_screen_with_an_unknown_footer_is_still_idle(self):
        ad = adapters.get("agy")
        screen = self.FIX.read_text().replace("· 1 task(s) · /tasks", "· 1 task(s) · /tasks · ⚡ 2 pending hooks")
        self.assertFalse(ad.ready_re.search(screen), "precondition: the footer rule does not know this footer")
        self.assertTrue(ad.is_ready(screen))
        self.assertFalse(ad.is_ready(screen + "⠋ Working… (esc to cancel)\n"), "busy still vetoes")
        self.assertFalse(ad.is_ready(screen.replace("\n>\n", "\n> [cli-council r3/scout] Read the file x\n")),
                         "text left in the box is not an empty box")

    def test_a_bare_prompt_far_up_in_the_scrollback_does_not_count(self):
        self.assertFalse(adapters.get("agy").is_ready(">\n" + "\n".join(f"line {i}" for i in range(20)) + "\nunknown footer\n"))

    def test_blank_rows_under_the_footer_do_not_hide_the_box(self):
        """capture-pane can return the pane's empty bottom rows; the box must be found among the last non-blank lines."""
        screen = self.FIX.read_text().replace("· 1 task(s) · /tasks", "· unknown footer") + "\n" * 12
        self.assertTrue(adapters.get("agy").is_ready(screen))


class FeedbackCheckpoints(Asked):
    """Three triggers — ASK-HUMAN: (legacy ASK-PI:), DECISION: ASK, and the page's interrupt request (an ask file in
    the run dir) — all pause with why=feedback; the answer lands in feedback/stepNNN.md and in every later prompt."""

    def report(self, text, status="ok"):
        rd = self.eng.rounds_dir / "7"
        rd.mkdir(parents=True, exist_ok=True)
        (rd / "r.report.md").write_text(text)
        return {"role": "r", "round": 7, "status": status, "report": text}

    def feedback_files(self):
        d = self.eng.state_dir / "feedback"
        return sorted(p.name for p in d.glob("*.md")) if d.is_dir() else []

    def test_fixed_rotation_honours_interrupt_and_report_before_closing(self):
        eng = self.eng
        eng.start_sessions = mock.Mock()
        eng.harvest = mock.Mock()
        eng.round_converged = mock.Mock(return_value=True)
        eng.run_turn = mock.Mock(return_value={"role": "r", "round": 1, "status": "ok",
                                               "report": "ASK-HUMAN: Keep CSV?\nVERDICT: APPROVE\n"})
        (eng.state_dir / "ask").write_text("interrupt")
        self.answers = ["continue", "feedback:Keep CSV"]
        with mock.patch.object(engine.ledger, "scan"), mock.patch.object(engine.ledger, "is_empty", return_value=True):
            self.assertEqual(eng._run_locked(), "converged")
        self.assertEqual([p["source"] for p in self.paused()], ["ask", "report"])
        self.assertIn("Keep CSV", eng._feedback_section())

    def test_an_ask_pi_line_pauses_after_the_turn_and_the_answer_enters_every_later_prompt(self):
        res = self.report("候选格式:\n1. 紧凑 JSON\n2. 多行 JSON\n3. CSV\n\n"
                          "ASK-PI: 三种候选格式,请选默认格式\n再看 formats.md 第 2 节\n\nVERDICT: CHANGES\nCC-DONE-x\n")
        self.answers = ["feedback:请优先支持 JSON。输出需要包含字段名，\n下一轮按这个重提"]
        self.eng._maybe_ask_from_report(7, self.role, res)
        pz = self.paused()[0]
        self.assertEqual((pz["why"], pz["role"], pz["source"], pz["step"]), ("feedback", "r", "report", 7))
        self.assertEqual(pz["options"], ["feedback", "continue", "stop"])
        self.assertTrue(pz["question"].startswith("三种候选格式"))
        self.assertIn("再看 formats.md 第 2 节", pz["question"], "the rest of the paragraph belongs to the question")
        self.assertNotIn("VERDICT", pz["question"])
        self.assertIn("候选格式", pz["excerpt"])
        self.assertTrue(pz["report"].endswith("rounds/7/r.report.md"))
        self.assertEqual(self.feedback_files(), ["step007.md"])
        text = (self.eng.state_dir / "feedback" / "step007.md").read_text()
        self.assertIn("请优先支持 JSON", text)
        self.assertIn("\n下一轮按这个重提", text, "newlines kept")
        fb = [e for e in self.eng.journal_events if e["kind"] == "feedback"]
        self.assertEqual(fb[0]["file"], str(self.eng.state_dir / "feedback" / "step007.md"))
        prompt = self.eng.compose_prompt(self.role, 8, "CC-DONE-y")
        self.assertIn("## 操作员的反馈", prompt)
        self.assertIn("请优先支持 JSON", prompt)
        self.assertLess(prompt.index("操作员的反馈"), prompt.index("## Shared context"))
        # Preserve legacy reports verbatim. Only the new instructions use the primary marker.
        history, instructions = prompt.split("## How to finish")
        self.assertIn("ASK-PI:", history)
        self.assertIn("ASK-HUMAN:", instructions, "every role is told how to ask")
        self.assertNotIn("ASK-PI:", instructions)

    def test_the_question_stops_at_a_blank_line_the_verdict_or_the_token(self):
        """Self-review 2026-10-07: the first version appended "VERDICT: CHANGES" and the completion token to the question
        whenever the marker line was followed by a blank line or directly by the VERDICT line — the two common shapes."""
        for body, want in ((" ASK-PI: 三种导出格式两种格式,请选  \n\nVERDICT: CHANGES\nCC-DONE-x\n", "三种导出格式两种格式,请选"),
                           ("- ASK-PI: 选一个\nVERDICT: CHANGES\n", "选一个"),
                           ("ASK-PI: 选一个\n再看第 2 节\nCC-DONE-x\n", "选一个\n再看第 2 节"),
                           ("ASK-PI: 只有这一行", "只有这一行"),
                           # the spellings models actually produce (fourth review, 2026-10-08: none of these matched before)
                           ("`ASK-PI: 选一个`\n\nVERDICT: CHANGES\n", "选一个"),
                           ("**ASK-PI:** 选一个\nVERDICT: CHANGES\n", "选一个"),
                           ("**ASK-PI**: 选一个\n", "选一个"),
                           ("- `ASK-PI: 选一个`\n", "选一个"),
                           ("ASK-PI:\n请选格式\n- S1 CSV\n- S2 JSON\n\nVERDICT: CHANGES\n", "请选格式\n- S1 CSV\n- S2 JSON")):
            for marker in ("ASK-PI", "ASK-HUMAN"):
                with self.subTest(marker=marker, body=body):
                    self.eng.journal_events.clear()
                    self.delivered = 0
                    self.answers = ["continue"]
                    self.eng._maybe_ask_from_report(7, self.role, self.report(body.replace("ASK-PI", marker)))
                    self.assertEqual(self.paused()[0]["question"], want, body)

    def test_a_bare_marker_with_no_question_is_ignored(self):
        self.eng._maybe_ask_from_report(7, self.role, self.report("**ASK-PI:**\n\nVERDICT: CHANGES\n"))
        self.assertEqual(self.paused(), [])

    def test_quoting_the_marker_mid_sentence_is_not_asking(self):
        self.eng._maybe_ask_from_report(7, self.role, self.report("fine. the prompt said to write ASK-PI: only at forks\nVERDICT: APPROVE\n"))
        self.assertEqual(self.paused(), [])
        self.assertEqual(self.eng._feedback_section(), "")

    def test_a_failed_turn_is_not_asked_about(self):
        self.eng._maybe_ask_from_report(7, self.role, self.report("ASK-PI: 选\n", status="timeout"))
        self.assertEqual(self.paused(), [])

    def test_continue_means_no_feedback(self):
        self.answers = ["continue"]
        self.eng._maybe_ask_from_report(7, self.role, self.report("ASK-PI: 选一个\nVERDICT: CHANGES\n"))
        self.assertEqual(len(self.paused()), 1)
        self.assertEqual(self.feedback_files(), [])
        self.assertEqual(self.eng._feedback_section(), "")
        fb = [e for e in self.eng.journal_events if e["kind"] == "feedback"]
        self.assertTrue(fb and fb[0].get("none"))

    def test_stop_stops(self):
        self.answers = ["stop"]
        with self.assertRaises(engine.Stop):
            self.eng._maybe_ask_from_report(7, self.role, self.report("ASK-PI: 选一个\nVERDICT: CHANGES\n"))

    def test_the_interrupt_file_pauses_before_the_next_dispatch_once(self):
        (self.eng.state_dir / "ask").write_text("2026-10-07 04:30\n")
        self.answers = ["feedback:先别往下走,输出格式要改"]
        self.eng._honour_ask_request(7)
        self.assertEqual((self.paused()[0]["source"], self.paused()[0]["role"]), ("ask", "你"))
        self.assertFalse((self.eng.state_dir / "ask").exists())
        self.assertTrue((self.eng.state_dir / "ask.used-step7").exists(), "kept, not deleted")
        self.assertEqual(self.feedback_files(), ["step007.md"])
        self.eng._honour_ask_request(8)
        self.assertEqual(len(self.paused()), 1, "consumed: asks once per button press")

    def test_two_answers_at_the_same_step_are_both_kept_in_order(self):
        (self.eng.state_dir / "ask").write_text("x\n")
        self.answers = ["feedback:第一条", "feedback:第二条"]
        self.eng._honour_ask_request(7)
        self.eng._maybe_ask_from_report(7, self.role, self.report("ASK-PI: 选\nVERDICT: CHANGES\n"))
        self.assertEqual(self.feedback_files(), ["step007-2.md", "step007.md"])
        sec = self.eng._feedback_section()
        self.assertLess(sec.index("第一条"), sec.index("第二条"))

    def test_dry_runs_skip_the_checkpoint(self):
        self.eng.dry = True
        self.eng._maybe_ask_from_report(7, self.role, self.report("ASK-PI: 选\nVERDICT: CHANGES\n"))
        self.assertEqual(self.paused(), [])
        self.assertIn("feedback_skipped", self.kinds())

    def test_the_coordinator_s_form_c_is_parsed_and_an_operator_may_not_use_it(self):
        d = self.eng._parse_decision("DECISION: ASK\nQUESTION:\nscout 提出的三种导出格式,见 rounds/3/scout.report.md;请选一个或给新方向\n")
        self.assertEqual((d["ask"], d["converged"], d["next"]), (True, False, ""))
        self.assertTrue(d["text"].startswith("scout 提出的三种导出格式"))
        self.assertEqual(self.eng._parse_decision("DECISION: ASK\n")["text"], "")
        self.assertIsNone(self.eng._parse_decision("DECISION: NEXT\nROLE: nobody\n"), "unchanged: unknown role is unparsable")
        (self.eng.state_dir / "next.md").write_text("DECISION: ASK\nQUESTION:\nx\n")
        self.assertIsNone(self.eng._operator_directive(9))
        self.assertFalse((self.eng.state_dir / "next.md").exists())

    def test_in_directed_mode_the_coordinator_s_ask_is_answered_before_its_next_decision(self):
        eng, role = make_directed_engine(self)
        self.eng = eng                                   # the sleep hook answers this engine's pause
        decisions = [{"converged": False, "next": "", "ask": True, "text": "输出格式请你定:见 rounds/1/r.report.md"},
                     {"converged": False, "next": "r", "text": "按操作员的反馈重提"},
                     {"converged": True, "next": "", "text": "done"}]
        seen = []

        def direct_step(step):
            seen.append(eng._feedback_section())
            return decisions.pop(0)
        eng.direct_step = direct_step
        eng.run_turn = lambda role, rnd, addendum="", **kw: {"role": role.name, "round": rnd, "status": "ok",
                                                             "report": f"got: {addendum}\nVERDICT: APPROVE\n"}
        eng.harvest = lambda res: None
        eng.pace = lambda: None
        self.answers = ["feedback:增加导出选项,需要 CSV"]
        self.assertEqual(eng._run_directed(), "converged")
        self.assertEqual(len(self.paused()), 1)
        self.assertEqual(self.paused()[0]["source"], "coordinator")
        self.assertEqual(seen[0], "", "nothing to pass on at the first decision")
        self.assertIn("增加导出选项", seen[1], "the answer is in the coordinator's very next prompt section")
        self.assertIn("增加导出选项", seen[2])


class TheCoordinatorLooksBeforeTheOperatorIsAsked(Asked):
    """The engine calls no
    model API, so when the rules cannot classify a screen it hands the screen's tail to the coordinator's own CLI
    session (READY / BUSY / WAITING / UNKNOWN) and only asks the operator when that fails too."""

    def setUp(self):
        super().setUp()
        self.eng, self.role = make_directed_engine(self, coord_cli="claude", role_cli="agy")
        self.verdicts: list = []
        self.judge_prompts: list = []

        def judge_turn(coord, pf, out, nonce):
            self.assertEqual(coord.cli, "claude")
            self.judge_prompts.append(pf.read_text())
            out.write_text(self.verdicts.pop(0))
            return "ok"
        self.eng._judge_turn = judge_turn
        self.screen = AGY_ODD

    def judged(self):
        return [e for e in self.eng.journal_events if e["kind"] == "judge"]

    def test_ready_from_the_coordinator_dispatches_and_teaches_the_engine(self):
        self.verdicts = ["STATE: READY\nWHY: 输入框空着,后台 tail 只是任务计数\n"]
        t0 = self.clock.t
        self.eng.ensure_ready(self.role)
        self.assertEqual(self.paused(), [], "the operator was not bothered")
        self.assertEqual([e["verdict"] for e in self.judged()], ["READY"])
        self.assertGreaterEqual(self.clock.t - t0, 30, "the rules got their ready_timeout first")
        p = self.judge_prompts[0]
        self.assertIn("⚡ 2 pending hooks", p, "the coordinator sees the screen's tail")
        self.assertIn("STATE: <READY|BUSY|WAITING|UNKNOWN>", p)
        self.assertIn("judge/001-r.md", p)
        rules = self.rules()
        self.assertEqual(len(rules), 1)
        self.assertTrue(rules[0]["note"].startswith("coordinator 判定:输入框空着"))
        self.assertTrue(adapters.get("agy").is_ready(AGY_ODD.replace("1 task(s)", "4 task(s)")), "taught: next time no judge, no question")

    def test_busy_from_the_coordinator_means_a_patient_wait_then_another_look(self):
        self.verdicts = ["STATE: BUSY\nWHY: 还在装扩展\n", "STATE: READY\nWHY: 装完了\n"]
        t0 = self.clock.t
        self.eng.ensure_ready(self.role)
        self.assertEqual([e["verdict"] for e in self.judged()], ["BUSY", "READY"])
        self.assertGreaterEqual(self.clock.t - t0, 30 + 300, "waited at least five minutes after BUSY")
        self.assertEqual(self.paused(), [])

    def test_the_screen_turning_idle_during_the_wait_needs_no_second_look(self):
        self.verdicts = ["STATE: BUSY\nWHY: 还在装扩展\n"]
        t0 = self.clock.t
        self.screen = lambda: AGY_IDLE if self.clock.t - t0 > 100 else AGY_ODD
        self.eng.ensure_ready(self.role)
        self.assertEqual(len(self.judged()), 1)
        self.assertEqual(self.verdicts, [], "nothing left unasked")

    def test_unknown_from_the_coordinator_falls_back_to_the_operator(self):
        self.verdicts = ["STATE: UNKNOWN\nWHY: 看不出\n"]
        self.answers = ["once"]
        self.eng.ensure_ready(self.role)
        self.assertEqual([e["verdict"] for e in self.judged()], ["UNKNOWN"])
        self.assertEqual(len(self.paused()), 1)
        self.assertEqual(self.paused()[0]["why"], "not_ready")

    def test_an_unparsable_answer_counts_as_no_answer(self):
        self.verdicts = ["I think it is fine\n"]
        self.answers = ["once"]
        self.eng.ensure_ready(self.role)
        self.assertEqual([e["verdict"] for e in self.judged()], ["none"])
        self.assertEqual(len(self.paused()), 1)

    def test_three_busy_verdicts_then_the_operator_is_asked(self):
        self.verdicts = ["STATE: BUSY\nWHY: a\n", "STATE: BUSY\nWHY: b\n", "STATE: BUSY\nWHY: c\n"]
        self.answers = ["once"]
        self.eng.ensure_ready(self.role)
        self.assertEqual(len(self.judged()), 3)
        self.assertEqual(len(self.paused()), 1)

    def test_waiting_from_the_coordinator_notifies_and_waits_for_the_screen_to_change(self):
        from tests.test_fixes_20260930 import mock_pane
        mock_pane(self, "agy")
        self.verdicts = ["STATE: WAITING\nWHY: 有个信任弹窗\n"]
        t0 = self.clock.t
        # the operator clears the dialog two minutes after the verdict; the idle screen then follows
        self.screen = lambda: AGY_IDLE if self.clock.t - t0 > 30 + 120 else AGY_ODD
        self.eng.ensure_ready(self.role)
        kinds = self.kinds()
        self.assertIn("waiting_human", kinds)
        self.assertIn("waiting_cleared", kinds)
        self.assertLess(kinds.index("waiting_human"), kinds.index("waiting_cleared"))
        self.assertEqual(self.paused(), [])

    def test_the_judge_file_ends_with_the_token_and_numbering_continues_across_engine_processes(self):
        (self.eng.state_dir / "judge").mkdir(parents=True, exist_ok=True)
        (self.eng.state_dir / "judge" / "003-r.prompt.md").write_text("left by the engine before a restart")
        self.verdicts = ["STATE: READY\nWHY: ok\nCC-DONE-whatever\n"]
        self.eng.ensure_ready(self.role)
        p = self.judge_prompts[0]
        self.assertIn("judge/004-r.md", p, "continues after what is on disk, never overwrites")
        nonce = [ln for ln in p.splitlines() if ln.startswith("CC-DONE-")][0]
        self.assertIn(f"\n{nonce}\n然后也在终端里单独打印这一行 token:{nonce}", p, "the file itself carries the token")
        self.assertEqual([e["verdict"] for e in self.judged()], ["READY"])

    def test_a_judge_turn_is_paced_like_any_dispatch(self):
        self.verdicts = ["STATE: READY\nWHY: ok\n"]
        paced = []
        self.eng.pace = lambda: paced.append(1)
        self.eng.ensure_ready(self.role)
        self.assertEqual(paced, [1])

    def test_no_judge_for_dry_runs_echo_coordinators_the_coordinator_itself_or_when_switched_off(self):
        self.eng.dry = True
        self.assertEqual(self.eng._judge_screen(self.role), "")
        self.eng.dry = False
        self.assertEqual(self.eng._judge_screen(self.eng.c.coordinator), "", "it cannot judge its own screen")
        eng2, role2 = make_directed_engine(self, coord_cli="echo", role_cli="agy")
        self.assertEqual(eng2._judge_screen(role2), "")
        eng3, role3 = make_directed_engine(self, coord_cli="claude", role_cli="agy", extra="judge_screens = false")
        self.assertEqual(eng3._judge_screen(role3), "")
        self.assertEqual(self.judge_prompts, [], "none of these dispatched anything")

    def test_the_page_shows_the_coordinator_executing_while_it_judges_and_not_after(self):
        src = __import__("inspect").getsource(webui._progress)
        self.assertIn('elif k == "judge_dispatch"', src)
        self.assertIn('elif k == "judge"', src)

    def test_after_a_coordinator_ask_the_resumed_engine_still_finds_the_last_report(self):
        """Self-review 2026-10-07: the checkpoint saved after DECISION: ASK carries last_step, so a resume right after it
        does not lose the last speaker's report (without it, the next CONVERGED was rejected once by the gate)."""
        eng, role = make_directed_engine(self, coord_cli="claude", role_cli="agy")
        eng.c.converge_guard = True
        rd = eng.rounds_dir / "3"
        rd.mkdir(parents=True)
        # A pre-nonce resume needs the dispatch and successful receipt as well as the checkpoint.
        engine.Engine.journal(eng, kind="dispatch", role="r", round=3)
        (rd / "r.report.md").write_text("done\nVERDICT: APPROVE\n")
        os.utime(rd / "r.report.md", (self.clock.t, self.clock.t))
        engine.Engine.journal(eng, kind="turn_done", role="r", round=3, status="ok")
        eng.save_checkpoint(step=4, fi=0, passes=0, rejects=0, last_role="r", last_step=3, mode="asked")
        eng._resume = json.loads(eng.checkpoint_path.read_text())
        eng.direct_step = lambda step: {"converged": True, "next": "", "text": "done"}
        eng.pace = lambda: None
        self.assertEqual(eng._run_directed(), "converged")
        self.assertNotIn("guard.report.md", [p.name for p in eng.rounds_dir.rglob("*")], "no spurious guard rejection")


class FeedbackFlowsThroughAScriptedRun(Asked):
    """Whole-run check (fourth review, 2026-10-08): a scripted run where the role's first report carries ASK-HUMAN. The run
    must pause after that outing, the answer must land in the NEXT outing's prompt file on disk (the real compose path,
    not a stub), and the run must still converge. Only tmux-touching methods are stubbed: ensure_ready, _dispatch and
    _await_completion (which writes the role's report / the coordinator's scripted decision)."""

    def test_the_answer_reaches_the_next_prompt_file_and_the_run_converges(self):
        eng, role = make_directed_engine(self, coord_cli="echo", role_cli="echo", flow=2)
        self.eng = eng
        eng.ensure_ready = lambda r: None
        eng._dispatch = lambda r, pointer, **ev: True
        eng.pace = lambda: None
        reports = {1: "候选格式:\n1. 紧凑 JSON\n2. 多行 JSON\n\nASK-HUMAN: 两种格式,请选格式或补充\n\nVERDICT: CHANGES\n",
                   2: "按操作员的反馈重提:CSV 格式\nVERDICT: APPROVE\n"}

        def await_completion(r, report_file, nonce, pointer=""):
            if report_file.name == "_decision.md":                      # echo coordinator after the flow: converge
                report_file.write_text("DECISION: CONVERGED\nFINAL:\nok\n")
            else:
                report_file.write_text(reports[int(report_file.parent.name)] + nonce + "\n")
            return "ok"
        eng._await_completion = await_completion
        self.answers = ["feedback:请优先支持 JSON。"]
        self.assertEqual(eng._run_directed(), "converged")
        self.assertEqual(len(self.paused()), 1)
        self.assertEqual((self.paused()[0]["why"], self.paused()[0]["step"], self.paused()[0]["source"]), ("feedback", 1, "report"))
        p1 = (eng.rounds_dir / "1" / "r.prompt.md").read_text()
        p2 = (eng.rounds_dir / "2" / "r.prompt.md").read_text()
        self.assertNotIn("操作员的反馈", p1, "nothing to pass on at the first outing")
        self.assertIn("## 操作员的反馈", p2)
        self.assertIn("请优先支持 JSON", p2)
        self.assertIn("scripted outing 2", p2, "the step's own prompt is still there")
        self.assertEqual(sorted(f.name for f in (eng.state_dir / "feedback").glob("*.md")), ["step001.md"])
        self.assertTrue((eng.state_dir / "feedback" / "step001.md").read_text().startswith("### 第 1 步之后"))


class TheProgressStateMachineKnowsJudgeAndFeedback(unittest.TestCase):
    def setUp(self):
        tmp = _tmp("cc-prog1007-", self)
        self.ws = tmp / "ws"
        self.run = self.ws / ".council" / "runs" / "20261008-000000-eeeeee"
        self.run.mkdir(parents=True)
        (self.run / "state.json").write_text(json.dumps({"step": 3, "fi": 1, "turns_done": 4, "template": "x.toml"}))
        self.t = 1_000_000.0

    def journal(self, *events):
        lines = []
        for e in events:
            self.t += 1
            lines.append(json.dumps({**e, "t": self.t}, ensure_ascii=False))
        (self.run / "journal.jsonl").write_text("\n".join(lines) + "\n")

    def progress(self):
        with mock.patch.object(webui, "_lock_run_id", return_value=self.run.name):
            return webui._progress(self.ws)

    RUN = ({"kind": "run_start"}, {"kind": "dispatch", "role": "r", "round": 3, "fi": 0},
           {"kind": "turn_done", "role": "r", "round": 3, "status": "ok"})

    def test_a_feedback_pause_carries_the_question_and_then_clears(self):
        self.journal(*self.RUN, {"kind": "paused", "why": "feedback", "reason": "r 等你反馈:两种格式", "options": ["feedback", "continue", "stop"],
                                 "step": 3, "role": "r", "source": "report", "question": "两种格式,请选格式", "report": "/x/r.report.md", "excerpt": "候选…"})
        p = self.progress()
        self.assertEqual(p["state"], "paused")
        self.assertEqual((p["pause"]["why"], p["pause"]["source"], p["pause"]["question"]), ("feedback", "report", "两种格式,请选格式"))
        self.journal(*self.RUN, {"kind": "paused", "why": "feedback", "reason": "x", "options": ["feedback", "continue", "stop"]},
                     {"kind": "pause_cleared", "why": "feedback", "choice": "feedback", "value": "增加导出选项"},
                     {"kind": "dispatch", "role": "r", "round": 4, "fi": 1})
        p = self.progress()
        self.assertEqual((p["state"], p["role"]), ("running", "r"))

    def test_the_coordinator_is_executing_while_it_judges_and_not_after(self):
        self.journal(*self.RUN, {"kind": "judge_dispatch", "role": "r", "n": 1})
        p = self.progress()
        self.assertEqual((p["state"], p["role"]), ("running", "_coordinator"))
        self.journal(*self.RUN, {"kind": "judge_dispatch", "role": "r", "n": 1},
                     {"kind": "judge", "role": "r", "n": 1, "status": "ok", "verdict": "READY", "why": "空着"})
        p = self.progress()
        self.assertEqual(p["state"], "running")
        self.assertNotIn("role", p, "nobody is executing between the judge and the next dispatch")


class TheFeedbackAnswerAndTheInterruptButton(unittest.TestCase):
    def setUp(self):
        tmp = _tmp("cc-fb1007-", self)
        self.ws = tmp / "ws"
        self.run = self.ws / ".council" / "runs" / "20261007-000001-dddddd"
        self.run.mkdir(parents=True)
        (self.run / "state.json").write_text(json.dumps({"template": "", "turns_done": 3}))
        p = mock.patch.object(webui, "_lock_run_id", lambda *a, **k: self.run.name)
        p.start()
        self.addCleanup(p.stop)

    def test_feedback_keeps_its_newlines(self):
        code, j = webui._decide({"workspace": str(self.ws), "choice": "feedback", "value": "  请优先支持 JSON。\n\n下一个格式:CSV\n"})
        self.assertEqual((code, j["ok"]), (200, True))
        self.assertEqual((self.run / "decision").read_text(), "feedback:请优先支持 JSON。\n\n下一个格式:CSV\n")

    def test_empty_feedback_is_refused(self):
        code, j = webui._decide({"workspace": str(self.ws), "choice": "feedback", "value": " \n "})
        self.assertEqual(code, 400)
        self.assertIn("没有意见", j["error"])
        self.assertFalse((self.run / "decision").exists())

    def test_the_interrupt_button_drops_an_ask_file_in_the_live_run(self):
        code, j = webui._ask_request({"workspace": str(self.ws)})
        self.assertEqual((code, j["ok"], j["run_id"]), (200, True, self.run.name))
        self.assertTrue((self.run / "ask").exists())
        with mock.patch.object(webui, "_lock_run_id", return_value=None):
            self.assertEqual(webui._ask_request({"workspace": str(self.ws)})[0], 409)

    def test_the_page_has_the_button_and_the_panel(self):
        self.assertIn('id="askb"', webui.PAGE)
        self.assertIn("jpost('/api/ask'", webui.PAGE)
        self.assertIn("pz.why==='feedback'", webui.PAGE)
        self.assertIn("decide('feedback',$('dc_fb').value)", webui.PAGE)
        layout = (Path(webui.__file__).resolve().parent / "studio_assets" / "layout.js").read_text()
        self.assertIn("'askb'", layout, "the studio moves the same button into its run-actions bar")


class TheDecideEndpointAcceptsTheNewAnswers(unittest.TestCase):
    def setUp(self):
        tmp = _tmp("cc-decide1007-", self)
        self.ws = tmp / "ws"
        self.run = self.ws / ".council" / "runs" / "20261007-000000-cccccc"
        self.run.mkdir(parents=True)
        (self.run / "state.json").write_text(json.dumps({"template": "", "turns_done": 3}))
        p = mock.patch.object(webui, "_lock_run_id", lambda *a, **k: self.run.name)
        p.start()
        self.addCleanup(p.stop)

    def test_ready_carries_the_operator_s_note_on_one_line(self):
        code, j = webui._decide({"workspace": str(self.ws), "choice": "ready", "value": "后台任务\n等于空闲:真的"})
        self.assertEqual((code, j["ok"]), (200, True))
        self.assertEqual((self.run / "decision").read_text(), "ready:后台任务 等于空闲:真的\n")

    def test_once_and_relaunch_are_plain(self):
        for c in ("once", "relaunch"):
            self.assertEqual(webui._decide({"workspace": str(self.ws), "choice": c})[0], 200)
            self.assertEqual((self.run / "decision").read_text(), c + "\n")

    def test_the_page_renders_the_screen_and_the_remember_box(self):
        self.assertIn("pz.why==='not_ready'", webui.PAGE)
        self.assertIn("decide($('dc_rem').checked?'ready':'once',$('dc_note').value)", webui.PAGE)
        self.assertIn("decide('relaunch','')", webui.PAGE)


if __name__ == "__main__":
    unittest.main()

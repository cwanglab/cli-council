"""Regressions from the 2026-09-30 long real run, which stopped twice without finishing.

- validator (codex) wrote its report, kept working 9 more minutes, and the next readiness
  check gave up after 120 s and stopped the whole run: a busy CLI must be waited for.
- panel (kimi) had its prompt left in the input box (Enter swallowed) and the engine waited
  the full 2-hour turn timeout: a dispatch must be confirmed.
- the page never highlighted the running script step: the index came from a checkpoint
  written only after a turn ends (no highlight on step 1, then always one step behind).
- "needs you" did not say who or what.

Screens are sanitized copies of the real ones (tests/fixtures/*-2026-09-30.txt).
No tmux, no CLI: capture/send_key/clock are patched.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from council import engine, webui

FIX = Path(__file__).resolve().parent / "fixtures"
CODEX_IDLE = (FIX / "codex-idle-after-report-2026-09-30.txt").read_text()
CODEX_BUSY = CODEX_IDLE + "\n• Working (3m 10s • esc to interrupt)\n"
KIMI_LEFT = (FIX / "kimi-prompt-left-in-composer-2026-09-30.txt").read_text()
KIMI_BUSY = KIMI_LEFT.replace("follow it exactly, then stop.", "") + "\n🌒 thinking… esc to cancel\n"
POINTER = ("[cli-council r18/panel · task: 验证示例文件格式] Read the file "
           ".council/runs/20260101-000000-000000/rounds/18/panel.prompt.md and follow it exactly, then stop.")


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


def make_engine(cli: str):
    tmp = Path(tempfile.mkdtemp(prefix="cc-eng0930-"))
    import atexit, shutil
    atexit.register(shutil.rmtree, tmp, True)     # 此前从不清理:/tmp 里攒了 500 多个空工作区
    (tmp / "t.toml").write_text(
        'task = "t"\n[council]\nready_timeout = 30\nturn_timeout = 600\n'
        f'[[roles]]\nname = "r"\ncli = "{cli}"\n')
    council, _ = engine.load(tmp / "t.toml", workspace=tmp / "ws")
    eng = engine.Engine(council, "t", dry=False)
    eng.journal_events = []
    eng.journal = lambda **kw: eng.journal_events.append(kw)
    eng.status = lambda *a, **k: None
    eng.stop_requested = lambda: False
    eng._cli_limit_state = lambda role: ""
    eng._limit_confirmed = lambda role, ad: False
    eng._session_alive = lambda role: True
    # 2026-10-05 事故:ensure_ready 学会了重建消失的会话,这些测试只打了 capture 的桩,于是在**生产 socket**上
    # 真的建了 4 个 tmux 会话并敲进了 codex 启动命令。任何没有明确接管它的测试一碰到这里就必须炸。
    def _never(role, cmd):
        raise AssertionError("tests must not launch real tmux sessions — stub _launch_role_session explicitly")
    eng._launch_role_session = _never
    return eng, council.role("r")


def mock_pane(case, cli):
    """Keep older capture-based fixtures isolated when a guard also checks identity/exit status."""
    pane = engine.tmuxio.Pane(("900", "$0", "%1", "700", cli), cli, False)
    for name, func in (("pane_info", lambda *a, **k: pane),
                       ("capture_result", lambda *a, **k: engine.tmuxio.CaptureResult(
                           True, 0, engine.tmuxio.capture(*a, **k), engine._now()))):
        patcher = mock.patch.object(engine.tmuxio, name, func)
        patcher.start()
        case.addCleanup(patcher.stop)


class Patched(unittest.TestCase):
    def patch(self, target, name, value):
        p = mock.patch.object(target, name, value)
        p.start()
        self.addCleanup(p.stop)


class EnsureReadyWaitsForABusyCli(Patched):
    def setUp(self):
        self.clock = FakeClock()
        self.patch(engine, "_now", self.clock.now)
        self.patch(engine.time, "sleep", self.clock.sleep)
        self.patch(engine.ledger, "ensure_pane_log", lambda *a, **k: None)
        self.eng, self.role = make_engine("codex")

    def screens(self, busy_for):
        start = self.clock.t
        self.patch(engine.tmuxio, "capture",
                   lambda *a, **k: CODEX_BUSY if self.clock.t - start < busy_for else CODEX_IDLE)

    def test_still_working_after_its_report_is_waited_for(self):
        self.screens(busy_for=540)                     # 9 minutes, far beyond ready_timeout=30
        self.eng.ensure_ready(self.role)                # must not raise
        kinds = [e["kind"] for e in self.eng.journal_events]
        self.assertEqual(kinds.count("wait_busy"), 1)

    def asked(self):
        """2026-10-07: running out of patience no longer stops the run by itself — the engine pauses and asks
        (tests/test_fixes_20261007.py). Here the operator answers "stop", so the old timing bounds still hold."""
        calls = []

        def pause(why, reason, options, **extra):
            calls.append(why)
            return {"choice": "stop", "value": ""}
        self.eng._pause_for_decision = pause
        return calls

    def test_a_spinner_that_never_ends_is_bounded_by_turn_timeout(self):
        self.screens(busy_for=10 ** 9)
        calls = self.asked()
        with self.assertRaises(engine.Stop):
            self.eng.ensure_ready(self.role)
        self.assertLessEqual(self.clock.t - 1000.0, 600 + 30 + 10)
        self.assertEqual(calls, ["not_ready"])

    def test_not_busy_and_not_ready_asks_after_ready_timeout(self):
        self.patch(engine.tmuxio, "capture", lambda *a, **k: "")
        calls = self.asked()
        with self.assertRaises(engine.Stop):
            self.eng.ensure_ready(self.role)
        self.assertLess(self.clock.t - 1000.0, 40)
        self.assertEqual(calls, ["not_ready"])


class DispatchIsConfirmed(Patched):
    def setUp(self):
        mock_pane(self, "kimi")
        self.clock = FakeClock()
        self.patch(engine, "_now", self.clock.now)
        self.patch(engine.time, "sleep", self.clock.sleep)
        self.eng, self.role = make_engine("kimi")
        self.keys = []
        self.screen = KIMI_LEFT

        def send_key(session, key, *a, **k):
            self.keys.append(key)
            self.screen = KIMI_BUSY
        self.patch(engine.tmuxio, "send_key", send_key)
        self.patch(engine.tmuxio, "capture", lambda *a, **k: self.screen)

    def test_fixture_is_the_real_failure_shape(self):
        from council import adapters
        ad = adapters.get("kimi")
        self.assertFalse(ad.busy_re.search(KIMI_LEFT))
        self.assertTrue(ad.busy_re.search(KIMI_BUSY))
        self.assertIn(POINTER[:28], "\n".join(KIMI_LEFT.splitlines()[-8:]))

    def test_prompt_left_in_the_input_box_gets_another_enter(self):
        self.eng._confirm_submitted(self.role, POINTER, round=18)
        self.assertEqual(self.keys, ["Enter"])
        self.assertEqual([e["kind"] for e in self.eng.journal_events], ["resubmit"])

    def test_a_cli_that_started_working_is_left_alone(self):
        self.screen = KIMI_BUSY
        self.eng._confirm_submitted(self.role, POINTER, round=18)
        self.assertEqual(self.keys, [])

    def test_a_prompt_no_longer_in_the_input_box_is_left_alone(self):
        self.screen = CODEX_IDLE                        # not busy, pointer not on screen
        self.eng._confirm_submitted(self.role, POINTER, round=18)
        self.assertEqual(self.keys, [])

    def test_gives_up_after_three_extra_enters(self):
        self.patch(engine.tmuxio, "send_key", lambda *a, **k: self.keys.append("Enter"))
        self.eng._confirm_submitted(self.role, POINTER, round=18)
        self.assertEqual(self.keys, ["Enter"] * 3)


class CompletionNeedsThisTurnsEvidence(Patched):
    """16:20 and 19:09 resumes: a stale _decision.md and an echoed prompt line both ended a turn that had not finished."""

    NONCE = "CC-DONE-a0000006"
    REAL_AFTER = 100                                    # the true completion signal appears at t+100 s

    def setUp(self):
        self.clock = FakeClock()
        self.patch(engine, "_now", self.clock.now)
        self.patch(engine.time, "sleep", self.clock.sleep)
        self.patch(engine.tmuxio, "is_shell", lambda *a, **k: False)
        self.eng, self.role = make_engine("codex")
        self.role.event_log = ""
        self.report = Path(tempfile.mkdtemp(prefix="cc-done0930-")) / "report.md"
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(self.report.parent)]))
        self.eng._dispatched_wall = time.time()

    def screens(self, before: str, after: str):
        start = self.clock.t
        self.patch(engine.tmuxio, "capture",
                   lambda *a, **k: before if self.clock.t - start < self.REAL_AFTER else after)

    def wait(self):
        start = self.clock.t
        self.assertEqual(self.eng._await_completion(self.role, self.report, self.NONCE), "ok")
        return self.clock.t - start

    def test_idle_screen_is_really_idle(self):
        from council import adapters
        self.assertTrue(adapters.get("codex").is_ready(CODEX_IDLE))

    def test_a_report_left_by_an_earlier_attempt_is_not_this_turns_report(self):
        self.report.write_text("DECISION: NEXT\nROLE: validator\nBRIEFING:\n… VERDICT: CHANGES …\n")
        old = time.time() - 3 * 3600
        os.utime(self.report, (old, old))
        self.screens(CODEX_IDLE, CODEX_IDLE + f"\n  {self.NONCE}\n")
        self.assertGreaterEqual(self.wait(), self.REAL_AFTER)

    def test_a_report_written_after_dispatch_still_counts(self):
        self.report.write_text("STATUS: DONE\nVERDICT: APPROVE\n")
        self.screens(CODEX_IDLE, CODEX_IDLE)
        self.assertLess(self.wait(), 10)

    def test_the_token_quoted_inside_an_echoed_prompt_line_is_not_completion(self):
        echoed = CODEX_IDLE + f"\n    1106:   and its very LAST line must be exactly this token: {self.NONCE}\n"
        self.screens(echoed, echoed + f"\n• {self.NONCE}\n")
        self.assertGreaterEqual(self.wait(), self.REAL_AFTER)

    def test_the_token_printed_alone_is_completion(self):
        self.screens(CODEX_IDLE + f"\n  {self.NONCE}\n", CODEX_IDLE)
        self.assertLess(self.wait(), 10)


class StopMeansStoppedOnlyIfItStays(Patched):
    """A Stop event is only recorded: it never ends a turn (no more 90 s rule); stale Stops are ignored."""

    NONCE = "CC-DONE-a0000007"

    def setUp(self):
        mock_pane(self, "codex")
        self.clock = FakeClock()
        self.patch(engine, "_now", self.clock.now)
        self.patch(engine.time, "sleep", self.clock.sleep)
        self.patch(engine.tmuxio, "is_shell", lambda *a, **k: False)
        self.patch(engine.tmuxio, "dispatch_line", lambda *a, **k: None)
        self.eng, self.role = make_engine("codex")
        tmp = Path(tempfile.mkdtemp(prefix="cc-stop0930-"))
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(tmp)]))
        self.role.event_log = str(tmp / "events.jsonl")
        self.report = tmp / "report.md"
        self.sent_keys = []
        self.patch(engine.tmuxio, "send_key", lambda s, k: self.sent_keys.append((s, k)))
        self.plan = {}                                   # fake second → action, run from the screen poll

    def emit(self, name):
        with open(self.role.event_log, "a") as f:
            f.write(json.dumps({"t": time.time(), "payload": {"hook_event_name": name}}) + "\n")

    def run_turn(self):
        start = self.clock.t

        def capture(*a, **k):
            for at in sorted(self.plan):
                if self.clock.t - start >= at:
                    self.plan.pop(at)()
            return CODEX_BUSY if self.clock.t - start < 1 else CODEX_IDLE
        self.patch(engine.tmuxio, "capture", capture)
        self.assertTrue(self.eng._dispatch(self.role, "[cli-council r1/r] Read the file x and follow it"))
        status = self.eng._await_completion(self.role, self.report, self.NONCE)
        return status, self.clock.t - start

    def write_report(self):
        self.report.write_text(f"STATUS: DONE\nVERDICT: APPROVE\n{self.NONCE}\n")

    def test_stops_from_earlier_turns_are_not_this_turn(self):
        for _ in range(5):                               # history a resumed engine used to replay
            self.emit("Stop")
        self.plan = {150: self.write_report}             # the coordinator needs 150 s to decide
        status, took = self.run_turn()
        self.assertEqual(status, "ok")
        self.assertGreaterEqual(took, 150)

    def test_work_after_a_stop_cancels_it(self):
        self.plan = {10: lambda: self.emit("Stop"),      # main loop waits for background agents
                     60: lambda: self.emit("PreToolUse"),
                     300: self.write_report}
        self.assertEqual(self.run_turn()[0], "ok")

    def test_a_stop_never_ends_the_turn_by_itself(self):
        # Only the turn timeout ends this wait.
        self.plan = {10: lambda: self.emit("Stop"), 20: lambda: self.emit("Notification")}
        status, took = self.run_turn()
        self.assertEqual(status, "timeout")
        self.assertGreaterEqual(took, self.eng.c.turn_timeout)
        self.assertEqual(self.sent_keys, [(self.role.session, k) for k in engine.adapters.get("codex").interrupt_keys])
        self.assertNotIn("turn_no_report", [e["kind"] for e in self.eng.journal_events])

    def test_a_report_written_long_after_a_stop_is_taken(self):
        self.plan = {10: lambda: self.emit("Stop"), 400: self.write_report}
        status, took = self.run_turn()
        self.assertEqual(status, "ok")
        self.assertGreaterEqual(took, 400)


class ReportCountsOnlyOnceTheCliStopped(Patched):
    """The completion marker can appear while a role is still rewriting its report."""

    NONCE = "CC-DONE-a0000008"

    def setUp(self):
        self.clock = FakeClock()
        self.patch(engine, "_now", self.clock.now)
        self.patch(engine.time, "sleep", self.clock.sleep)
        self.patch(engine.tmuxio, "is_shell", lambda *a, **k: False)
        self.eng, self.role = make_engine("codex")
        self.role.event_log = ""
        tmp = Path(tempfile.mkdtemp(prefix="cc-rep0930-"))
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(tmp)]))
        self.report = tmp / "scout.report.md"
        self.eng._dispatched_wall = time.time()
        self.eng.c.turn_timeout = 3600                  # the real template's value since 2026-09-30
        self.keys = []
        self.patch(engine.tmuxio, "send_key", lambda s, k, *a, **kw: self.keys.append(k))

    def run_with(self, busy_until, edits, every=None):
        start = self.clock.t
        n = [0]

        def capture(*a, **k):
            for at in sorted(edits):
                if self.clock.t - start >= at:
                    self.report.write_text(edits.pop(at))
            if every and self.clock.t - start >= every * (n[0] + 1):   # keeps rewriting its report
                n[0] += 1
                self.report.write_text(f"draft {n[0]}\n{self.NONCE}\n")
            return CODEX_BUSY if self.clock.t - start < busy_until else CODEX_IDLE
        self.patch(engine.tmuxio, "capture", capture)
        self.assertEqual(self.eng._await_completion(self.role, self.report, self.NONCE), "ok")
        return self.clock.t - start

    def test_a_report_still_being_rewritten_is_not_handed_over(self):
        early = f"STATUS: DONE\n{self.NONCE}\n"
        final = f"- 所有8个网页抓取失败\nSTATUS: PARTIAL\n{self.NONCE}\n"
        took = self.run_with(busy_until=760, edits={0: early, 300: early + "…", 757: final})
        self.assertGreaterEqual(took, 757)
        self.assertEqual(self.report.read_text(), final)

    def test_a_finished_report_from_an_idle_cli_is_taken_at_once(self):
        self.assertLess(self.run_with(busy_until=0, edits={0: f"STATUS: DONE\n{self.NONCE}\n"}), 10)

    def test_a_stuck_busy_marker_does_not_waste_the_turn(self):
        took = self.run_with(busy_until=10 ** 9, edits={0: f"STATUS: DONE\n{self.NONCE}\n"})
        self.assertTrue(600 <= took <= 620, took)
        self.assertEqual(self.keys, [], "a finished CLI is not interrupted")

    def test_a_complete_report_is_kept_when_the_turn_times_out(self):
        self.eng.c.turn_timeout = 900                   # still busy and still editing at the deadline
        took = self.run_with(busy_until=10 ** 9, edits={}, every=100)
        self.assertTrue(900 <= took <= 960, took)
        self.assertEqual(self.keys, ["Escape"], "interrupted first: two CLIs must never run at once")
        self.assertEqual(self.eng.journal_events[-1]["kind"], "turn_timeout")
        self.assertTrue(self.eng.journal_events[-1]["kept_report"])


class OperatorCanNameTheNextRole(unittest.TestCase):
    """The coordinator twice ignored "the next dispatch must be scout"; an operator's next.md is obeyed."""

    def run_dry(self, directive: str | None):
        tmp = Path(tempfile.mkdtemp(prefix="cc-next0930-"))
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(tmp)]))
        repo = Path(__file__).resolve().parent.parent
        council, _ = engine.load(repo / "templates" / "selftest-coordinated.toml", workspace=tmp / "ws")
        eng = engine.Engine(council, council.task if hasattr(council, "task") else "t", dry=True)
        eng.status = lambda *a, **k: None
        eng.state_dir.mkdir(parents=True, exist_ok=True)
        if directive is not None:
            (eng.state_dir / "next.md").write_text(directive)
        eng.run()
        events = [json.loads(l) for l in (eng.state_dir / "journal.jsonl").read_text().splitlines()]
        dispatched = [e["role"] for e in events if e["kind"] == "dispatch"]
        return eng, events, dispatched

    def test_a_valid_directive_picks_the_next_role_once(self):
        eng, events, dispatched = self.run_dry("DECISION: NEXT\nROLE: beta\nBRIEFING:\n操作员:先由 beta 重做证据核查。\n")
        self.assertEqual(dispatched[0], "beta", "the operator's role goes first")
        self.assertEqual(dispatched[1:3], ["beta", "alpha"], "then the (scripted, step-indexed) coordinator decides again")
        self.assertEqual([e["kind"] for e in events].count("operator_directive"), 1, "used exactly once")
        self.assertIn({"kind": "operator_directive", "step": 1, "role": "beta", "ok": True},
                      [{k: v for k, v in e.items() if k != "t"} for e in events])
        self.assertFalse((eng.state_dir / "next.md").exists())
        self.assertTrue((eng.state_dir / "next.used-step1.md").exists(), "kept, not deleted")
        self.assertIn("ROLE: beta", (eng.rounds_dir / "1" / "_decision.md").read_text())

    def test_a_malformed_directive_is_kept_and_the_coordinator_decides(self):
        eng, events, dispatched = self.run_dry("ROLE: nobody\n")
        self.assertEqual(dispatched[0], "alpha")
        self.assertTrue((eng.state_dir / "next.used-step1.md").exists())
        self.assertIn(False, [e.get("ok") for e in events if e["kind"] == "operator_directive"])

    def test_an_operator_cannot_declare_convergence(self):
        eng, events, dispatched = self.run_dry("DECISION: CONVERGED\nFINAL:\nforced\n")
        self.assertEqual(dispatched[0], "alpha")

    def test_without_a_directive_nothing_changes(self):
        eng, events, dispatched = self.run_dry(None)
        self.assertEqual(dispatched[:3], ["alpha", "beta", "alpha"])
        self.assertNotIn("operator_directive", [e["kind"] for e in events])


class CodexRateLimitModelSwitchIsAnswered(unittest.TestCase):
    """2026-10-01: an unknown codex dialog stopped the run twice; it must be answered 'keep current model'."""

    SCREEN = (FIX / "codex-rate-limit-switch-2026-10-01.txt").read_text()

    def test_the_dialog_is_answered_keep_current_model(self):
        from council import adapters
        ad = adapters.get("codex")
        self.assertFalse(ad.is_ready(self.SCREEN), "precondition: the engine saw it as not ready")
        hit = ad.dismissable(self.SCREEN)
        self.assertIsNotNone(hit)
        self.assertEqual(hit[1], ("2", "Enter"), "option 2 = keep current model; never 1 (downgrade) or 3 (global config)")

    def test_an_answered_dialog_in_the_scrollback_is_left_alone(self):
        from council import adapters
        self.assertIsNone(adapters.get("codex").dismissable(self.SCREEN + "\n" + CODEX_IDLE))

    def test_the_idle_screen_is_not_mistaken_for_it(self):
        from council import adapters
        self.assertIsNone(adapters.get("codex").dismissable(CODEX_IDLE))


class ProgressKnowsTheScriptStep(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp(prefix="cc-prog0930-"))
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(tmp)]))
        self.ws = tmp / "ws"
        self.run = self.ws / ".council" / "runs" / "20260930-000000-aaaaaa"
        self.run.mkdir(parents=True)
        p = mock.patch.object(webui, "_lock_run_id", return_value=self.run.name)
        p.start()
        self.addCleanup(p.stop)

    def journal(self, *events, fi_checkpoint=None):
        t = time.time()
        (self.run / "journal.jsonl").write_text("".join(json.dumps({**e, "t": t}) + "\n" for e in events))
        if fi_checkpoint is not None:
            (self.run / "state.json").write_text(json.dumps({"step": 1, "fi": fi_checkpoint, "template": "x.toml"}))

    def test_first_step_is_known_before_any_checkpoint(self):
        self.journal({"kind": "dispatch", "role": "scout", "round": 1, "fi": 0})
        p = webui._progress(self.ws)
        self.assertEqual((p["role"], p["flow_index"]), ("scout", 0))

    def test_running_step_is_not_the_previous_one(self):
        # the checkpoint written after turn 5 says fi=5; turn 6 (index 5) is running
        self.journal({"kind": "dispatch", "role": "a", "round": 5, "fi": 4},
                     {"kind": "turn_done", "role": "a", "round": 5, "status": "ok"},
                     {"kind": "dispatch", "role": "b", "round": 6, "fi": 5}, fi_checkpoint=5)
        self.assertEqual(webui._progress(self.ws)["flow_index"], 5)

    def test_coordinator_deciding_is_shown_and_is_outside_the_script(self):
        self.journal({"kind": "dispatch", "role": "a", "round": 18, "fi": 17},
                     {"kind": "turn_done", "role": "a", "round": 18, "status": "ok"},
                     {"kind": "decision_dispatch", "step": 19})
        p = webui._progress(self.ws)
        self.assertEqual((p["role"], p["flow_index"]), ("_coordinator", -1))

    def test_a_repair_turn_after_the_script_highlights_no_card(self):
        # the live run's journal: no fi anywhere, script finished (checkpoint fi=18), coordinator sent lead
        self.journal({"kind": "dispatch", "role": "panel", "round": 18},
                     {"kind": "turn_done", "role": "panel", "round": 18, "status": "timeout"},
                     {"kind": "decision_dispatch", "step": 21},
                     {"kind": "cli_event", "role": "_coordinator", "event": "Stop"},
                     {"kind": "decision", "step": 21, "status": "ok"},
                     {"kind": "dispatch", "role": "lead", "round": 21}, fi_checkpoint=18)
        p = webui._progress(self.ws)
        self.assertEqual((p["role"], p["flow_index"]), ("lead", -1))
        self.assertNotIn("cli_stopped", p, "the coordinator's Stop is not the lead's")

    def test_old_journals_without_indexes_fall_back_to_the_checkpoint(self):
        self.journal({"kind": "dispatch", "role": "a", "round": 4}, fi_checkpoint=4)
        self.assertEqual(webui._progress(self.ws)["flow_index"], 3)


class DispatchRecordsTheScriptIndex(unittest.TestCase):
    def test_dry_run_journals_each_step_with_its_index(self):
        tmp = Path(tempfile.mkdtemp(prefix="cc-dry0930-"))
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(tmp)]))
        repo = Path(__file__).resolve().parent.parent
        r = subprocess.run([sys.executable, "-m", "council", "run", str(repo / "templates" / "selftest-flow.toml"),
                            "--dry", "--yes", "--workspace", str(tmp)], cwd=repo, capture_output=True, text=True,
                           timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout[-800:] + r.stderr[-800:])
        journal = next(tmp.glob(".council/runs/*/journal.jsonl")).read_text().splitlines()
        fis = [json.loads(l).get("fi") for l in journal if json.loads(l).get("kind") == "dispatch"]
        import tomllib
        n = len(tomllib.loads((repo / "templates" / "selftest-flow.toml").read_text()).get("flow", []))
        self.assertEqual(fis[:n], list(range(n)))


class NeedsYouSaysWhoAndWhat(Patched):
    class FakeAdapter:
        import re as _re
        busy_re = _re.compile("BUSY")
        waiting_re = _re.compile(r"Do you trust|Press enter to continue")

        def __init__(self, dismiss):
            self._dismiss = dismiss

        def dismissable(self, scr):
            return ("codex trust 弹窗", ("Enter",)) if self._dismiss else None

        def is_waiting_human(self, scr):
            return bool(self.waiting_re.search(scr))

        def is_ready(self, scr):
            return False

    def setUp(self):
        self.role = SimpleNamespace(session="cctest_needs_" + str(time.time()), cli="x", event_log="")
        self.addCleanup(webui._AGENT_STATE.pop, self.role.session, None)
        self.patch(webui.tmuxio, "session_exists", lambda *a, **k: True)
        self.patch(webui.tmuxio, "capture", lambda *a, **k: "output\n  Do you trust the files in this folder?\n> 1. Yes\n")

    def test_a_real_prompt_is_named_with_its_line(self):
        self.patch(webui.adapters, "get", lambda cli: self.FakeAdapter(dismiss=False))
        st = webui._agent_state(self.role)
        self.assertEqual(st["state"], "waiting")
        self.assertIn("Do you trust", st["last"])

    def test_a_startup_prompt_the_engine_clears_itself_is_not_needs_you(self):
        self.patch(webui.adapters, "get", lambda cli: self.FakeAdapter(dismiss=True))
        st = webui._agent_state(self.role)
        self.assertEqual(st["state"], "working")
        self.assertIn("自动处理启动提示", st["tool"])


if __name__ == "__main__":
    unittest.main()

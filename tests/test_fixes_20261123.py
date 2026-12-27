"""2026-11-23 — flow entries can run at the same time (parallel groups).

Contract (council/engine.py: Council.flow_parallel / flow_group, _parallel_clash, flow_parallel_error,
_begin_turn / _finish_turn, _run_group, _run_group_live; council/webui.py: template round trip, _progress):
- off unless a flow entry says `parallel = true`; such an entry joins the group of the entry before it;
- a group never holds the same role twice (one terminal does one thing at a time): refused when the template is
  loaded and when the page saves it. Roles of one vendor may share a group, like a person with several terminals;
- the coordinator writes every briefing before any member is dispatched and does not judge screens while a group
  is live; dispatches still go out one at a time with pace() between them; only the waiting is concurrent;
- every member keeps its own step number; a finished member is recorded and checkpointed at once (by its own
  thread) and is not redone on resume; one member's stop stops the others and its reason reaches the caller;
- members are blind to each other: no member's prompt or briefing carries another member's report, and the
  shared notes get the group's reports only when the whole group is done;
- a template without the flag never enters the group code;
- the page keeps the flag when it saves, and progress lists every role that is working.
No tmux, no CLI: ensure_ready, _dispatch, _await_completion, pace, notify and the briefing are stubbed.
"""
import json
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from council import engine, webui
from tests.test_fixes_20260930 import CODEX_IDLE, FakeClock, Patched, make_engine as make_bare_engine
from tests import test_fixes_20261009 as t1009

ROLES = {"ex1": ("claude", "fable", "max"), "ex2": ("codex", "gpt-6-astra", "ultra"),
         "ex3": ("agy", "gemini-4-argon-high", "high")}
ECHO = {"a": ("echo", "", ""), "b": ("echo", "", ""), "c": ("echo", "", "")}
COORD = '[coordinator]\nenabled = true\ncli = "claude"\nmodel = "fable"\neffort = "max"\nbriefing_each_step = true\n'
TOGETHER = [("ex1", False), ("ex2", True), ("ex3", True)]


def _tmp(case: unittest.TestCase) -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="cc-par1123-"))
    case.addCleanup(lambda: subprocess.run(["rm", "-rf", str(tmp)]))
    return tmp


def template(roles: dict, flow: list, coordinator: str = "", council: str = "") -> str:
    out = 'task = "t"\n[council]\nconverge_guard = false\ngap_seconds = 0\n' + council + coordinator
    for n, (c, m, e) in roles.items():
        out += f'[[roles]]\nname = "{n}"\ncli = "{c}"\n' + (f'model = "{m}"\neffort = "{e}"\n' if m else "")
    for i, (r, par) in enumerate(flow):
        out += f'[[flow]]\nrole = "{r}"\n' + ("parallel = true\n" if par else "") + f'prompt = "P{i + 1}"\n'
    return out


def load(case: unittest.TestCase, text: str):
    tmp = _tmp(case)
    (tmp / "t.toml").write_text(text)
    return engine.load(tmp / "t.toml", workspace=tmp / "ws")[0]


def make_engine(case: unittest.TestCase, roles: dict = ROLES, flow: list = TOGETHER, coordinator: str = COORD):
    """A real engine on a temp workspace with a real journal file (resume reads it); nothing reaches tmux.
    eng.order records briefings, paces and dispatches in the order they happen."""
    p = mock.patch.object(engine, "_notify", lambda *a, **k: None)
    p.start()
    case.addCleanup(p.stop)
    eng = engine.Engine(load(case, template(roles, flow, coordinator)), "t", dry=False)
    eng.c.workspace.mkdir(parents=True, exist_ok=True)
    eng.state_dir.mkdir(parents=True, exist_ok=True)
    eng.status = lambda *a, **k: None
    eng.journal_events, eng.order, eng.checkpoints, eng.ceilings = [], [], [], []
    write = eng.journal

    def journal(**kw):
        eng.journal_events.append(dict(kw))
        write(**kw)
    eng.journal = journal
    eng.save_checkpoint = lambda **kw: eng.checkpoints.append(kw)
    eng._check_ceiling = lambda need=1: eng.ceilings.append(need)
    eng.pace = lambda: eng.order.append("pace")
    eng.ensure_ready = lambda role, **k: None

    def never(role, cmd):
        raise AssertionError("tests must not launch real tmux sessions")
    eng._launch_role_session = never

    def dispatch(role, pointer, **ev):
        eng.order.append(f"dispatch {role.name}")
        return True
    eng._dispatch = dispatch

    def briefing(step, role, prompt, k, total):
        eng.order.append(f"brief {step}")
        d = eng.rounds_dir / str(step)
        d.mkdir(parents=True, exist_ok=True)
        (d / "_briefing.md").write_text(f"B{step}")
        eng.journal(kind="briefing", step=step, status="ok")
        return f"B{step}"
    eng.compose_step_briefing = briefing
    return eng


def finishing(eng, before=None):
    """A stand-in for _await_completion: run `before(role)`, then hand in the report."""
    def wait(role, report_file, nonce, pointer=""):
        if before:
            before(role)
        report_file.write_text(f"{role.name} report\nVERDICT: APPROVE\n{nonce}\n")
        return "ok"
    return wait


def until_stopped(eng):
    for _ in range(1000):
        if eng.stop_requested():
            raise engine.Stop("user stop")
        time.sleep(0.01)
    raise AssertionError("the stop never reached this member")


def kinds(eng, kind: str) -> list:
    return [e for e in eng.journal_events if e["kind"] == kind]


class TheTemplateMarksWhoRunsTogether(unittest.TestCase):
    def test_a_flagged_entry_joins_the_entry_before_it(self):
        c = load(self, template(ROLES, TOGETHER + [("ex1", False), ("ex2", True), ("ex3", False)]))
        self.assertEqual(c.flow_parallel, [False, True, True, False, True, False])
        self.assertEqual([c.flow_group(i) for i in (0, 3, 5)], [[0, 1, 2], [3, 4], [5]])

    def test_without_the_flag_every_entry_runs_alone(self):
        c = load(self, template(ROLES, [("ex1", False), ("ex2", False), ("ex3", False)]))
        self.assertEqual([c.flow_group(i) for i in range(3)], [[0], [1], [2]])

    def test_the_first_entry_has_nothing_to_join(self):
        with self.assertRaisesRegex(ValueError, "第 1 条"):
            load(self, template(ROLES, [("ex1", True), ("ex2", False)]))

    def test_one_role_cannot_do_two_things_at_once(self):
        with self.assertRaisesRegex(ValueError, "出现了两次"):
            load(self, template(ROLES, [("ex1", False), ("ex2", True), ("ex1", True)]))

    def test_two_roles_of_one_vendor_may_work_together(self):
        two_claudes = {"ex1": ROLES["ex1"], "lead": ("claude", "claude-opus-5-5", "max")}
        c = load(self, template(two_claudes, [("ex1", False), ("lead", True)]))
        self.assertEqual(c.flow_group(0), [0, 1])
        self.assertEqual(engine._parallel_clash([("x", "gemini"), ("y", "agy"), ("z", "gemini")]), "")

    def test_the_same_vendor_in_different_groups_is_fine(self):
        two_claudes = {"ex1": ROLES["ex1"], "ex2": ROLES["ex2"], "lead": ("claude", "claude-opus-5-5", "max")}
        c = load(self, template(two_claudes, [("ex1", False), ("ex2", True), ("lead", False), ("ex2", True)]))
        self.assertEqual([c.flow_group(0), c.flow_group(2)], [[0, 1], [2, 3]])

    def test_echo_roles_group_like_any_other(self):
        c = load(self, template(ECHO, [("a", False), ("b", True), ("c", True)]))
        self.assertEqual(c.flow_group(0), [0, 1, 2])


class AGroupWorksAtTheSameTime(unittest.TestCase):
    def test_briefings_first_then_one_dispatch_at_a_time_then_everyone_waits_together(self):
        eng = make_engine(self)
        together = threading.Barrier(3, timeout=10)       # only passes when all three are waiting at once
        live = []

        def before(role):
            live.append(set(eng._group_live))
            together.wait()
        eng._await_completion = finishing(eng, before)
        results = eng._run_group(0, [0, 1, 2], 0, 0, None, 0)
        self.assertEqual(eng.order, ["brief 1", "pace", "brief 2", "pace", "brief 3", "pace",
                                     "dispatch ex1", "pace", "dispatch ex2", "pace", "dispatch ex3"])
        self.assertEqual([(r["role"], r["round"], r["status"]) for r in results],
                         [("ex1", 1, "ok"), ("ex2", 2, "ok"), ("ex3", 3, "ok")])
        self.assertTrue(all("report\nVERDICT: APPROVE" in r["report"] for r in results))
        self.assertEqual(live, [{"ex1", "ex2", "ex3"}] * 3)
        self.assertEqual((eng._group_live, eng._group_abort), (frozenset(), ""))
        self.assertEqual(eng.turns_done, 6)                # three briefings + three turns
        self.assertEqual(eng.ceilings, [6], "the whole group is asked for before it starts")
        self.assertEqual([(e["role"], e["round"], e["fi"]) for e in kinds(eng, "dispatch")],
                         [("ex1", 1, 0), ("ex2", 2, 1), ("ex3", 3, 2)])
        self.assertEqual(sorted(e["role"] for e in kinds(eng, "turn_done")), ["ex1", "ex2", "ex3"])
        self.assertEqual(kinds(eng, "group_start")[0]["roles"], ["ex1", "ex2", "ex3"])
        self.assertEqual(kinds(eng, "group_done")[0]["status"], {"ex1": "ok", "ex2": "ok", "ex3": "ok"})
        notes = eng.product_notes.read_text()
        self.assertTrue(all(f"round {n} · ex{n} [ok]" in notes for n in (1, 2, 3)))

    def test_the_run_moves_on_only_after_the_whole_group(self):
        eng = make_engine(self, coordinator="")
        eng._await_completion = finishing(eng)
        eng._gate_satisfied = lambda last: (True, "")
        self.assertEqual(eng._run_directed(), "converged")
        self.assertEqual(eng.ceilings, [3])
        last = eng.checkpoints[-1]
        self.assertEqual((last["mode"], last["step"], last["fi"], last["last_role"]), ("flow", 3, 3, "ex3"))
        self.assertTrue(all(c["mode"] == "flow-group" and (c["step"], c["fi"]) == (0, 0) for c in eng.checkpoints[:-1]))
        self.assertEqual(len(eng.checkpoints), 5)          # group start, one per member, then the group as a whole

    def test_the_coordinator_judges_no_screen_while_a_group_is_live(self):
        eng = make_engine(self)
        role = eng.c.role("ex2")

        def looked(*a, **k):
            raise AssertionError("looked at the screen")
        with mock.patch.object(engine.tmuxio, "capture", looked):
            eng._group_live = frozenset({"ex1", "ex2"})
            self.assertEqual(eng._judge_screen(role), "")
            eng._group_live = frozenset()
            with self.assertRaisesRegex(AssertionError, "looked at the screen"):   # outside a group it does look
                eng._judge_screen(role)


class StoppingAndResumingAGroup(unittest.TestCase):
    def test_one_members_stop_stops_the_rest_and_a_finished_member_is_not_redone(self):
        eng = make_engine(self)

        def first(role, report_file, nonce, pointer=""):
            if role.name == "ex1":
                return finishing(eng)(role, report_file, nonce, pointer)
            if role.name == "ex2":                         # hits its limit after ex1 has handed in; the user picks stop
                for _ in range(1000):
                    if any(e["role"] == "ex1" for e in kinds(eng, "turn_done")):
                        raise engine.Stop("user stop (rate limit)")
                    time.sleep(0.01)
            until_stopped(eng)
        eng._await_completion = first
        with self.assertRaises(engine.Stop) as cm:
            eng._run_group(0, [0, 1, 2], 0, 0, None, 0)
        self.assertEqual(str(cm.exception), "user stop (rate limit)")
        self.assertEqual((eng._group_live, eng._group_abort), (frozenset(), ""))
        self.assertFalse(eng.stop_requested(), "the group's stop flag must not outlive the group")
        self.assertEqual([e["role"] for e in kinds(eng, "turn_done")], ["ex1"])
        self.assertEqual(eng.checkpoints[-1]["mode"], "flow-group")
        self.assertEqual((eng.checkpoints[-1]["step"], eng.checkpoints[-1]["fi"]), (0, 0))

        eng.order.clear()
        eng.ceilings.clear()
        eng._await_completion = finishing(eng)
        results = eng._run_group(0, [0, 1, 2], 0, 0, None, 0)
        self.assertEqual(eng.order, ["dispatch ex2", "pace", "dispatch ex3"], "ex1 and the three briefings are kept")
        self.assertEqual(eng.ceilings, [2])
        self.assertEqual(kinds(eng, "group_start")[-1]["settled"], [1])
        self.assertEqual([(r["role"], r["round"], r["status"]) for r in results],
                         [("ex1", 1, "ok"), ("ex2", 2, "ok"), ("ex3", 3, "ok")])
        self.assertIn("ex1 report", results[0]["report"])

    def test_a_stop_between_two_dispatches_keeps_its_own_reason(self):
        eng = make_engine(self, coordinator="")
        eng._await_completion = lambda role, *a, **k: until_stopped(eng)

        def pace():
            raise engine.Stop("user stop")
        eng.pace = pace
        with self.assertRaises(engine.Stop) as cm:
            eng._run_group(0, [0, 1, 2], 0, 0, None, 0)
        self.assertEqual(str(cm.exception), "user stop")
        self.assertEqual(eng.order, ["dispatch ex1"])
        self.assertEqual((eng._group_live, eng._group_abort), (frozenset(), ""))

    def test_an_unexpected_error_in_one_member_reaches_the_caller(self):
        eng = make_engine(self, coordinator="")

        def wait(role, *a, **k):
            if role.name == "ex2":
                raise RuntimeError("boom")
            until_stopped(eng)
        eng._await_completion = wait
        with self.assertRaisesRegex(RuntimeError, "boom"):
            eng._run_group(0, [0, 1, 2], 0, 0, None, 0)
        self.assertEqual((eng._group_live, eng._group_abort), (frozenset(), ""))

    def test_a_refused_dispatch_is_a_dead_turn_and_the_others_still_run(self):
        eng = make_engine(self, coordinator="")
        eng._dispatch = lambda role, pointer, **ev: role.name != "ex2"
        eng._await_completion = finishing(eng)
        results = eng._run_group(0, [0, 1, 2], 0, 0, None, 0)
        self.assertEqual([r["status"] for r in results], ["ok", "dead", "ok"])


class OutsideALiveGroup(unittest.TestCase):
    def test_a_template_without_the_flag_never_enters_the_group_code(self):
        eng = make_engine(self, flow=[("ex1", False), ("ex2", False), ("ex3", False)], coordinator="")
        seen = []

        def run_turn(role, rnd, addendum="", step_default="", flow_index=None):
            seen.append((role.name, rnd, flow_index))
            return {"role": role.name, "round": rnd, "status": "ok", "report": "VERDICT: APPROVE"}
        eng.run_turn = run_turn

        def group(*a, **k):
            raise AssertionError("no group in this template")
        eng._run_group = group
        eng._gate_satisfied = lambda last: (True, "")
        self.assertEqual(eng._run_directed(), "converged")
        self.assertEqual(seen, [("ex1", 1, 0), ("ex2", 2, 1), ("ex3", 3, 2)])
        self.assertEqual([(c["mode"], c["step"], c["fi"]) for c in eng.checkpoints],
                         [("flow", 1, 1), ("flow", 2, 2), ("flow", 3, 3)])
        self.assertEqual(kinds(eng, "group_start"), [])

    def test_a_dry_run_rehearses_the_group_without_threads(self):
        tmp = _tmp(self)
        (tmp / "par.toml").write_text(template(ECHO, [("a", False), ("b", True), ("c", True)]))
        repo = Path(__file__).resolve().parent.parent
        r = subprocess.run([sys.executable, "-m", "council", "run", str(tmp / "par.toml"), "--dry", "--yes",
                            "--workspace", str(tmp / "ws")], cwd=repo, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout[-800:] + r.stderr[-800:])
        events = [json.loads(l) for l in next((tmp / "ws").glob(".council/runs/*/journal.jsonl")).read_text().splitlines()]
        self.assertEqual([e.get("fi") for e in events if e["kind"] == "dispatch"][:3], [0, 1, 2])
        self.assertEqual([e["roles"] for e in events if e["kind"] == "group_start"][0], ["a", "b", "c"])
        self.assertTrue(any(e["kind"] == "converged" for e in events))


class WhatTheReviewOfTheGroupCodeFound(unittest.TestCase):
    """2026-11-23, independent read of the diff: a member could be shown another member's report; a finished
    member was recorded late; briefing turns were not checkpointed. (Its vendor findings went away with the
    vendor rule itself.)"""

    def test_a_member_may_fall_back_to_another_members_vendor(self):
        eng = make_engine(self, coordinator="")
        launched = []
        eng._launch_role_session = lambda role, cmd: launched.append((role.name, cmd)) or True
        role = eng.c.role("ex2")
        role.fallback = ["claude:fable:max", "agy:gemini-4-argon-high:high"]
        eng._group_live = frozenset({"ex1", "ex2"})        # ex1 (claude) is working right now
        self.assertTrue(eng._switch_role(role))
        self.assertEqual((role.cli, role.model), ("claude", "fable"))
        self.assertEqual([n for n, _ in launched], ["ex2"])

    def test_a_member_is_never_shown_another_members_report(self):
        eng = make_engine(self, coordinator="")

        def first(role, report_file, nonce, pointer=""):
            if role.name == "ex1":
                return finishing(eng)(role, report_file, nonce, pointer)
            until_stopped(eng) if role.name == "ex3" else None
            for _ in range(1000):
                if kinds(eng, "turn_done"):
                    raise engine.Stop("user stop")
                time.sleep(0.01)
        eng._await_completion = first
        with self.assertRaises(engine.Stop):
            eng._run_group(0, [0, 1, 2], 0, 0, None, 0)
        eng._await_completion = finishing(eng)              # resumed: ex1's report is on disk, ex2 and ex3 go again
        eng._run_group(0, [0, 1, 2], 0, 0, None, 0)
        for step, name in ((2, "ex2"), (3, "ex3")):
            prompt = (eng.rounds_dir / str(step) / f"{name}.prompt.md").read_text()
            self.assertNotIn("ex1 report", prompt, f"{name} was shown ex1's report")
            self.assertNotIn("ex2 report", prompt)
        self.assertEqual(eng._group_span, (0, 0))
        after = eng._shared_context(eng.c.role("ex1"), 4)   # the step after the group sees all three
        self.assertTrue(all(f"ex{n} report" in after for n in (1, 2, 3)))
        self.assertNotIn("ex1 report", _coordinator_view(eng, 2, during=(1, 3)))
        self.assertIn("ex1 report", _coordinator_view(eng, 4, during=(0, 0)))

    def test_the_shared_notes_get_a_groups_reports_only_when_the_whole_group_is_done(self):
        eng = make_engine(self, coordinator="")
        peeked = []

        def wait(role, report_file, nonce, pointer=""):
            if role.name != "ex1":                         # ex2 and ex3 are still working when ex1 hands in
                for _ in range(1000):
                    if any(e["role"] == "ex1" for e in kinds(eng, "turn_done")):
                        break
                    time.sleep(0.01)
                peeked.append(eng.product_notes.read_text() if eng.product_notes.exists() else "")
            return finishing(eng)(role, report_file, nonce, pointer)
        eng._await_completion = wait
        eng._run_group(0, [0, 1, 2], 0, 0, None, 0)
        self.assertEqual(len(peeked), 2)
        self.assertTrue(all("ex1 report" not in p for p in peeked), "a member still working could read ex1's report")
        notes = eng.product_notes.read_text()
        self.assertEqual(sorted(notes.index(f"ex{n} report") for n in (1, 2, 3)),
                         [notes.index(f"ex{n} report") for n in (1, 2, 3)], "in flow order")
        self.assertEqual(notes.count("report\nVERDICT"), 3)

    def test_a_finished_member_is_recorded_while_a_later_member_is_still_being_readied(self):
        eng = make_engine(self, coordinator="")
        calls, seen = [], {}

        def ready(role, **k):
            calls.append(role.name)
            if role.name == "ex3" and calls.count("ex3") == 2:   # the check right before ex3's own dispatch
                for _ in range(300):
                    if any(e["role"] == "ex1" for e in kinds(eng, "turn_done")):
                        break
                    time.sleep(0.01)
                seen["turn_done"] = [e["role"] for e in kinds(eng, "turn_done")]
                seen["checkpoints"] = len(eng.checkpoints)
                seen["live"] = True
        eng.ensure_ready = ready

        def wait(role, report_file, nonce, pointer=""):
            if role.name == "ex2":
                for _ in range(1000):
                    if "live" in seen:
                        break
                    time.sleep(0.01)
            return finishing(eng)(role, report_file, nonce, pointer)
        eng._await_completion = wait
        eng._run_group(0, [0, 1, 2], 0, 0, None, 0)
        self.assertEqual(seen["turn_done"], ["ex1"], "ex1 handed in but nothing recorded it")
        self.assertEqual(seen["checkpoints"], 2, "group start + ex1")

    def test_briefing_turns_are_checkpointed_as_they_are_written(self):
        eng = make_engine(self)
        saved = []
        eng.save_checkpoint = lambda **kw: saved.append((kw["mode"], eng.turns_done))

        def pace():
            if eng.turns_done == 2:
                raise engine.Stop("user stop")
        eng.pace = pace
        with self.assertRaises(engine.Stop):
            eng._run_group(0, [0, 1, 2], 0, 0, None, 0)
        self.assertEqual(saved, [("flow-group", 1), ("flow-group", 2)])


def _coordinator_view(eng, step: int, during: tuple) -> str:
    eng._group_span = during
    try:
        return eng._reports_so_far(step)
    finally:
        eng._group_span = (0, 0)


class TwoMembersAskingAtOnce(unittest.TestCase):
    def test_the_second_question_waits_for_the_first_answer(self):
        eng = make_engine(self, coordinator="")
        log = []

        def ask(why, reason, options, **extra):
            log.append(f"in {why}")
            time.sleep(0.3)
            log.append(f"out {why}")
            return {"choice": options[0], "value": ""}
        eng._pause_locked = ask
        ts = [threading.Thread(target=eng._pause_for_decision, args=(w, "r", ["wait"])) for w in ("one", "two")]
        for t in ts:
            t.start()
        for t in ts:
            t.join(timeout=10)
        self.assertEqual(len(log), 4)
        self.assertEqual([x.split()[0] for x in log], ["in", "out", "in", "out"])
        self.assertEqual(log[0].split()[1], log[1].split()[1])


class AMembersReportIsJudgedByItsOwnDispatch(Patched):
    """Another member dispatched later moves the engine-wide dispatch time; a member's report written in
    between is still this turn's report."""

    NONCE = "CC-DONE-11231123"

    def setUp(self):
        from tests.test_fixes_20260930 import mock_pane
        mock_pane(self, "codex")
        self.clock = FakeClock()
        self.patch(engine, "_now", self.clock.now)
        self.patch(engine.time, "sleep", self.clock.sleep)
        self.patch(engine.tmuxio, "is_shell", lambda *a, **k: False)
        self.eng, self.role = make_bare_engine("codex")
        self.role.event_log = ""
        self.report = _tmp(self) / "report.md"
        now = time.time()
        self.eng._dispatched_at = {"r": now}
        self.eng._dispatched_wall = now + 3600              # the later member's dispatch
        self.report.write_text("STATUS: DONE\nVERDICT: APPROVE\n")
        self.patch(engine.tmuxio, "capture",
                   lambda *a, **k: CODEX_IDLE if self.clock.t < 1100 else CODEX_IDLE + f"\n  {self.NONCE}\n")

    def wait(self):
        start = self.clock.t
        self.assertEqual(self.eng._await_completion(self.role, self.report, self.NONCE), "ok")
        return self.clock.t - start

    def test_inside_a_group_the_members_own_dispatch_time_counts(self):
        self.eng._group_live = frozenset({"r"})
        self.assertLess(self.wait(), 10)

    def test_outside_a_group_the_single_dispatch_time_counts_as_before(self):
        self.assertGreaterEqual(self.wait(), 100)

    def test_every_dispatch_records_its_own_time(self):
        self.patch(engine.tmuxio, "capture", lambda *a, **k: "")
        self.patch(engine.tmuxio, "dispatch_line", lambda *a, **k: None)
        self.eng._confirm_submitted = lambda *a, **k: None
        self.eng._dispatched_at = {}
        self.assertTrue(self.eng._dispatch(self.role, "p"))
        self.assertEqual(self.eng._dispatched_at, {"r": self.eng._dispatched_wall})


class ThePageKeepsTheFlag(unittest.TestCase):
    def setUp(self):
        self.tmp = _tmp(self)
        (self.tmp / "templates").mkdir()
        (self.tmp / "templates" / "t.toml").write_text(template(ROLES, TOGETHER + [("ex1", False)], COORD))
        p = mock.patch.object(webui, "ROOT", self.tmp)
        p.start()
        self.addCleanup(p.stop)
        self.d = webui._template_json("t.toml")

    def test_the_flag_survives_load_and_save(self):
        self.assertEqual([f["parallel"] for f in self.d["flow"]], [False, True, True, False])
        self.assertIsNone(webui._validate_template_data(self.d))
        saved = tomllib.loads(webui._serialize_template(self.d))
        self.assertEqual([f.get("parallel") for f in saved["flow"]], [None, True, True, None])
        self.assertEqual([f["prompt"] for f in saved["flow"]], ["P1", "P2", "P3", "P4"])
        (self.tmp / "templates" / "t.toml").write_text(webui._serialize_template(self.d))
        c, _ = engine.load(self.tmp / "templates" / "t.toml", workspace=self.tmp / "ws")
        self.assertEqual(c.flow_group(0), [0, 1, 2])

    def test_saving_refuses_what_loading_would_refuse(self):
        self.d["flow"][0]["parallel"] = True
        self.assertIn("第 1 条", webui._validate_template_data(self.d))
        self.d["flow"][0]["parallel"] = False
        self.d["flow"][3]["parallel"] = True                # ex1 twice in the group 1–4
        self.assertIn("出现了两次", webui._validate_template_data(self.d))
        self.d["flow"][3]["parallel"] = False
        self.d["roles"][1]["cli"] = "claude"                # ex2 on ex1's vendor: allowed
        self.assertFalse(webui._validate_template_data(self.d))


class ProgressShowsEveryoneWhoIsWorking(unittest.TestCase):
    def setUp(self):
        tmp = _tmp(self)
        self.ws = tmp / "ws"
        self.run = self.ws / ".council" / "runs" / "20261123-000000-aaaaaa"
        self.run.mkdir(parents=True)
        p = mock.patch.object(webui, "_lock_run_id", return_value=self.run.name)
        p.start()
        self.addCleanup(p.stop)
        (self.run / "state.json").write_text(json.dumps({"step": 0, "fi": 0, "template": "x.toml", "mode": "flow-group"}))
        self.t0 = time.time() - 600
        self.events = [{"kind": "group_start", "steps": [1, 2, 3], "roles": ["ex1", "ex2", "ex3"], "fis": [0, 1, 2]}]
        for i, name in enumerate(["ex1", "ex2", "ex3"]):
            self.add({"kind": "dispatch", "role": name, "round": i + 1, "fi": i})

    def add(self, *events):
        self.events += events
        (self.run / "journal.jsonl").write_text(
            "".join(json.dumps({**e, "t": self.t0 + 10 * i}) + "\n" for i, e in enumerate(self.events)))
        return webui._progress(self.ws)

    def test_all_three_are_listed_in_dispatch_order(self):
        p = webui._progress(self.ws)
        self.assertEqual([(x["role"], x["flow_index"], x["step"]) for x in p["running"]],
                         [("ex1", 0, 1), ("ex2", 1, 2), ("ex3", 2, 3)])
        self.assertEqual((p["role"], p["flow_index"], p["step"], p["state"]), ("ex3", 2, 3, "running"))
        self.assertTrue(all(x["elapsed"] > 500 for x in p["running"]))

    def test_when_one_hands_in_the_others_stay(self):
        p = self.add({"kind": "turn_done", "role": "ex3", "round": 3, "status": "ok"})
        self.assertEqual([x["role"] for x in p["running"]], ["ex1", "ex2"])
        self.assertEqual((p["role"], p["flow_index"], p["step"]), ("ex2", 1, 2))
        p = self.add({"kind": "turn_done", "role": "ex1", "round": 1, "status": "ok"})
        self.assertEqual(([x["role"] for x in p["running"]], p["role"]), (["ex2"], "ex2"))
        p = self.add({"kind": "turn_done", "role": "ex2", "round": 2, "status": "ok"},
                     {"kind": "group_done", "steps": [1, 2, 3], "status": {}})
        self.assertNotIn("role", p)
        self.assertNotIn("running", p)

    def test_one_member_waiting_for_you_does_not_hide_the_others(self):
        p = self.add({"kind": "waiting_human", "role": "ex1", "why": "trust prompt"})
        self.assertEqual((p["waiting"], p["state"]), ("ex1", "waiting_human"))
        self.assertEqual(len(p["running"]), 3)
        p = self.add({"kind": "turn_done", "role": "ex2", "round": 2, "status": "ok"})
        self.assertEqual(p["waiting"], "ex1", "another member handing in does not answer ex1's prompt")
        p = self.add({"kind": "waiting_cleared", "role": "ex1"})
        self.assertNotIn("waiting", p)
        self.assertEqual(p["state"], "running")

    def test_two_members_waiting_for_you_are_both_reported(self):
        p = self.add({"kind": "waiting_human", "role": "ex1", "why": "trust prompt"},
                     {"kind": "waiting_human", "role": "ex3", "why": "login"})
        self.assertEqual((p["waiting"], p["waiting_all"]), ("ex3", ["ex1", "ex3"]))
        p = self.add({"kind": "waiting_cleared", "role": "ex3"})
        self.assertEqual((p["waiting"], p["waiting_all"]), ("ex1", ["ex1"]))

    def test_a_long_group_keeps_everyone_after_its_start_has_scrolled_out_of_the_tail(self):
        p = self.add({"kind": "turn_done", "role": "ex2", "round": 2, "status": "ok"},
                     *[{"kind": "cli_event", "role": "ex1", "event": "PostToolUse"} for _ in range(600)])
        self.assertEqual([(x["role"], x["flow_index"], x["step"]) for x in p["running"]], [("ex1", 0, 1), ("ex3", 2, 3)])

    def test_after_the_group_a_single_role_is_reported_as_before(self):
        for n, name in enumerate(["ex1", "ex2", "ex3"]):
            self.add({"kind": "turn_done", "role": name, "round": n + 1, "status": "ok"})
        p = self.add({"kind": "group_done", "steps": [1, 2, 3], "status": {}},
                     {"kind": "dispatch", "role": "ex1", "round": 4, "fi": 3})
        self.assertEqual((p["role"], p["flow_index"], p["step"]), ("ex1", 3, 4))
        self.assertEqual([(x["role"], x["flow_index"], x["step"]) for x in p["running"]], [("ex1", 3, 4)])


class ApplyToTerminalLeavesEveryGroupMemberAlone(unittest.TestCase):
    """「应用到终端」 during a run: with a group in flight, the role shown as current is not the only one driven."""

    setUp = t1009.ApplyToTerminal.setUp                  # the same fixture: roles lead (claude) and val (codex)
    apply = t1009.ApplyToTerminal.apply

    def test_a_member_that_is_not_the_one_shown_is_still_being_driven(self):
        t1009.FakeTmux(old_cmd=self.new_cmd.replace("--effort max", "--effort high")).install(self, webui.tmuxio)
        group = {"state": "waiting_human", "role": "val", "waiting": "val",
                 "running": [{"role": "lead"}, {"role": "val"}]}
        with mock.patch.object(webui, "_any_running", lambda *a, **k: True), mock.patch.object(webui, "_progress", lambda ws: group):
            code, j = self.apply()
        self.assertEqual((code, j.get("busy")), (409, True), j)
        self.assertEqual(self.switches, [])
        alone = {"state": "running", "role": "val", "running": [{"role": "val"}]}
        with mock.patch.object(webui, "_any_running", lambda *a, **k: True), mock.patch.object(webui, "_progress", lambda ws: alone):
            code, j = self.apply()
        self.assertEqual((code, j.get("switched")), (200, True), "a role outside the turn may still be switched")


if __name__ == "__main__":
    unittest.main()

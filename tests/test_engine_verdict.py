"""Convergence is a vote by a successful, identifiable turn, never a substring."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from council import engine


class VerdictTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        roles = [engine.Role("reviewer", "echo", "")]
        self.eng = engine.Engine(engine.Council(Path(tmp.name), roles, ["reviewer"]), "test")
        self.eng.status = Mock()

    def turn(self, text="VERDICT: APPROVE", step=1, name="reviewer", status="ok",
             token="CC-DONE-1234", marker=None, finish=True):
        e = self.eng
        e.journal(kind="dispatch", role=name, round=step, nonce=token)
        path = e.rounds_dir / str(step) / f"{name}.report.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n" + (token if marker is None else marker) + "\n")
        r = dict(role=name, round=step, status=status, report=path.read_text())
        if finish:
            e.harvest(r)
        return r

    def check(self, r, expected):
        ok, reason = self.eng._gate_satisfied(r)
        self.assertEqual(ok, expected, reason)
        if not ok:
            self.assertTrue(reason)
        self.assertEqual(self.eng.round_converged([r]), expected)

    def test_examples_are_not_votes(self):
        for text in ["> VERDICT: APPROVE\n\nVERDICT: CHANGES", "VERDICT: CHANGES\n参考示例：VERDICT: APPROVE",
                     "> VERDICT: APPROVE", "~~~md\nVERDICT: APPROVE\n~~~", "````\n```\nVERDICT: APPROVE\n````",
                     "    VERDICT: APPROVE", "\tVERDICT: APPROVE", "`VERDICT: APPROVE`",
                     "VERDICT: APPROVE\nVERDICT: APPROVE", "VERDICT: APPROVE\nVERDICT: CHANGES",
                     "VERDICT: APPROVED", "VERDICT: APPROVE (example)", "VERDICT: CHANGES", "missing"]:
            with self.subTest(text=text):
                r = self.turn(text)
                self.assertFalse(self.eng.round_converged([r]))
                self.check(r, False)

    def test_unique_line_crlf_trailing_whitespace_and_code_example(self):
        r = self.turn("text\r\n```\r\nVERDICT: CHANGES\r\n```\r\nVERDICT: APPROVE  \t\r")
        self.check(r, True)
        self.check(self.eng._last_result_from_disk("reviewer", 1), True)

    def test_incomplete_failed_and_wrong_marker_do_not_become_ok_on_resume(self):
        for args in [dict(finish=False), dict(status="timeout"), dict(status="dead"),
                     dict(marker="CC-DONE-old"), dict(marker=""), dict(marker="> CC-DONE-1234")]:
            with self.subTest(args=args):
                r = self.turn(**args)
                self.check(r, False)
                recovered = self.eng._last_result_from_disk("reviewer", 1)
                self.assertNotEqual((recovered or {}).get("status"), "ok")

    def test_newer_attempt_or_step_supersedes_old_vote(self):
        for n in (1, 2):
            with self.subTest(step=n):
                r = self.turn()
                self.eng.journal(kind="dispatch", role="reviewer", round=n, nonce="CC-DONE-next")
                self.check(r, False)
                self.eng.journal(kind="turn_done", role="reviewer", round=n, status="timeout")
                self.check(r, False)

    def test_stale_report_replaced_after_harvest_and_foreign_run(self):
        r = self.turn("VERDICT: CHANGES")
        p = self.eng.rounds_dir / "1/reviewer.report.md"
        p.write_text(r["report"].replace("CHANGES", "APPROVE"))
        self.check(dict(r, report=p.read_text()), False)
        self.check(dict(self.turn(), run_id="another"), False)

    def test_legacy_success_needs_freshness(self):
        r = self.turn(token="")
        self.check(r, True)
        os.utime(self.eng.rounds_dir / "1/reviewer.report.md", (1, 1))
        self.check(r, False)

    def test_adoption_requires_the_latest_dispatch(self):
        role = self.eng.c.roles[0]
        r = self.turn(finish=False)
        path = self.eng.rounds_dir / "1/reviewer.report.md"
        self.check(self.eng._adopt_finished_report(role, 1, path), True)
        self.assertIsNone(self.eng._adopt_finished_report(role, 1, path))
        self.eng.journal(kind="dispatch", role="reviewer", round=1)
        self.assertIsNone(self.eng._adopt_finished_report(role, 1, path))

    def test_reviewer_then_author_and_no_gate(self):
        e = self.eng
        e.c.roles.append(engine.Role("author", "echo", ""))
        e.c.order.append("author")
        rev = self.turn()
        auth = self.turn(step=2, name="author")
        self.assertTrue(e._gate_satisfied(auth)[0])
        self.assertFalse(e.round_converged([rev, auth]))
        self.assertFalse(e.round_converged([rev, rev]))
        e.journal(kind="dispatch", role="reviewer", round=3, nonce="missing")
        self.assertFalse(e._gate_satisfied(auth)[0])
        e.c.order = ["author"]
        self.assertTrue(e._gate_satisfied(auth)[0])

    def test_dry_run_rotation_and_flow(self):
        for flow in ([], [("reviewer", ""), ("reviewer", "")]):
            self.eng.c.flow = flow
            e = engine.Engine(self.eng.c, "test", dry=True)
            e.status = Mock()
            self.assertEqual(e.run(), "converged")

    def test_a_kept_timeout_is_a_report_but_not_a_vote(self):
        r = self.turn(finish=False)
        self.eng.journal(kind="turn_timeout", role="reviewer", kept_report=True)
        self.eng.harvest(r)
        self.check(r, False)

    def test_new_unpaired_result_and_checkpoint_conflict_invalidate_approval(self):
        r = self.turn()
        self.eng.journal(kind="turn_done", role="reviewer", round=2, status="timeout")
        self.check(r, False)
        r = self.turn()
        self.eng._resume = dict(run_id=self.eng.run_id, last_role="reviewer", step=1, last_status="timeout")
        self.check(r, False)

    def test_previous_pass_reviewer_is_not_a_current_gate(self):
        e = self.eng
        e.c.roles.append(engine.Role("author", "echo", ""))
        e.c.order.append("author")
        e.c.flow = [("reviewer", ""), ("author", "")]
        self.turn()
        self.assertFalse(e._gate_satisfied(self.turn(name="author", step=4))[0])

    def test_ambiguous_completed_report_does_not_restart_the_flow_or_rotation(self):
        for flow in ([], [("reviewer", "")]):
            with self.subTest(flow=flow):
                self.eng.c.flow = flow
                self.eng.c.max_rounds = 2
                self.eng.c.until_converge = False
                e = engine.Engine(self.eng.c, "test", dry=True)
                e.status = Mock()
                def speak(role, step, *a, **k):
                    e.journal(kind="dispatch", role=role.name, round=step, dry=True, nonce="dry")
                    path = e.rounds_dir / str(step) / "reviewer.report.md"
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("> VERDICT: APPROVE\ndry\n")
                    return dict(role=role.name, round=step, status="ok", report=path.read_text())
                e.run_turn = Mock(side_effect=speak)
                self.assertIn("review required:", e.run())
                self.assertEqual(e.run_turn.call_count, 1)

    def test_resume_at_end_of_flow_reuses_approval_only(self):
        e = self.eng
        self.turn()
        e.c.flow = [("reviewer", "")]
        e._resume = dict(last_role="reviewer", step=1, fi=1, mode="flow")
        e.run_turn = e.direct_step = Mock(side_effect=AssertionError("no new turn"))
        self.assertEqual(e._run_directed(), "converged")

    def test_director_explicit_guard_off_needs_no_vote(self):
        e = self.eng
        e.c.coordinator = engine.Role("_coordinator", "echo", "")
        e.c.converge_guard = False
        e.pace = Mock()
        e.direct_step = Mock(return_value=dict(converged=True, text="done"))
        self.assertEqual(e._run_directed(), "converged")

    def test_unowned_report_on_resume_is_preserved_without_a_new_dispatch(self):
        e = self.eng
        self.turn(token="", finish=False)
        e.resume_run_id = e.run_id
        e.ensure_ready = Mock()
        e._dispatch = Mock(return_value=False)
        with self.assertRaisesRegex(engine.Stop, "review required:"):
            e.run_turn(e.c.roles[0], 1)
        e._dispatch.assert_not_called()
        self.assertIn("APPROVE", (e.rounds_dir / "1/reviewer.report.md").read_text())

    def test_known_changes_can_still_start_a_fresh_review(self):
        e = self.eng
        e.c.flow = [("reviewer", "")]
        e.c.max_rounds = 2
        e.run_turn = Mock(side_effect=lambda role, step, *a, **k:
                          self.turn("VERDICT: CHANGES" if step == 1 else "VERDICT: APPROVE", step, finish=False))
        e.save_checkpoint = e.pace = Mock()
        self.assertEqual(e._run_directed(), "converged")
        self.assertEqual(e.run_turn.call_count, 2)

"""Bound operator decisions using only temporary run directories and local files."""
import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from council import __main__ as cli, engine

TEMPLATE = '''task = """
max_turns_per_run = 3
"""
[council]  # settings
max_turns_per_run = 10  # keep
[[roles]]
name = "r"
cli = "echo"
'''


class DecisionTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name).resolve()
        self.tpl = self.root / "run.toml"
        self.tpl.write_text(TEMPLATE)
        c, task = engine.load(self.tpl, workspace=self.root / "workspace")
        self.e = engine.Engine(c, task, template=str(self.tpl))
        self.e.status = Mock()
        self.e.turns_done = 10
        self.run = self.e.state_dir
        self.run.mkdir(parents=True)
        self.enterContext(patch.object(engine, "_notify"))
        self.enterContext(patch.object(engine.Engine, "live_run", return_value={"run_id": self.run.name}))
        self.actions = []
        self.enterContext(patch.object(engine.time, "sleep", self.on_sleep))

    def on_sleep(self, _):
        self.assertTrue(self.actions, "engine did not consume the expected choice")
        self.actions.pop(0)()

    def answer(self, choice="feedback", value="a\nb:c", request_id="r1", **kw):
        p = engine.read_pause(self.run)
        args = dict(run_id=self.run.name, pause_id=p["pause_id"], request_id=request_id,
                    choice=choice, value=value)
        args.update(kw)
        return engine.submit_decision(self.run, **args)

    def feedback(self):
        return self.e._pause_for_decision("feedback", "Question", ["feedback", "continue", "stop"])

    def test_late_plaintext_cannot_answer_a_new_pause(self):
        def legacy():
            (self.run / "decision").write_text("feedback:stale")
        self.actions = [legacy, self.answer]
        self.assertEqual(self.feedback(), {"choice": "feedback", "value": "a\nb:c"})
        self.assertTrue(list(self.run.glob("decision.stale-*")))

    def test_old_answer_cross_run_cross_question_and_wrong_choice(self):
        self.actions = [self.answer]
        self.feedback()
        first = engine.read_pause(self.run)
        def try_stale():
            current = engine.read_pause(self.run)
            self.assertEqual(current["status"], "pending")
            self.assertNotEqual(first["pause_id"], current["pause_id"])
            self.assertEqual(current["allowed_choices"], current["options"])
            for kw in [dict(run_id="older"), dict(pause_id=first["pause_id"]), dict(choice="raise", value="80")]:
                with self.assertRaises(engine.DecisionConflict):
                    self.answer(request_id="another", **kw)
            self.assertEqual(engine.read_pause(self.run)["status"], "pending")
            self.answer("continue", "", "r2")
        self.actions = [try_stale]
        self.assertEqual(self.feedback()["choice"], "continue")
        self.assertEqual(self.tpl.read_text(), TEMPLATE)

    def test_atomic_race_idempotent_retry_and_consumption(self):
        def race():
            gate = threading.Barrier(2)
            def send(request):
                gate.wait(timeout=5)
                try:
                    return self.answer(request_id=request)
                except engine.DecisionConflict:
                    return None
            with ThreadPoolExecutor(2) as pool:
                replies = list(pool.map(send, ["one", "two"]))
            self.assertEqual(replies.count(None), 1)
            self.receipt = next(r for r in replies if r)
            self.assertEqual(self.receipt["status"], "received")
            self.assertEqual(self.answer(request_id=self.receipt["request_id"]), self.receipt)
            with self.assertRaises(engine.DecisionConflict):
                self.answer(value="changed", request_id=self.receipt["request_id"])
        self.actions = [race]
        self.assertEqual(self.feedback()["choice"], "feedback")
        self.assertEqual(self.answer(request_id=self.receipt["request_id"])["status"], "accepted")
        self.assertEqual(self.e.journal_path.read_text().count('"kind": "pause_cleared"'), 1)

    def test_cancel_claim_before_consumption(self):
        def stop():
            self.answer("raise", "80")
            self.e.control_path.write_text("stop")
        self.actions = [stop]
        with self.assertRaisesRegex(engine.Stop, "user stop"):
            self.e._check_ceiling()
        self.assertEqual(self.tpl.read_text(), TEMPLATE)
        self.assertEqual(engine.read_pause(self.run)["status"], "cancelled")
        self.assertEqual(self.e.c.max_turns_per_run, 10)

    def test_raise_writes_only_after_acceptance_and_keeps_format(self):
        def send():
            with self.assertRaises(ValueError):
                self.answer("raise", "1.1")
            ack = self.answer("raise", "80")
            self.assertFalse(ack["template_updated"])
            self.assertEqual(self.tpl.read_text(), TEMPLATE)
        self.actions = [send]
        self.e._check_ceiling(2)
        self.assertEqual(self.e.c.max_turns_per_run, 80)
        self.assertEqual(self.tpl.read_text(), TEMPLATE.replace("10  # keep", "80  # keep"))
        ack = self.answer("raise", "80")
        self.assertTrue(ack["template_updated"])
        self.assertEqual(ack["status"], "accepted")

    def test_external_edit_is_preserved(self):
        def edit():
            self.answer("raise", "80")
            self.tpl.write_text(TEMPLATE + "# another editor\n")
        self.actions = [edit]
        self.e._check_ceiling()
        self.assertEqual(self.tpl.read_text(), TEMPLATE + "# another editor\n")
        self.assertEqual(self.e.c.max_turns_per_run, 80)
        ack = self.answer("raise", "80")
        self.assertFalse(ack["template_updated"])
        self.assertTrue(ack["template_error"])

    def test_engine_revalidates_tampered_or_cross_pause_claim(self):
        def tamper():
            self.answer()
            path = self.run / "pause.json"
            p = json.loads(path.read_text())
            p["decision"].update(choice="raise", value="80", pause_id="old")
            path.write_text(json.dumps(p))
        self.actions = [tamper, lambda: self.answer("continue", "", "valid")]
        self.assertEqual(self.feedback()["choice"], "continue")
        self.assertEqual(self.tpl.read_text(), TEMPLATE)

    def test_claim_must_still_target_the_live_run(self):
        def send():
            with patch.object(engine.Engine, "live_run", return_value={"run_id": "newer"}):
                with self.assertRaises(engine.DecisionConflict):
                    self.answer()
            self.answer()
        self.actions = [send]
        self.assertEqual(self.feedback()["choice"], "feedback")

    def test_deleted_or_replaced_template_is_not_written(self):
        def replace():
            self.answer("raise", "80")
            self.tpl.rename(self.root / "moved.toml")
            self.tpl.write_text(TEMPLATE)
        self.actions = [replace]
        self.e._check_ceiling()
        self.assertEqual(self.tpl.read_text(), TEMPLATE)
        self.assertFalse(self.answer("raise", "80")["template_updated"])

    def test_cli_binds_current_and_preserves_multiline(self):
        def submit():
            args = SimpleNamespace(workspace=str(self.e.c.workspace), choice="feedback:a\nb:c",
                                   pause_id="old", request_id="client")
            self.assertNotEqual(cli._cmd_decide(args), 0)
            args.pause_id = None
            self.assertEqual(cli._cmd_decide(args), 0)
            self.assertEqual(cli._cmd_decide(args), 0)
        self.actions = [submit]
        self.assertEqual(self.feedback()["value"], "a\nb:c")

    def test_explicit_id_cannot_fall_back_to_legacy(self):
        args = SimpleNamespace(workspace=str(self.e.c.workspace), choice="continue", pause_id="old")
        self.assertNotEqual(cli._cmd_decide(args), 0)
        self.assertFalse((self.run / "decision").exists())
        args.pause_id = None
        self.assertEqual(cli._cmd_decide(args), 0)
        self.assertEqual((self.run / "decision").read_text(), "continue\n")

    def web_pair(self, choice="feedback", value="a\nb:c", body=None, **kw):
        pause = engine.read_pause(self.run)
        meta = dict(run_id=self.run.name, pause_id=pause["pause_id"], request_id="web",
                    choice=choice, value=value, template_updated=False, t=1.0)
        meta.update(kw)
        engine._save_json(self.run / "decision.meta.json", meta)
        if body is not False:
            data = body if body is not None else choice + (":" + value if value else "")
            (self.run / "decision").write_text(data + "\n")

    def test_web_metadata_and_body_must_agree_and_match_the_current_question(self):
        self.actions = [lambda: self.web_pair(body=False), lambda: self.web_pair(body="stop"),
                        lambda: self.web_pair(pause_id="other"), lambda: self.web_pair(run_id="other"),
                        lambda: self.web_pair(choice="raise", value="100"), self.web_pair]
        self.assertEqual(self.feedback(), {"choice": "feedback", "value": "a\nb:c"})
        self.assertFalse(self.actions)
        self.assertFalse((self.run / "decision").exists())
        self.assertFalse((self.run / "decision.meta.json").exists())
        self.assertEqual(self.answer(request_id="web")["status"], "accepted")
        self.assertEqual(self.tpl.read_text(), TEMPLATE)

    def test_web_answer_cannot_be_overwritten_by_cli_before_next_poll(self):
        def both():
            self.web_pair()
            with self.assertRaises(engine.DecisionConflict):
                self.answer("continue", "")
        self.actions = [both]
        self.assertEqual(self.feedback()["choice"], "feedback")

    def test_web_ceiling_is_deferred_and_checked_against_template_version(self):
        def send():
            pause = engine.read_pause(self.run)
            with self.assertRaises(engine.DecisionConflict):
                self.answer("raise", "42", template_revision="stale")
            self.web_pair("raise", "42", template_revision=pause["template_revision"])
            self.assertEqual(self.tpl.read_text(), TEMPLATE)
        self.actions = [send]
        self.e._check_ceiling()
        self.assertIn("42  # keep", self.tpl.read_text())
        self.assertTrue(engine.read_pause(self.run)["decision"]["template_updated"])

    def test_already_saved_web_template_is_not_rewritten(self):
        def send():
            self.tpl.write_text(TEMPLATE.replace("10  # keep", "44  # keep"))
            self.web_pair("raise", "44", template_updated=True)
        self.actions = [send]
        with patch.object(engine, "_save_ceiling") as save:
            self.e._check_ceiling()
        save.assert_not_called()
        self.assertEqual(self.e.c.max_turns_per_run, 44)
        self.assertTrue(engine.read_pause(self.run)["decision"]["template_updated"])

    def test_pause_initialization_failure_releases_workspace(self):
        self.e._acquire_global_lock = Mock()
        self.e._release_global_lock = Mock()
        with patch.object(engine, "_save_json", side_effect=OSError("disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                self.e.run()
        self.e._release_global_lock.assert_called_once()

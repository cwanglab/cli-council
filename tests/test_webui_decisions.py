"""Loopback WebUI and CLI on one real engine pause, with disposable run and template roots."""
from contextlib import redirect_stdout
from http.client import HTTPConnection
from http.server import HTTPServer
import io
import json
import multiprocessing
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from council import __main__ as cli, engine, webui
from tests.test_engine_pause import TEMPLATE


class DecisionHandler(webui.Handler):
    """Expose just this POST on an ephemeral port. No models, tmux, or other endpoints."""
    def do_GET(self):
        self.send_error(404)

    def do_POST(self):
        if self.path != "/api/decide":
            return self.send_error(404)
        super().do_POST()


def _race_submit(barrier):
    submit = engine.submit_decision

    def together(*args, **kwargs):
        barrier.wait(timeout=10)
        return submit(*args, **kwargs)

    return patch.object(engine, "submit_decision", together)


def _cli_decide(root, ws, pause_id, barrier):
    # A separate process exercises the CLI parser and the cross-process lock.
    engine.Engine.LOCK_DIR = root / ".council-running.d"
    engine.Engine.GLOBAL_LOCK = root / ".council-running"
    with _race_submit(barrier), redirect_stdout(io.StringIO()):
        raise SystemExit(cli.main(["decide", "raise:60", "--workspace", str(ws),
                                   "--pause-id", pause_id, "--request-id", "cli"]))


class WebDecisions(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.ws = self.root / "workspace"
        self.tpl = self.root / "templates" / "example.toml"
        self.tpl.parent.mkdir()
        self.tpl.write_text(TEMPLATE)
        self.enterContext(patch.object(webui, "ROOT", self.root))
        self.enterContext(patch.object(webui, "_PLANS", self.root / "plans.jsonl"))
        self.enterContext(patch.object(engine.Engine, "LOCK_DIR", self.root / ".council-running.d"))
        self.enterContext(patch.object(engine.Engine, "GLOBAL_LOCK", self.root / ".council-running"))
        self.enterContext(patch.object(engine, "_notify"))
        self.enterContext(patch.object(webui, "_set_template_ceiling",
                                       side_effect=AssertionError("premature legacy save")))
        self.eng = engine.Engine(*engine.load(self.tpl, workspace=self.ws), template=str(self.tpl))
        self.eng.turns_done = 10
        self.run = self.eng.state_dir
        self.run.mkdir(parents=True)
        self.eng._acquire_global_lock()
        self.addCleanup(self.eng._release_global_lock)
        (self.run / "state.json").write_text(json.dumps({"template": str(self.tpl)}))
        self.server = self.enterContext(HTTPServer(("127.0.0.1", 0), DecisionHandler))
        thread = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.shutdown)

    def post(self, body):
        conn = HTTPConnection(*self.server.server_address, timeout=15)
        try:
            conn.request("POST", "/api/decide", json.dumps(body), {"Content-Type": "application/json"})
            res = conn.getresponse()
            return res.status, json.load(res)
        finally:
            conn.close()

    def on_poll(self, callback):
        # Perform requests between publication and engine adoption; fail on an unexpected second poll.
        clock = self.enterContext(patch.object(engine, "time", Mock(wraps=time)))
        actions = iter([callback])
        clock.sleep.side_effect = lambda _: next(actions)()

    def payload(self):
        progress = webui._progress(self.ws)
        self.assertEqual(progress["state"], "paused")
        p = progress["pause"]
        return dict(workspace=str(self.ws), run_id=progress["run_id"], pause_id=p["pause_id"],
                    request_id="web", choice="raise", value="44", template_revision=p.get("template_revision"))

    def test_raise_is_saved_only_after_engine_acceptance(self):
        def send():
            self.body = self.payload()
            # A matching legacy cache entry must never bypass the engine.
            cached = dict(_choice="raise", _value="44", pause_id=self.body["pause_id"], template_updated=True)
            with patch.dict(webui._DECIDE_RECEIPTS, {(self.run.name, "web"): cached}):
                code, receipt = self.post(self.body)
            self.assertEqual((code, receipt["status"], receipt["template_updated"]), (200, "received", False))
            self.assertEqual(self.tpl.read_text(), TEMPLATE)
            self.assertEqual(self.post(self.body), (200, receipt))
            self.assertNotIn("pause", webui._progress(self.ws))
            self.assertFalse((self.run / "decision").exists())
            self.assertFalse((self.run / "decision.meta.json").exists())

        self.on_poll(send)
        with patch.object(engine, "submit_decision", wraps=engine.submit_decision) as submit:
            self.eng._check_ceiling(need=2)
            self.assertEqual(submit.call_count, 2)
        self.assertEqual(self.tpl.read_text(), TEMPLATE.replace("10  # keep", "44  # keep"))
        self.assertEqual(engine.load(self.tpl)[0].max_turns_per_run, 44)
        code, receipt = self.post(self.body)
        self.assertEqual((code, receipt["status"], receipt["template_updated"]), (200, "accepted", True))

    def test_bad_bindings_invalid_values_and_corrupt_state_never_write(self):
        def send():
            body = self.payload()
            path = self.run / "pause.json"
            saved = path.read_bytes()
            before = engine._template_source(self.tpl)
            for change in (dict(run_id="old"), dict(pause_id="0" * 32), dict(template_revision="old"),
                           dict(choice="continue"), dict(request_id=42)):
                self.assertEqual(self.post({**body, **change})[0], 409)
            for key in ("pause_id", "run_id", "request_id"):
                self.assertEqual(self.post({k: v for k, v in body.items() if k != key})[0], 409)
            for invalid in ("11", "1.5", 44):
                code, result = self.post(dict(body, value=invalid))
                self.assertEqual(code, 400)
                self.assertIn("error", result)
            self.assertEqual(path.read_bytes(), saved)
            for corrupt in (b"{", b'{"run_id":"wrong"}', json.dumps(dict(json.loads(saved), need=None)).encode()):
                path.write_bytes(corrupt)
                progress = webui._progress(self.ws)
                self.assertNotIn("pause", progress)
                self.assertIn("pause_error", progress)
                code, result = self.post(body)
                self.assertEqual(code, 409)
                self.assertIn("error", result)
                self.assertEqual(path.read_bytes(), corrupt)
            path.write_bytes(saved)
            self.assertEqual(engine._template_source(self.tpl), before)
            self.assertFalse(list(self.run.glob("decision*")))
            self.assertEqual(self.post(dict(body, choice="stop", value=""))[0], 200)

        self.on_poll(send)
        with self.assertRaisesRegex(engine.Stop, "user stop"):
            self.eng._check_ceiling(need=2)
        self.assertEqual(self.tpl.read_text(), TEMPLATE)

    def test_raise_on_feedback_conflicts_and_multiline_answer_survives(self):
        def send():
            self.eng.journal_path.write_text("")  # the pause must be discoverable without the journal
            body = self.payload()
            self.assertEqual(self.post(body)[0], 409)
            self.assertEqual(engine.read_pause(self.run)["status"], "pending")
            self.assertEqual(self.post(dict(body, choice="feedback", value="A\nB"))[0], 200)

        self.on_poll(send)
        result = self.eng._pause_for_decision("feedback", "Choose", ["feedback", "stop"])
        self.assertEqual(result["value"], "A\nB")
        self.assertEqual(self.tpl.read_text(), TEMPLATE)

    def test_cli_and_web_claim_once(self):
        def send():
            body = self.payload()
            ctx = multiprocessing.get_context("spawn")
            barrier = ctx.Barrier(2)
            proc = ctx.Process(target=_cli_decide, args=(self.root, self.ws, body["pause_id"], barrier))
            proc.start()
            try:
                with _race_submit(barrier):
                    code, _ = self.post(body)
                proc.join(10)
                self.assertIn((code, proc.exitcode), [(200, 1), (409, 0)])
                self.winner = ("web", "44") if code == 200 else ("cli", "60")
            finally:
                if proc.is_alive():
                    proc.terminate()
                    proc.join(5)
            self.assertEqual(self.tpl.read_text(), TEMPLATE)

        self.on_poll(send)
        self.eng._check_ceiling()
        receipt = engine.read_pause(self.run)["decision"]
        self.assertEqual((receipt["request_id"], receipt["value"]), self.winner)
        self.assertTrue(receipt["template_updated"])
        self.assertEqual(self.eng.c.max_turns_per_run, int(self.winner[1]))
        self.assertEqual(len(list(self.run.glob("decision.used-*.json"))), 1)
        events = [json.loads(line)["kind"] for line in self.eng.journal_path.read_text().splitlines()]
        self.assertEqual((events.count("pause_cleared"), events.count("ceiling_raised")), (1, 1))

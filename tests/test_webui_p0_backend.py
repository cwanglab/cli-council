"""TDD backend tests for Cli-Council WebUI P0 defects (C05, 2026-12-24, 2026-12-27, Mac WebUI).

All tests use isolated temporary directories and mocked tmux/hostos/process boundaries.
Never touches an installed copy, real tmux sockets, or user CLI credentials.
"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from council import studio, webui


def _make_handler_request(method: str, path: str, payload=None):
    handler = object.__new__(studio.StudioHandler)
    handler.path = path
    body = json.dumps(payload).encode() if payload is not None else b""
    handler.headers = {"Content-Length": str(len(body))}
    handler.rfile = io.BytesIO(body)
    handler.wfile = io.BytesIO()
    status, headers = [], {}
    handler.send_response = lambda code, *args: status.append(code)
    handler.send_header = lambda key, value: headers.__setitem__(key.lower(), value)
    handler.end_headers = lambda: None
    getattr(handler, "do_" + method)()
    assert len(status) == 1
    return status[0], headers, json.loads(handler.wfile.getvalue())


class C05TemplateRevisionBackendTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.tmp = Path(self.stack.enter_context(tempfile.TemporaryDirectory(prefix="cc-c05-"))).resolve()
        (self.tmp / "templates").mkdir()
        self.tpl_a = self.tmp / "templates" / "A.toml"
        self.tpl_b = self.tmp / "templates" / "B.toml"
        self.tpl_a.write_text(
            '# A comment\ntask = "Task A"\n\n[council]\nworkspace = "./ws-a"\norder = ["author"]\n\n'
            '[[roles]]\nname = "author"\ncli = "echo"\nprompt = "A prompt"\n',
            encoding="utf-8",
        )
        self.tpl_b.write_text(
            '# B comment\ntask = "Task B"\n\n[council]\nworkspace = "./ws-b"\norder = ["author"]\n\n'
            '[[roles]]\nname = "author"\ncli = "echo"\nprompt = "B prompt"\n',
            encoding="utf-8",
        )
        self.stack.enter_context(patch.object(webui, "ROOT", self.tmp))

    def test_get_with_revision_returns_matching_hash_while_legacy_stays_unchanged(self):
        code_legacy, _, body_legacy = _make_handler_request("GET", "/api/template_raw?name=A.toml")
        self.assertEqual(code_legacy, 200)
        self.assertEqual(set(body_legacy.keys()), {"text"})

        code_rev, _, body_rev = _make_handler_request("GET", "/api/template_raw?name=A.toml&with_revision=1")
        self.assertEqual(code_rev, 200)
        self.assertEqual(body_rev.get("name"), "A.toml")
        self.assertTrue(body_rev.get("revision"))

        code_form, _, body_form = _make_handler_request("GET", "/api/template?name=A.toml&with_revision=1")
        self.assertEqual(code_form, 200)
        self.assertEqual(body_form.get("name"), "A.toml")
        self.assertEqual(body_form.get("revision"), body_rev.get("revision"))

    def test_two_pages_conflict_returns_409_and_preserves_disk(self):
        _, _, r1 = _make_handler_request("GET", "/api/template_raw?name=A.toml&with_revision=1")
        rev0 = r1.get("revision")
        self.assertTrue(rev0)

        # Page 1 saves successfully
        c1, _, j1 = _make_handler_request(
            "POST",
            "/api/template_raw",
            {"name": "A.toml", "source_name": "A.toml", "expected_revision": rev0, "text": '# page 1\ntask = "P1"\n'},
        )
        self.assertEqual(c1, 200)
        self.assertTrue(j1.get("ok"))
        self.assertNotEqual(j1.get("revision"), rev0)

        # Page 2 saves with stale rev0 -> must 409 and NOT overwrite page 1
        c2, _, j2 = _make_handler_request(
            "POST",
            "/api/template_raw",
            {"name": "A.toml", "source_name": "A.toml", "expected_revision": rev0, "text": '# page 2\ntask = "P2"\n'},
        )
        self.assertEqual(c2, 409)
        self.assertIn("error", j2)
        self.assertIn("page 1", self.tpl_a.read_text(encoding="utf-8"))

    def test_form_save_with_stale_revision_or_deleted_file_returns_409(self):
        _, _, f1 = _make_handler_request("GET", "/api/template?name=A.toml&with_revision=1")
        rev0 = f1.get("revision")
        self.assertTrue(rev0)

        # External edit on disk
        self.tpl_a.write_text(self.tpl_a.read_text(encoding="utf-8") + "\n# external\n", encoding="utf-8")
        c_stale, _, j_stale = _make_handler_request(
            "POST",
            "/api/template",
            {"name": "A.toml", "source_name": "A.toml", "expected_revision": rev0, "data": f1},
        )
        self.assertEqual(c_stale, 409)
        self.assertIn("error", j_stale)
        self.assertIn("# external", self.tpl_a.read_text(encoding="utf-8"))

        # Deleted file on disk with expected_revision -> 409, must not recreate
        self.tpl_a.unlink()
        c_del, _, j_del = _make_handler_request(
            "POST",
            "/api/template",
            {"name": "A.toml", "source_name": "A.toml", "expected_revision": rev0, "data": f1},
        )
        self.assertEqual(c_del, 409)
        self.assertFalse(self.tpl_a.exists())

    def test_save_as_refuses_silent_overwrite_of_existing_target(self):
        _, _, f_a = _make_handler_request("GET", "/api/template?name=A.toml&with_revision=1")
        code, _, body = _make_handler_request(
            "POST",
            "/api/template",
            {"name": "B.toml", "save_as": True, "source_name": "A.toml", "data": f_a},
        )
        self.assertEqual(code, 409)
        self.assertEqual(body.get("conflict"), "exists")
        self.assertIn("Task B", self.tpl_b.read_text(encoding="utf-8"))


class DecisionStaleAndCeilingGuardTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.tmp = Path(self.stack.enter_context(tempfile.TemporaryDirectory(prefix="cc-dec-"))).resolve()
        (self.tmp / "templates").mkdir()
        self.tpl = self.tmp / "templates" / "demo.toml"
        self.tpl.write_text(
            'task = "demo"\n\n[council]\nworkspace = "./ws"\nmax_turns_per_run = 40\norder = ["author"]\n\n'
            '[[roles]]\nname = "author"\ncli = "echo"\nprompt = "hi"\n',
            encoding="utf-8",
        )
        self.ws = self.tmp / "ws"
        self.ws.mkdir()
        self.stack.enter_context(patch.object(webui, "ROOT", self.tmp))

    def _setup_run(self, run_id: str, events_list: list[dict]):
        rdir = self.ws / ".council" / "runs" / run_id
        rdir.mkdir(parents=True, exist_ok=True)
        (rdir / "state.json").write_text(json.dumps({"template": "demo.toml"}), encoding="utf-8")
        (rdir / "journal.jsonl").write_text(
            "\n".join(json.dumps(e, ensure_ascii=False) for e in events_list) + "\n",
            encoding="utf-8",
        )
        return rdir

    def test_stale_run_and_stale_pause_rejected_with_409_and_zero_ceiling_write(self):
        rdir = self._setup_run(
            "runB",
            [
                {"kind": "run_start", "t": 10},
                {"kind": "paused", "t": 20, "pause_id": "p-q1", "why": "feedback",
                 "reason": "Q1", "options": ["feedback", "continue", "stop"]},
                {"kind": "pause_cleared", "t": 25, "why": "feedback", "choice": "continue"},
                {"kind": "paused", "t": 30, "pause_id": "p-q2", "why": "feedback",
                 "reason": "Q2", "options": ["feedback", "continue", "stop"]},
            ],
        )
        with patch.object(webui, "_lock_run_id", return_value="runB"), \
             patch.object(webui, "_set_template_ceiling", wraps=webui._set_template_ceiling) as mock_ceil:
            prog = webui._progress(self.ws)
            self.assertEqual(prog["state"], "paused")
            self.assertEqual(prog["pause"].get("pause_id"), "p-q2")

            # 1. Stale run_id (runA -> runB)
            c1, b1 = webui._decide({
                "workspace": str(self.ws), "choice": "feedback", "value": "from A",
                "run_id": "runA", "pause_id": "p-q1", "request_id": "req-1",
            })
            self.assertEqual(c1, 409)
            self.assertFalse((rdir / "decision").exists())
            mock_ceil.assert_not_called()

            # 2. Stale pause_id (Q1 -> Q2 in same runB)
            c2, b2 = webui._decide({
                "workspace": str(self.ws), "choice": "feedback", "value": "late Q1",
                "run_id": "runB", "pause_id": "p-q1", "request_id": "req-2",
            })
            self.assertEqual(c2, 409)
            self.assertFalse((rdir / "decision").exists())
            mock_ceil.assert_not_called()

            # 3. Disallowed 'raise' during feedback pause MUST NOT mutate template!
            c3, b3 = webui._decide({
                "workspace": str(self.ws), "choice": "raise", "value": "80",
                "run_id": "runB", "pause_id": "p-q2", "request_id": "req-3",
            })
            self.assertEqual(c3, 409)
            mock_ceil.assert_not_called()
            self.assertIn("max_turns_per_run = 40", self.tpl.read_text(encoding="utf-8"))
            self.assertFalse((rdir / "decision").exists())

            # 4. Valid decision for Q2 succeeds and is idempotent on same request_id
            c4, b4 = webui._decide({
                "workspace": str(self.ws), "choice": "feedback", "value": "real Q2 answer",
                "run_id": "runB", "pause_id": "p-q2", "request_id": "req-4",
            })
            self.assertEqual(c4, 200)
            self.assertTrue(b4.get("ok"))
            self.assertTrue((rdir / "decision").exists())

            # Retry with same request_id returns 200 idempotently
            c4_retry, b4_retry = webui._decide({
                "workspace": str(self.ws), "choice": "feedback", "value": "real Q2 answer",
                "run_id": "runB", "pause_id": "p-q2", "request_id": "req-4",
            })
            self.assertEqual(c4_retry, 200)
            self.assertTrue(b4_retry.get("ok"))

            # Conflicting second window with different request_id -> 409
            c5, _ = webui._decide({
                "workspace": str(self.ws), "choice": "continue", "value": "",
                "run_id": "runB", "pause_id": "p-q2", "request_id": "req-5",
            })
            self.assertEqual(c5, 409)

    def test_legacy_pause_without_pause_id_still_distinguishes_q1_vs_q2(self):
        rdir = self._setup_run(
            "runL",
            [
                {"kind": "run_start", "t": 42},
                {"kind": "paused", "t": 42, "why": "feedback", "reason": "Q1",
                 "options": ["feedback", "continue", "stop"]},
            ],
        )
        with patch.object(webui, "_lock_run_id", return_value="runL"):
            p1 = webui._progress(self.ws)["pause"]
            pid1 = p1.get("pause_id")
            self.assertTrue(pid1)

            # Advance to Q2 at exact same timestamp 42
            with (rdir / "journal.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps({"kind": "pause_cleared", "t": 42, "why": "feedback", "choice": "continue"}) + "\n")
                f.write(json.dumps({"kind": "paused", "t": 42, "why": "feedback", "reason": "Q2",
                                    "options": ["feedback", "continue", "stop"]}) + "\n")
            p2 = webui._progress(self.ws)["pause"]
            pid2 = p2.get("pause_id")
            self.assertTrue(pid2)
            self.assertNotEqual(pid1, pid2)

            c_old, _ = webui._decide({
                "workspace": str(self.ws), "choice": "feedback", "value": "stale",
                "run_id": "runL", "pause_id": pid1, "request_id": "req-old",
            })
            self.assertEqual(c_old, 409)

    def test_valid_raise_validates_ceiling_and_updates_template_atomically(self):
        rdir = self._setup_run(
            "runC",
            [
                {"kind": "run_start", "t": 10},
                {"kind": "paused", "t": 20, "pause_id": "p-ceil", "why": "turn_ceiling",
                 "reason": "ceiling 40", "options": ["raise", "stop"], "ceiling": 40},
            ],
        )
        with patch.object(webui, "_lock_run_id", return_value="runC"):
            # n <= ceiling rejected with 400, no template mutation
            c_low, _ = webui._decide({
                "workspace": str(self.ws), "choice": "raise", "value": "40",
                "run_id": "runC", "pause_id": "p-ceil", "request_id": "req-low",
            })
            self.assertEqual(c_low, 400)
            self.assertIn("max_turns_per_run = 40", self.tpl.read_text(encoding="utf-8"))

            # valid n > ceiling succeeds and updates template
            c_ok, b_ok = webui._decide({
                "workspace": str(self.ws), "choice": "raise", "value": "64",
                "run_id": "runC", "pause_id": "p-ceil", "request_id": "req-ok",
            })
            self.assertEqual(c_ok, 200)
            self.assertTrue(b_ok.get("template_updated"))
            self.assertIn("max_turns_per_run = 64", self.tpl.read_text(encoding="utf-8"))
            self.assertTrue((rdir / "decision").exists())


class SendKeysOrderingBackendTests(unittest.TestCase):
    def test_sequence_recovery_across_run_lock_instances_and_session_lifetime(self):
        self.enterContext(patch.object(webui, "_KEY_SEQ_STATE", {}))
        exists = self.enterContext(patch.object(webui.tmuxio, "session_exists", return_value=True))
        running = self.enterContext(patch.object(webui, "_any_running", return_value=False))
        self.enterContext(patch.object(webui.tmuxio, "session_cli", return_value="echo"))
        self.enterContext(patch.object(webui.tmuxio, "capture", return_value=""))
        self.enterContext(patch.object(webui.tmuxio, "is_shell", return_value=False))
        self.enterContext(patch.object(webui, "_resolve_session_workspace", return_value=None))
        send = self.enterContext(patch.object(webui.tmuxio, "_tmux"))

        def key(n, inst="5", session="cc_seq", text="x"):
            return webui._send_keys(dict(session=session, input_source="test", input_seq=n,
                                         pane_instance=inst, text=text, enter=False))

        self.assertEqual(key(1), (200, {"ok": True, "applied_seq": 1}))
        running.return_value = True
        self.assertEqual(key(2)[0], 409)
        running.return_value = False
        self.assertEqual(key(2)[1]["applied_seq"], 2)
        for inst in ("0", "5:e1"):
            self.assertEqual(key(1, inst)[0], 200)
        for n, code in ((2, "duplicate_seq"), (4, "out_of_order")):
            status, err = key(n)
            self.assertEqual((status, err["code"], err["applied_seq"]), (409, code, 2))
        self.assertEqual(send.call_count, 4)
        self.assertEqual(key(3, text="[?1;2c")[1]["applied_seq"], 3)
        self.assertEqual(send.call_count, 4)
        for i in range(505):
            self.assertEqual(key(1, str(i), "cc_other")[0], 200)
        self.assertEqual(key(4)[0], 200, "another session cannot evict a live stream")
        exists.return_value = False
        self.assertEqual(key(5)[0], 400)
        exists.return_value = True
        self.assertEqual(key(1)[0], 200)
        self.assertEqual(key(2, "0", "cc_other")[0], 200)

    def test_server_sequence_ordering_rejects_gaps_and_duplicates(self):
        sent = []

        def fake_tmux(*args, **kwargs):
            if args[0] == "send-keys":
                sent.append(args[-1])

        with patch.object(webui.tmuxio, "session_exists", return_value=True), \
             patch.object(webui.tmuxio, "is_shell", return_value=False), \
             patch.object(webui.tmuxio, "pane_path", return_value=None), \
             patch.object(webui.tmuxio, "_tmux", side_effect=fake_tmux), \
             patch.object(webui, "_any_running", return_value=False):
            src = "src-seq-test-1"
            c1, _ = webui._send_keys({"session": "cc_ord1", "text": "A", "enter": False,
                                      "input_source": src, "input_seq": 1})
            self.assertEqual(c1, 200)
            # Out-of-order seq=3 before seq=2 MUST be rejected with 409!
            c3_early, b3_early = webui._send_keys({"session": "cc_ord1", "key": "Enter",
                                                   "input_source": src, "input_seq": 3})
            self.assertEqual(c3_early, 409)
            self.assertEqual(sent, ["A"])

            # Duplicate seq=1 MUST be rejected with 409!
            c1_dup, _ = webui._send_keys({"session": "cc_ord1", "text": "A", "enter": False,
                                          "input_source": src, "input_seq": 1})
            self.assertEqual(c1_dup, 409)
            self.assertEqual(sent, ["A"])

            # Now seq=2 then seq=3 succeed in exact order
            c2, _ = webui._send_keys({"session": "cc_ord1", "text": "B", "enter": False,
                                      "input_source": src, "input_seq": 2})
            c3, _ = webui._send_keys({"session": "cc_ord1", "key": "Enter",
                                      "input_source": src, "input_seq": 3})
            self.assertEqual((c2, c3), (200, 200))
            self.assertEqual(sent, ["A", "B", "Enter"])

    def test_refused_b_blocks_subsequent_enter_and_concurrent_check_cannot_reorder(self):
        sent = []
        seen_b = threading.Event()
        release_b = threading.Event()

        def fake_is_shell(_sess):
            if threading.current_thread().name == "req-B":
                seen_b.set()
                release_b.wait(3)
                return False
            return False

        def fake_tmux(*args, **kwargs):
            if args[0] == "send-keys":
                sent.append(args[-1])

        with patch.object(webui.tmuxio, "session_exists", return_value=True), \
             patch.object(webui.tmuxio, "is_shell", side_effect=fake_is_shell), \
             patch.object(webui.tmuxio, "pane_path", return_value=None), \
             patch.object(webui.tmuxio, "_tmux", side_effect=fake_tmux), \
             patch.object(webui, "_any_running", return_value=False):
            src = "src-race-test-2"
            webui._send_keys({"session": "cc_ord2", "text": "A", "enter": False,
                              "input_source": src, "input_seq": 1})
            res = {}

            def run_b():
                res["B"] = webui._send_keys({"session": "cc_ord2", "text": "B", "enter": False,
                                             "input_source": src, "input_seq": 2})[0]

            def run_enter():
                res["Enter"] = webui._send_keys({"session": "cc_ord2", "key": "Enter",
                                                 "input_source": src, "input_seq": 3})[0]

            tb = threading.Thread(target=run_b, name="req-B")
            tb.start()
            te = threading.Thread(target=run_enter, name="req-Enter")
            try:
                self.assertTrue(seen_b.wait(3))
                te.start()
                time.sleep(0.05)
                # Even while B is in is_shell, Enter must NOT have overtaken B!
                self.assertEqual(sent, ["A"])
            finally:
                release_b.set()
                tb.join(3)
                if te.is_alive():
                    te.join(3)
            self.assertEqual(res.get("B"), 200)
            self.assertEqual(res.get("Enter"), 200)
            self.assertEqual(sent, ["A", "B", "Enter"])

    def test_slow_session_does_not_block_other_session(self):
        entered_a = threading.Event()
        release_a = threading.Event()
        b_done = threading.Event()

        def fake_is_shell(sess):
            if sess == "cc_slow_a":
                entered_a.set()
                release_a.wait(3)
            return False

        with patch.object(webui.tmuxio, "session_exists", return_value=True), \
             patch.object(webui.tmuxio, "is_shell", side_effect=fake_is_shell), \
             patch.object(webui.tmuxio, "pane_path", return_value=None), \
             patch.object(webui.tmuxio, "_tmux"), \
             patch.object(webui, "_any_running", return_value=False):
            ta = threading.Thread(target=lambda: webui._send_keys({"session": "cc_slow_a", "text": "A", "enter": False}))
            ta.start()
            self.assertTrue(entered_a.wait(3))

            def send_b():
                code, _ = webui._send_keys({"session": "cc_fast_b", "text": "B", "enter": False})
                if code == 200:
                    b_done.set()

            tb = threading.Thread(target=send_b)
            tb.start()
            self.assertTrue(b_done.wait(1.0), "Session B should not be blocked by slow session A")
            release_a.set()
            ta.join(3)
            tb.join(3)

    def test_refused_seq2_prevents_seq3_enter_even_if_client_sends_it(self):
        sent = []
        with patch.object(webui.tmuxio, "session_exists", return_value=True), \
             patch.object(webui.tmuxio, "is_shell", side_effect=[False, True, False]), \
             patch.object(webui.tmuxio, "pane_path", return_value=None), \
             patch.object(webui.tmuxio, "_tmux", side_effect=lambda *a, **k: sent.append(a[-1]) if a[0] == "send-keys" else None), \
             patch.object(webui, "_any_running", return_value=False):
            src = "src-refuse-chain"
            c1, _ = webui._send_keys({"session": "cc_ord3", "text": "A", "enter": False, "input_source": src, "input_seq": 1})
            c2, _ = webui._send_keys({"session": "cc_ord3", "text": "B", "enter": False, "input_source": src, "input_seq": 2})
            c3, b3 = webui._send_keys({"session": "cc_ord3", "key": "Enter", "input_source": src, "input_seq": 3})
            self.assertEqual(c1, 200)
            self.assertEqual(c2, 409)
            self.assertEqual(c3, 409)
            self.assertEqual(b3.get("code"), "out_of_order")
            self.assertEqual(sent, ["A"])


class MacWebUIAndPrivacyTests(unittest.TestCase):
    def test_m06_cli_default_claude_handles_equals_and_quotes(self):
        for defn, expected in (
            ('claude() { command claude --model=opus "$@"; }', "opus"),
            ('claude() { command claude --model "sonnet-4" "$@"; }', "sonnet-4"),
            ("claude() { command claude --model='fable-5' \"$@\"; }", "fable-5"),
        ):
            with self.subTest(defn=defn), \
                 patch.object(webui, "_shell_definition", return_value=defn), \
                 patch.object(webui.Path, "home", return_value=Path("/nonexistent-home-cc-test")):
                webui._CLI_DEFAULT.pop("claude", None)
                try:
                    self.assertEqual(webui._cli_default("claude"), expected)
                finally:
                    webui._CLI_DEFAULT.pop("claude", None)

    def test_m07_agy_ranking_supports_max_and_non_gemini_effort(self):
        listing = (
            "gemini-4-neon-xhigh\tNeon XHigh\n"
            "gemini-4-neon-max\tNeon Max\n"
            "gemini-4-neon\tNeon Base\n"
            "other-model-low\tOther Low\n"
            "other-model-max\tOther Max\n"
        )
        seen_stdin = []

        def fake_run(argv, **kw):
            seen_stdin.append((tuple(argv[:2]), kw.get("stdin")))
            if argv[:2] == ["agy", "models"]:
                return type("R", (), {"stdout": listing, "stderr": "", "returncode": 0})()
            if argv[:2] == ["agy", "--help"]:
                return type("R", (), {"stdout": "", "stderr": "--effort (low|medium|high|xhigh|max)\n", "returncode": 0})()
            raise FileNotFoundError(argv[0])

        with patch.object(webui.subprocess, "run", side_effect=fake_run), \
             patch.object(webui.shutil, "which", side_effect=lambda c: "/fake/" + c if c == "agy" else None), \
             patch.object(webui, "_claude_catalog", return_value={"models": [], "efforts": [], "best_model": "", "best_effort": "", "newest": [], "source": ""}), \
             patch.object(webui, "_codex_catalog", return_value={"models": [], "efforts": [], "best_model": "", "best_effort": "", "source": ""}), \
             patch.object(webui, "_cli_default", return_value=""), \
             patch.object(webui.modeldefaults, "load", return_value={}):
            cat = webui._catalog(refresh=True)["agy"]
        ids = [m["id"] for m in cat["models"]]
        self.assertEqual(ids[0], "gemini-4-neon-max")
        self.assertEqual(ids[1], "gemini-4-neon-xhigh")
        self.assertEqual(ids[2], "gemini-4-neon")
        self.assertLess(ids.index("other-model-max"), ids.index("other-model-low"))
        self.assertEqual(cat["best_model"], "gemini-4-neon-max")
        # M-08: stdin=DEVNULL set on agy models and agy --help
        for cmd, st in seen_stdin:
            self.assertEqual(st, webui.subprocess.DEVNULL, f"Missing stdin=DEVNULL on {cmd}")

    def test_m08_claude_effort_levels_uses_devnull(self):
        with patch.object(webui.subprocess, "run",
                          return_value=type("R", (), {"stdout": "--effort (low|high)", "stderr": "", "returncode": 0})()) as m:
            levels = webui._claude_effort_levels("/fake/claude")
            self.assertEqual(levels, ["low", "high"])
            self.assertEqual(m.call_args.kwargs.get("stdin"), webui.subprocess.DEVNULL)

    def test_m09_claude_cache_key_changes_when_static_binary_updates(self):
        with tempfile.TemporaryDirectory(prefix="cc-m09-") as d:
            exe = Path(d) / "cli.js"
            exe.write_text("v1", encoding="utf-8")
            k1 = webui._claude_cache_key(str(exe))
            exe.write_text("v2-longer-upgrade", encoding="utf-8")
            k2 = webui._claude_cache_key(str(exe))
            self.assertNotEqual(k1, k2)

    def test_m10_send_keys_records_canonical_workspace_instead_of_mutated_subdir(self):
        with tempfile.TemporaryDirectory(prefix="cc-m10-") as d:
            ws = Path(d).resolve()
            sub = ws / "nested" / "dir"
            sub.mkdir(parents=True)
            recorded = []
            with patch.object(webui.tmuxio, "session_exists", return_value=True), \
                 patch.object(webui.tmuxio, "is_shell", return_value=False), \
                 patch.object(webui.tmuxio, "pane_path", return_value=str(sub)), \
                 patch.object(webui.tmuxio, "_tmux"), \
                 patch.object(webui, "_any_running", return_value=False), \
                 patch.object(webui.ledger, "record", side_effect=lambda p, **kw: recorded.append(p)):
                code, _ = webui._send_keys({"session": "cc_m10", "key": "Enter", "workspace": str(ws)})
            self.assertEqual(code, 200)
            self.assertEqual(recorded, [ws])

    def test_p07_p08_m11_feedback_outside_repo_and_webui_privacy_clean(self):
        # Feedback default is NOT under repo ROOT
        self.assertFalse(webui._FEEDBACK.resolve().is_relative_to(webui.ROOT.resolve()))
        with tempfile.TemporaryDirectory(prefix="cc-fb-") as d:
            fb_file = Path(d) / "state" / "feedback.md"
            with patch.dict(webui.os.environ, {"COUNCIL_FEEDBACK_FILE": str(fb_file)}):
                code, res = webui._feedback_add({"text": "isolated feedback", "template": "a.toml", "workspace": d})
                self.assertEqual(code, 200)
                self.assertTrue(fb_file.is_file())
                self.assertEqual(res["total"], 1)
                listed = webui._feedback_list()
                self.assertEqual(listed["total"], 1)
                self.assertIn("isolated feedback", listed["tail"])
        # Privacy & OS-neutrality scrub in council/webui.py
        src = (PROJECT_ROOT / "council" / "webui.py").read_text(encoding="utf-8")
        self.assertNotRegex(src, r"[a-f0-9]{8,}__p[a-f0-9]{6,}")
        self.assertNotRegex(src, r"见记忆\s+\w+|必用\s*skills")
        self.assertIn("先跑测试再下结论", webui.PAGE)
        self.assertNotIn("打开工作区(Finder)", src)


if __name__ == "__main__":
    unittest.main(verbosity=2)

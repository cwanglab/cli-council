"""Regression cases confirmed on HEAD 0cbba2c by reading the code:

- a role switched to a fallback was launched with the bare command: no COUNCIL_EVENT_* prefix, so its hooks
  wrote nowhere and the event channel silently died (3-4; introduced in v0.16.0's _launch_role_session)
- a tmux session that vanished mid-turn was waited for a whole turn_timeout: capture returned "", and
  is_shell("") is never True (3-3)
- the event reader advanced its cursor to EOF and dropped a half-written last line for good (3-2)
- the page labelled a CLI's Stop event "已完成" (3-13)
- the checkpoint was written in place; a corrupt one read back as {} and a resume restarted from scratch (3-8)
- the global lock treated EPERM as "process gone" and let a second run start (3-9)
- a pointer resent after a rate-limit wait or an auto-compact did not say the turn had been interrupted (3-19)
- role names that are prefixes of each other collide under tmux's prefix-matching -t (3.8)
- the process-tree walk had no visited set, so a PID-reuse cycle looped forever (3-15)
No tmux, no CLI: capture / send_key / clock / notify / ps are patched.
"""
import inspect
import io
import sys
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from council import adapters, engine, events, tmuxio, webui
from tests.test_fixes_20260930 import CODEX_IDLE, FakeClock, Patched, make_engine


def _tmp(prefix: str, case: unittest.TestCase) -> Path:
    tmp = Path(tempfile.mkdtemp(prefix=prefix))
    case.addCleanup(lambda: subprocess.run(["rm", "-rf", str(tmp)]))
    return tmp


class Quiet(Patched):
    def setUp(self):
        self.clock = FakeClock()
        self.patch(engine, "_now", self.clock.now)
        self.patch(engine.time, "sleep", self.clock.sleep)
        self.patch(engine, "_notify", lambda *a, **k: None)
        self.patch(engine.ledger, "ensure_pane_log", lambda *a, **k: None)


class SwitchedRoleKeepsItsEventChannel(Quiet):
    def setUp(self):
        super().setUp()
        self.eng, self.role = make_engine("codex")
        for name in ("kill_session", "new_session"):
            self.patch(engine.tmuxio, name, lambda *a, **k: None)
        self.patch(engine.tmuxio, "is_shell", lambda s: False)
        self.eng._settle_launches = lambda roles, timeout=30.0: None
        self.eng._launch_role_session = engine.Engine._launch_role_session.__get__(self.eng)   # real one, all tmux calls stubbed
        self.typed = []
        self.patch(engine.tmuxio, "type_command", lambda s, line: self.typed.append(line))

    def test_the_line_typed_after_a_switch_carries_the_event_prefix(self):
        self.role.hooks_file = str(Path(self.eng.c.workspace) / ".council" / "hooks" / "claude-r.json")
        self.assertTrue(self.eng._switch_role(self.role, "claude:opus"))
        line = self.typed[-1]
        self.assertEqual(line, self.role.launch_line())
        self.assertIn("COUNCIL_EVENT_LOG=", line)
        self.assertIn("COUNCIL_ROLE=r", line)
        self.assertTrue(line.endswith(self.role.launch_command()))

    def test_census_every_launch_the_engine_types_uses_launch_line(self):
        calls = [ln.strip() for ln in inspect.getsource(engine).splitlines() if "tmuxio.type_command(" in ln]
        self.assertGreaterEqual(len(calls), 3)
        for call in calls:
            self.assertIn("launch_line()", call, call)
            self.assertNotIn("launch_command()", call, call)


class VanishedSessionIsNotWaitedFor(Quiet):
    def setUp(self):
        super().setUp()
        self.eng, self.role = make_engine("codex")
        self.role.event_log = ""
        self.exists = False
        self.eng._session_alive = lambda role: self.exists
        self.patch(engine.tmuxio, "capture", lambda *a, **k: CODEX_IDLE if self.exists else "")
        self.patch(engine.tmuxio, "is_shell", lambda s: False)
        self.report = _tmp("cc-gone1005-", self) / "r.report.md"

    def kinds(self):
        return [e["kind"] for e in self.eng.journal_events]

    def test_a_turn_whose_session_vanished_is_settled_as_dead_at_once(self):
        start = self.clock.t
        self.assertEqual(self.eng._await_completion(self.role, self.report, "CC-DONE-00000001"), "dead")
        self.assertLess(self.clock.t - start, 30, "not a turn_timeout later")
        self.assertIn("session_gone", self.kinds())

    def test_ensure_ready_relaunches_a_vanished_session(self):
        launched = []

        def relaunch(role, cmd):
            launched.append(cmd)
            self.exists = True
            return True
        self.eng._launch_role_session = relaunch
        self.eng.ensure_ready(self.role)                       # returns once the relaunched pane is idle
        self.assertEqual(launched, [self.role.launch_command()])
        gone = [e for e in self.eng.journal_events if e["kind"] == "session_gone"]
        self.assertTrue(gone and gone[0]["relaunch"])

    def test_ensure_ready_stops_with_a_reason_when_the_relaunch_fails(self):
        self.eng._launch_role_session = lambda role, cmd: False
        with self.assertRaises(engine.Stop) as cm:
            self.eng.ensure_ready(self.role)
        self.assertIn("重建失败", str(cm.exception))


class EventReaderKeepsAHalfWrittenLine(unittest.TestCase):
    def setUp(self):
        self.p = _tmp("cc-ev1005-", self) / "e.jsonl"
        self.r = events.Reader()

    def test_a_tail_cut_mid_write_is_read_once_it_is_complete(self):
        self.p.write_bytes(b'{"a": 1}\n{"b": 2')                   # second event still being written
        self.assertEqual(self.r.read_new(self.p), [{"a": 1}])
        with open(self.p, "ab") as f:
            f.write(b"00}\n")                                       # the rest of it arrives
        self.assertEqual(self.r.read_new(self.p), [{"b": 200}])
        self.assertEqual(self.r.read_new(self.p), [])

    def test_only_a_partial_line_returns_nothing_and_keeps_the_cursor(self):
        self.p.write_bytes(b'{"a":')
        self.assertEqual(self.r.read_new(self.p), [])
        self.p.write_bytes(b'{"a": 1}\n')
        self.assertEqual(self.r.read_new(self.p), [{"a": 1}])


class PageLabelDoesNotCallAStopDone(unittest.TestCase):
    def test_a_cli_stop_is_shown_as_stopped_not_finished(self):
        self.assertIn("done:'本轮已停'", webui.PAGE)
        self.assertNotIn("done:'已完成'", webui.PAGE)


class CheckpointIsAtomicAndACorruptOneRefusesToResume(unittest.TestCase):
    def setUp(self):
        self.eng, self.role = make_engine("codex")
        self.eng.state_dir.mkdir(parents=True, exist_ok=True)

    def test_save_renames_a_complete_file_into_place(self):
        self.eng.save_checkpoint(step=3, fi=1)
        names = sorted(p.name for p in self.eng.state_dir.iterdir())
        self.assertIn("state.json", names)
        self.assertNotIn("state.json.tmp", names)
        self.assertEqual(json.loads(self.eng.checkpoint_path.read_text())["step"], 3)

    def test_a_corrupt_checkpoint_refuses_to_resume_instead_of_restarting_silently(self):
        self.eng.checkpoint_path.write_text('{"step": 3, "turns_done": 9')     # cut mid-write
        with self.assertRaises(engine.Stop) as cm:
            self.eng.load_checkpoint()
        self.assertIn("损坏", str(cm.exception))

    def test_no_checkpoint_is_still_a_fresh_start(self):
        self.assertEqual(self.eng.load_checkpoint(), {})


class LockTreatsAnotherUsersProcessAsAlive(unittest.TestCase):
    def setUp(self):
        self.eng, self.role = make_engine("codex")
        # 0.16.31: one lock per workspace (LOCK_DIR/<workspace key>); the old machine-wide file is only read
        root = _tmp("cc-lock1005-", self)
        self.old = root / ".council-running"
        self.lock = root / ".council-running.d" / engine.ws_key(self.eng.c.workspace)
        self.lock.parent.mkdir()
        for name, value in (("GLOBAL_LOCK", self.old), ("LOCK_DIR", self.lock.parent)):
            p = mock.patch.object(engine.Engine, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_eperm_means_alive_so_a_second_run_is_refused(self):
        for lock in (self.lock, self.old):               # this workspace's lock; an old engine's lock without a workspace
            with self.subTest(lock=lock.name):
                lock.write_text("4242 someone-elses-run\n")
                with mock.patch.object(engine.os, "kill", side_effect=PermissionError):
                    with self.assertRaises(engine.Stop) as cm:
                        self.eng._acquire_global_lock()
                self.assertIn("正在进行", str(cm.exception))
                self.assertTrue(lock.read_text().startswith("4242 "), "the other run's lock is left alone")
                lock.unlink()

    def test_esrch_means_dead_so_a_stale_lock_is_replaced(self):
        self.lock.write_text("4242 old-run\n")
        self.old.write_text("4243 older-run\n")
        with mock.patch.object(engine.os, "kill", side_effect=ProcessLookupError):
            self.eng._acquire_global_lock()
        self.assertTrue(self.lock.read_text().startswith(f"{os.getpid()} "))
        self.eng._release_global_lock()
        self.assertFalse(self.lock.exists())


class ResentPointerSaysTheTurnWasInterrupted(Quiet):
    def test_after_an_auto_compact_the_pointer_comes_back_with_the_note(self):
        eng, role = make_engine("codex")
        role.event_log = ""
        self.patch(engine.tmuxio, "is_shell", lambda s: False)
        self.patch(engine.tmuxio, "dispatch_line", lambda *a, **k: None)
        from tests.test_fixes_20260930 import mock_pane
        mock_pane(self, "codex")
        state = {"phase": "compact"}
        self.patch(engine.tmuxio, "capture",
                   lambda *a, **k: CODEX_IDLE + ("\n" if state["phase"] == "compact" else "\nCC-DONE-0000abcd\n"))
        ad = adapters.get("codex")
        self.patch(ad, "needs_compact", lambda s: ("上下文告急", "/compact") if self.clock.t < 1008 else None)
        resent = []

        def dispatch(role, pointer, **ev):
            resent.append((pointer, ev))
            state["phase"] = "done"
            return True
        eng._dispatch = dispatch
        status = eng._await_completion(role, _tmp("cc-note1005-", self) / "r.md", "CC-DONE-0000abcd",
                                       pointer="[cli-council r1/r] Read the file x and follow it")
        self.assertEqual(status, "ok")
        self.assertEqual(len(resent), 1)
        self.assertGreaterEqual(self.clock.t, 1008)
        self.assertTrue(resent[0][0].endswith(engine._RESUME_NOTE), resent[0][0])
        self.assertEqual(resent[0][1], {"after_compact": True})
        self.assertIn("先检查哪些步骤已完成", engine._RESUME_NOTE)

    def test_unconfirmed_compact_timeout_asks_once_and_can_be_stopped(self):
        from tests.test_fixes_20260930 import mock_pane
        mock_pane(self, "codex")
        eng, role = make_engine("codex")
        role.event_log = ""
        self.patch(engine.tmuxio, "is_shell", lambda *a: False)
        self.patch(engine.tmuxio, "capture", lambda *a, **k: CODEX_IDLE)
        compact = mock.Mock()
        self.patch(engine.tmuxio, "dispatch_line", compact)
        self.patch(adapters.get("codex"), "needs_compact", lambda s: ("full", "/compact"))
        eng._dispatch = mock.Mock(return_value=True)
        eng._pause_for_decision = mock.Mock(return_value={"choice": "stop", "value": ""})
        eng.stop_requested = lambda: self.clock.t >= 1125
        with self.assertRaisesRegex(engine.Stop, "user stop"):
            eng._await_completion(role, _tmp("cc-compact-", self) / "r.md", "CC-DONE-0000abcd", "pointer")
        eng._dispatch.assert_not_called()
        compact.assert_called_once()
        eng._pause_for_decision.assert_called_once()
        self.assertEqual(self.clock.t, 1120)

    def test_the_rate_limit_resend_uses_the_same_note(self):
        src = inspect.getsource(engine.Engine._await_completion)
        self.assertEqual(src.count("pointer + _RESUME_NOTE"), 2, "both resend sites")


class RoleNamesThatArePrefixesAreRefused(unittest.TestCase):
    def load(self, *names):
        tmp = _tmp("cc-names1005-", self)
        body = 'task = "t"\n[council]\n' + "".join(f'[[roles]]\nname = "{n}"\ncli = "echo"\n' for n in names)
        (tmp / "t.toml").write_text(body)
        return engine.load(tmp / "t.toml", workspace=tmp / "ws")

    def test_lead_and_leader_cannot_coexist(self):
        with self.assertRaises(ValueError) as cm:
            self.load("lead", "leader")
        self.assertIn("互为前缀", str(cm.exception))

    def test_distinct_names_still_load(self):
        council, _ = self.load("lead", "editor")
        self.assertEqual(council.order, ["lead", "editor"])


class ProcessTreeWalkSurvivesACycle(unittest.TestCase):
    def test_a_pid_reuse_cycle_terminates(self):
        ps = "100 1 bash\n200 100 node\n100 200 codex\n"         # 100's parent listed as 200: a cycle
        with mock.patch.object(tmuxio.subprocess, "run", return_value=SimpleNamespace(stdout=ps.encode())):
            self.assertEqual(tmuxio._descendant_comms(1), ["bash", "node"])


if __name__ == "__main__":
    unittest.main()


class TerminalRepliesAreNotKeystrokes(unittest.TestCase):
    """2026-10-05: opening the page POSTed xterm's automatic answers to the CLIs' terminal queries
    ("[?1;2c", "]11;rgb:…\\") to every session as typed text, 24 per page load."""

    def setUp(self):
        self.sent = []
        for target, name, value in ((webui.tmuxio, "session_exists", lambda *a, **k: True),
                                    (webui, "_any_running", lambda *a, **k: False),
                                    (webui.tmuxio, "is_shell", lambda *a, **k: False),
                                    (webui.tmuxio, "pane_path", lambda *a, **k: ""),
                                    (webui.tmuxio, "_tmux", lambda *a, **k: self.sent.append(a))):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_replies_are_swallowed_server_side(self):
        for reply in ("[?1;2c", "[>0;276;0c", "[24;80R", "]10;rgb:c9c9/d4d4/dcdc\\", "]11;rgb:0b0b/0f0f/1212\\"):
            code, j = webui._send_keys({"session": "ccabcdef_r", "text": reply, "enter": False})
            self.assertEqual((code, j.get("ok"), bool(j.get("ignored"))), (200, True, True), reply)
        self.assertEqual(self.sent, [], "nothing reached tmux")

    def test_a_person_s_text_still_goes_through(self):
        code, j = webui._send_keys({"session": "ccabcdef_r", "text": "y", "enter": False})
        self.assertEqual((code, j.get("ok")), (200, True))
        self.assertEqual(self.sent[0][:4], ("send-keys", "-t", "ccabcdef_r", "-l"))
        self.assertEqual(self.sent[0][4], "y")


class LiveRunIsVisibleFromAnyWorkspace(unittest.TestCase):
    """The page said "未开始" for ~10 s after opening while a run was live (its workspace not selected yet)."""

    def setUp(self):
        self.root = _tmp("cc-live1005-", self)
        p = mock.patch.object(webui, "ROOT", self.root)
        p.start()
        self.addCleanup(p.stop)

    def test_a_three_field_lock_tells_the_workspace(self):
        (self.root / ".council-running").write_text(f"{os.getpid()} 20261005-000000-abcdef /home/x/ws with space\n")
        self.assertEqual(webui._lock_info(), {"run_id": "20261005-000000-abcdef", "workspace": "/home/x/ws with space"})
        self.assertEqual(webui._lock_run_id(), "20261005-000000-abcdef")

    def test_an_old_two_field_lock_still_works(self):
        (self.root / ".council-running").write_text(f"{os.getpid()} 20261005-000000-abcdef\n")
        self.assertEqual(webui._lock_info(), {"run_id": "20261005-000000-abcdef", "workspace": None})

    def test_a_dead_holder_is_no_live_run(self):
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        (self.root / ".council-running").write_text(f"{p.pid} 20261005-000000-abcdef /x\n")
        self.assertIsNone(webui._lock_info())

    def test_api_state_carries_it(self):
        (self.root / ".council-running").write_text(f"{os.getpid()} 20261005-000000-abcdef /x\n")
        (self.root / "templates").mkdir()
        s = webui._state(self.root / "some-other-ws")
        # 0.16.31: a run in another workspace no longer makes this one busy; the page learns of it from "elsewhere"
        self.assertEqual(s["elsewhere"], [{"run_id": "20261005-000000-abcdef", "workspace": "/x"}])
        self.assertEqual((s["live"], s["running"]), (None, False))
        self.assertEqual(s["progress"]["state"], "none")
        s = webui._state(Path("/x"))
        self.assertEqual(s["live"], {"run_id": "20261005-000000-abcdef", "workspace": "/x"})
        self.assertEqual((s["running"], s["elsewhere"]), (True, []))


class PageLearnsTheServerVersion(unittest.TestCase):
    """2026-10-05: the user watched a tab that had frozen at 01:40 (old page code, polling starved) and read it as
    "still running" at 01:46. /api/state now carries the server version; the page reloads itself when it changes."""

    def test_api_state_carries_the_version(self):
        from council import __version__
        root = _tmp("cc-ver1005-", self)
        (root / "templates").mkdir()
        with mock.patch.object(webui, "ROOT", root):
            self.assertEqual(webui._state(root / "ws")["version"], __version__)

    def test_the_page_reloads_on_a_version_change(self):
        self.assertIn("if(s.version!==SERVER_VER)", webui.PAGE)
        self.assertIn("location.reload()", webui.PAGE)


class LiveStreamsPerBrowserAreCapped(unittest.TestCase):
    """2026-10-05 02:00: the user's tab still ran pre-0.16.0 page code and held 6 live streams after the server
    restart; a browser gives one host 6 connections, so that tab's button clicks and status polls never left the
    browser ("这三个按键是废的吗", "我只看到了空闲"). The server now admits at most _MAX_STREAMS_PER_CLIENT streams
    per client address; the next one gets 503 at once (no tmux attach), and both old and new page code tear that
    terminal down into the polling mirror when its EventSource closes."""

    def setUp(self):
        self.gate = threading.Event()
        self.started = threading.Semaphore(0)

        def fake_stream(session, socket=None, client_fd=None):
            yield ("meta", {"cols": 80, "rows": 24})
            self.started.release()
            self.gate.wait(10)
            yield ("exit", "test over")

        for target, name, value in ((webui, "_term_stream_events", fake_stream),
                                    (webui.tmuxio, "session_exists", lambda *a, **k: True)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.gate.set)
        self.addCleanup(webui._STREAM_CLIENTS.clear)

    def handler(self, client: str, wfile=None):
        h = object.__new__(webui.Handler)
        h.path = "/api/term/stream?session=cctest01_echo"
        h.client_address = (client, 40000)
        h.headers = {}
        h.rfile, h.wfile = io.BytesIO(), (wfile if wfile is not None else io.BytesIO())
        h.codes = []
        h.send_response = lambda code, *a: h.codes.append(code)
        h.send_header = lambda *a: None
        h.end_headers = lambda: None
        return h

    def stream(self, client: str):
        h = self.handler(client)
        h.do_GET()
        return h.codes[0], h.wfile.getvalue()

    def test_the_next_stream_from_one_browser_is_refused_and_slots_come_back_when_streams_end(self):
        cap = webui._MAX_STREAMS_PER_CLIENT
        self.assertLessEqual(cap, 4, "a browser has 6 connections per host; at least 2 must stay free for polling")
        results, threads = {}, []
        for i in range(cap):
            t = threading.Thread(target=lambda i=i: results.__setitem__(i, self.stream("127.0.0.1")), daemon=True)
            t.start()
            threads.append(t)
        for _ in range(cap):
            self.assertTrue(self.started.acquire(timeout=5), "an admitted stream did not start")
        code, body = self.stream("127.0.0.1")                 # one more from the same browser: refused at once
        self.assertEqual(code, 503)
        self.assertIn("实时流", json.loads(body)["error"])
        self.assertEqual(webui._STREAM_CLIENTS, {"127.0.0.1": cap})
        other = threading.Thread(target=lambda: results.__setitem__("other", self.stream("127.0.0.2")), daemon=True)
        other.start()                                          # another browser is not affected
        self.assertTrue(self.started.acquire(timeout=5), "the other client's stream did not start")
        self.gate.set()
        for t in threads + [other]:
            t.join(5)
        self.assertEqual({k: v[0] for k, v in results.items()}, {**{i: 200 for i in range(cap)}, "other": 200})
        self.assertEqual(webui._STREAM_CLIENTS, {}, "every finished stream gave its slot back")
        code, body = self.stream("127.0.0.1")                 # and the browser can open one again
        self.assertEqual(code, 200)
        self.assertIn(b"event: exit", body)

    def test_a_stream_whose_browser_went_away_gives_its_slot_back(self):
        class Dead(io.BytesIO):
            def write(self, data):
                raise BrokenPipeError

        self.gate.set()
        h = self.handler("127.0.0.1", wfile=Dead())
        h.do_GET()
        self.assertEqual(h.codes, [200])
        self.assertEqual(webui._STREAM_CLIENTS, {})

    def test_a_proxied_browser_is_counted_by_its_forwarded_address(self):
        self.gate.set()
        h = self.handler("127.0.0.1")
        h.headers = {"X-Forwarded-For": "192.0.2.7, 127.0.0.1"}
        seen = []
        with mock.patch.object(webui, "_stream_admit", side_effect=lambda c: seen.append(c) or True):
            h.do_GET()
        self.assertEqual(seen, ["192.0.2.7"])


class PlanningIsNotAStoppedRun(unittest.TestCase):
    """2026-10-05 15:28: the user clicked 「让 coordinator 起草模板」; the planner makes a run directory of its own
    (plan.prompt.md + status.txt, no journal), which is now the newest one, so the page said
    「■ 已停止(进程已退出,没有记录停止原因)」 while the coordinator was busy drafting.
    A planning directory is never a council run: progress skips it and, while the planner is alive, reports
    state "planning" with the coordinator as the active role; once the draft is written the previous run shows again."""

    def setUp(self):
        self.root = _tmp("cc-plan1005-", self)
        self.ws = self.root / "ws"
        cdir = self.ws / ".council"
        real = cdir / "runs" / "20261005-010000-aaaaaa"
        real.mkdir(parents=True)
        (real / "state.json").write_text(json.dumps({"step": 36, "fi": 18, "turns_done": 51, "template": "x.toml"}))
        (real / "journal.jsonl").write_text(json.dumps({"kind": "run_start", "t": 1.0}) + "\n"
                                             + json.dumps({"kind": "converged", "step": 36, "t": 2.0}) + "\n")
        plan = cdir / "runs" / "20261005-020000-bbbbbb"        # newer name, planner's own directory
        plan.mkdir()
        (plan / "plan.prompt.md").write_text("# cli-council 规划任务 …")
        (plan / "status.txt").write_text("[15:28:39] → planner (claude) drafting template …\n")
        self.log = cdir / "web-20261005-152839-plan.log"
        self.log.write_text("[15:28:39] → planner (claude) drafting template …\n")
        plans = self.root / "plans.jsonl"
        # three hours old: young enough for _plans() (which drops records older than 3 days) and old enough to count as
        # stale (_PLANNING_STALE_S = 2 h) once no live process vouches for it. A fixed epoch here (1791210519 = 2026-10-05)
        # made the first test start failing on 2026-10-08 (self-review that day).
        plans.write_text(json.dumps({"log": str(self.log), "workspace": str(self.ws), "draft": "draft-152839.toml",
                                     "t": time.time() - 3 * 3600}) + "\n")
        (self.root / "templates").mkdir()
        for target, name, value in ((webui, "ROOT", self.root), (webui, "_PLANS", plans),
                                    (webui, "_procs", {str(self.ws): SimpleNamespace(poll=lambda: None)})):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_the_planner_directory_is_skipped_and_the_page_says_planning(self):
        self.assertEqual(webui._live_run_dir(self.ws).name, "20261005-010000-aaaaaa", "a plan directory is not a run")
        p = webui._progress(self.ws)
        self.assertEqual(p["state"], "planning")
        self.assertEqual(p["role"], "_coordinator")
        self.assertEqual(p["draft"], "draft-152839.toml")
        self.assertEqual(p["run_id"], "20261005-010000-aaaaaa")
        self.assertIn("planning:", webui.PAGE)
        self.assertIn("起草", webui.PAGE)

    def test_once_the_draft_is_written_the_previous_run_shows_again(self):
        self.log.write_text(self.log.read_text() + "[15:40:01] ✓ 草稿已生成: /x/templates/draft-152839.toml\ndraft: draft-152839.toml\n")
        p = webui._progress(self.ws)
        self.assertEqual((p["state"], p["run_id"], p.get("turns_done")), ("done", "20261005-010000-aaaaaa", 51))

    def test_a_dead_planner_with_a_stale_log_is_not_reported_as_planning(self):
        with mock.patch.object(webui, "_procs", {}):          # the record is 3 h old (setUp) and nothing vouches for it
            self.assertEqual(webui._progress(self.ws)["state"], "done")


class ResumeOfferDisappearsTheMomentARunConverges(unittest.TestCase):
    """Real-server echo walk 2026-10-05 21:10: the pill said ✅ 完成 while 「继续上次未完成」 was still shown, because
    _resumable kept a 5 s cache. The cache is now also keyed by the newest run's journal/state mtimes."""

    def setUp(self):
        self.root = _tmp("cc-resum1005-", self)
        self.ws = self.root / "ws"
        self.run = self.ws / ".council" / "runs" / "20261005-210000-abcdef"
        self.run.mkdir(parents=True)
        (self.run / "state.json").write_text(json.dumps({"step": 2, "fi": 2, "turns_done": 3, "template": "x.toml"}))
        self.journal = self.run / "journal.jsonl"
        self.journal.write_text(json.dumps({"kind": "run_start", "t": 1.0}) + "\n"
                                + json.dumps({"kind": "run_stop", "reason": "user stop", "t": 2.0}) + "\n")
        p = mock.patch.object(webui, "ROOT", self.root)
        p.start()
        self.addCleanup(p.stop)
        webui._RESUMABLE_CACHE.clear()
        self.addCleanup(webui._RESUMABLE_CACHE.clear)

    def test_converging_invalidates_the_cached_offer_at_once(self):
        self.assertEqual(webui._resumable(self.ws)["run_id"], "20261005-210000-abcdef")
        with open(self.journal, "a") as f:
            f.write(json.dumps({"kind": "converged", "step": 3, "t": 3.0}) + "\n")
        os.utime(self.journal, ns=(os.stat(self.journal).st_atime_ns, os.stat(self.journal).st_mtime_ns + 1_000_000))
        self.assertIsNone(webui._resumable(self.ws), "no 5 s window: the offer is gone as soon as the journal changed")
        self.assertEqual(webui._progress(self.ws)["state"], "done")

    def test_an_unchanged_run_still_hits_the_cache(self):
        first = webui._resumable(self.ws)
        with mock.patch.object(webui, "_run_sig", wraps=webui._run_sig) as sig:
            self.assertEqual(webui._resumable(self.ws), first)
            self.assertEqual(sig.call_count, 1)
        self.assertEqual(len(webui._RESUMABLE_CACHE), 1)


class BetweenTwoDispatchesTheBarStillSaysRunning(unittest.TestCase):
    """Real-server walk 2026-10-05 21:31: pill ▶ 运行中, progress bar 「■ 已停止 · run … · 已用 2 turn」 — between a turn's
    end and the next dispatch (ban-safety gap, coordinator deciding) progress has no active role, and the bar fell into
    the stopped branch. Also: after 「提高硬顶并继续」 the confirmation was replaced by 「模板在磁盘上被更新了」."""

    def test_the_page_has_a_running_without_role_branch_before_the_stopped_one(self):
        page = webui.PAGE
        i_between = page.index("两次派发之间(防封间隔 / coordinator 在决定下一步)")
        i_stopped = page.index("'■ 已停止'+(p.stop_reason")
        self.assertLess(i_between, i_stopped)
        self.assertIn("} else if(here){", page)

    def test_the_decision_confirmation_survives_the_template_reload(self):
        page = webui.PAGE
        body = page[page.index("async function decide("):page.index("async function openTerm(")]
        self.assertIn("await tickState();", body)
        before, after = body.split("await tickState();", 1)
        self.assertEqual(before.count("UI.text($('err'),msg);"), 1)
        self.assertEqual(after.count("UI.text($('err'),msg);"), 1, "confirmation restored after reload")


class RealCliConfirmIsOnByDefault(unittest.TestCase):
    """2026-10-06: the third pass sat unstarted overnight because 「确认驱动真实 CLI」 was unticked and 启动 then does
    nothing visible. For this user every start is a real start; only all-echo self-test templates and Dry-run do not
    need the box. It is now checked by default and the choice is remembered (localStorage cc_confirm)."""

    def test_the_box_is_checked_and_remembered(self):
        page = webui.PAGE
        self.assertIn('<input type="checkbox" id="ok" checked>', page)
        self.assertIn("$('ok').checked=lsGet('cc_confirm',true)", page)
        self.assertIn("lsSet('cc_confirm',$('ok').checked)", page)

    def test_the_server_still_refuses_an_unconfirmed_real_start(self):
        # the page default changed, not the server's guard: API callers must still say so
        root = _tmp("cc-confirm1006-", self)
        (root / "templates").mkdir()
        (root / "templates" / "real.toml").write_text(
            'task = "t"\n[council]\nworkspace = "./ws"\norder = ["a"]\n[[roles]]\nname = "a"\ncli = "claude"\nprompt = "p"\n')
        with mock.patch.object(webui, "ROOT", root), mock.patch.object(webui, "_any_running", lambda *a, **k: False):
            code, body = webui._start_run({"template": "real.toml", "task": "t", "workspace": str(root / "ws")})
        self.assertEqual(code, 400)
        self.assertIn("确认", body.get("error", ""))


class AgyWithABackgroundTaskIsStillReady(unittest.TestCase):
    """2026-10-06 15:27, third pass of a long run, step 11: "scout: not ready within 120.0s" twice, run stopped. scout (agy) had
    left a `tail -f` running as an agy background task, so its footer read "Gemini 3.1 Pro · high · 1 task(s) · /tasks"
    and the ready rule (footer must end in "· high") never matched. Captured screen: tests/fixtures/agy-background-task-2026-10-06.txt."""

    FIX = Path(__file__).resolve().parent / "fixtures" / "agy-background-task-2026-10-06.txt"

    def test_the_task_counter_in_the_footer_does_not_hide_readiness(self):
        ad = adapters.get("agy")
        screen = self.FIX.read_text()
        self.assertTrue(ad.is_ready(screen))
        self.assertTrue(ad.is_ready("? for shortcuts            Gemini 3.8 Flash · high\n"), "the plain footer still matches")
        self.assertFalse(ad.is_ready(screen + "\n⠋ Thinking… (esc to interrupt)\n"), "busy still wins")

    def test_a_footer_that_is_not_agy_s_is_still_not_ready(self):
        self.assertFalse(adapters.get("agy").is_ready("$ \n"))


class AClosedBrowserFreesItsStreamAtOnce(unittest.TestCase):
    """Real server probe after the cap (2026-10-05 02:16): four curl streams closed, yet the next request still got 503
    and four read-only attach clients lingered — the generator only noticed the dead socket at the next 15 s heartbeat
    write. It now watches the client socket too: an SSE client never sends a byte after its request, so readability
    means it went away. No tmux: the attach command is replaced by a sleeping process on the same pty."""

    def test_the_generator_ends_within_a_second_of_the_client_closing(self):
        import socket as _socket
        import time as _time
        real = subprocess.Popen

        def fake_popen(cmd, **kw):
            self.assertEqual(cmd[:4], ["tmux", "-L", "unused", "attach-session"])
            return real(["sleep", "30"], **kw)

        quiet = SimpleNamespace(Popen=fake_popen, TimeoutExpired=subprocess.TimeoutExpired)
        a, b = _socket.socketpair()
        self.addCleanup(a.close)
        with mock.patch.object(webui, "subprocess", quiet), mock.patch.object(webui, "_pane_dims", lambda *_: (80, 24)):
            gen = webui._term_stream_events("cctest01_echo", socket="unused", client_fd=a.fileno())
            self.assertEqual(next(gen)[0], "meta")
            b.close()                                   # the browser closed the tab / reloaded
            t0 = _time.monotonic()
            self.assertEqual(list(gen), [], "nothing more is sent to a client that went away")
            self.assertLess(_time.monotonic() - t0, 2.0, "ended without waiting for the 15 s heartbeat")

    def test_without_a_client_socket_the_heartbeat_still_drives_the_loop(self):
        real = subprocess.Popen
        quiet = SimpleNamespace(Popen=lambda cmd, **kw: real(["sleep", "30"], **kw),
                                TimeoutExpired=subprocess.TimeoutExpired)
        with mock.patch.object(webui, "subprocess", quiet), mock.patch.object(webui, "_pane_dims", lambda *_: (80, 24)), \
                mock.patch.object(webui, "_STREAM_HEARTBEAT_S", 0.2):
            gen = webui._term_stream_events("cctest01_echo", socket="unused")
            self.assertEqual(next(gen)[0], "meta")
            self.assertEqual(next(gen), ("ping", b""))
            gen.close()

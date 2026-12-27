"""Regressions for the 2026-09-23 Linux-branch fixes.

Every test works in a temporary directory. The real global run lock
(<repo>/.council-running) is never read or written: webui.ROOT is pointed at a
temporary root for the duration of each test.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path

from council import webui


def _dead_pid() -> int:
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


class ProgressOnlyForLiveRun(unittest.TestCase):
    """_progress must not report a running or waiting role for a run no engine is driving."""

    def setUp(self):
        tmp = Path(tempfile.mkdtemp(prefix="cc-fix0923-"))
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(tmp)]))
        self.root, self.ws = tmp / "root", tmp / "ws"
        self.root.mkdir()
        self._saved_root = webui.ROOT
        webui.ROOT = self.root
        self.addCleanup(setattr, webui, "ROOT", self._saved_root)

    def make_run(self, run_id: str, events: list[dict], ws: Path | None = None) -> Path:
        run = (ws or self.ws) / ".council" / "runs" / run_id
        run.mkdir(parents=True)
        (run / "state.json").write_text(json.dumps({"step": 3, "fi": 2, "template": "/x/templates/demo.toml"}))
        (run / "journal.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
        return run

    def lock(self, pid: int, run_id: str):
        (self.root / ".council-running").write_text(f"{pid} {run_id}\n")

    def unfinished_dispatch(self):
        return [{"kind": "dispatch", "role": "author", "round": 3, "t": time.time() - 3 * 3600}]

    def test_engine_killed_mid_turn_reports_no_role(self):
        self.make_run("20260923-100000-dead01", self.unfinished_dispatch())
        p = webui._progress(self.ws)
        self.assertEqual(p.get("run_id"), "20260923-100000-dead01")
        self.assertEqual(p.get("step"), 3, "step and run id are still shown for the idle progress bar")
        for k in ("role", "elapsed", "since", "waiting"):
            self.assertNotIn(k, p, k)

    def test_lock_left_by_a_dead_engine_reports_no_role(self):
        self.make_run("20260923-100000-dead02", self.unfinished_dispatch())
        self.lock(_dead_pid(), "20260923-100000-dead02")
        self.assertNotIn("role", webui._progress(self.ws))

    def test_live_engine_reports_the_running_role(self):
        self.make_run("20260923-100000-live01", self.unfinished_dispatch())
        self.lock(os.getpid(), "20260923-100000-live01")
        p = webui._progress(self.ws)
        self.assertEqual(p.get("role"), "author")
        self.assertGreaterEqual(p.get("elapsed"), 3 * 3600 - 5)

    def test_waiting_is_reported_only_while_the_run_is_live(self):
        events = self.unfinished_dispatch() + [{"kind": "waiting_human", "role": "author"}]
        self.make_run("20260923-100000-wait01", events)
        self.assertNotIn("waiting", webui._progress(self.ws))
        self.lock(os.getpid(), "20260923-100000-wait01")
        self.assertEqual(webui._progress(self.ws).get("waiting"), "author")

    def test_a_run_live_in_another_workspace_does_not_light_up_this_one(self):
        other = self.ws.parent / "other"
        self.make_run("20260923-100000-here01", self.unfinished_dispatch())
        self.make_run("20260923-100000-there1", self.unfinished_dispatch(), ws=other)
        self.lock(os.getpid(), "20260923-100000-there1")
        self.assertNotIn("role", webui._progress(self.ws))
        self.assertEqual(webui._progress(other).get("role"), "author")

    def test_live_run_dir_still_prefers_the_locked_run_over_a_newer_decoy(self):
        old = self.make_run("20260923-090000-resume", self.unfinished_dispatch())
        self.make_run("20260923-230000-decoy1", [])
        self.lock(os.getpid(), old.name)
        self.assertEqual(webui._live_run_dir(self.ws), old)
        self.lock(_dead_pid(), old.name)
        self.assertEqual(webui._live_run_dir(self.ws).name, "20260923-230000-decoy1")


class AgentStateKeepsHookVerdict(unittest.TestCase):
    """A screen reading that merely agrees must not overwrite what a hook reported."""

    class FakeAdapter:                          # 与 adapters.Adapter 同一组接口
        import re as _re
        busy_re = _re.compile("BUSY")
        waiting_re = _re.compile("WAIT")

        @staticmethod
        def dismissable(scr):
            return None

        @staticmethod
        def is_waiting_human(scr):
            return "WAIT" in scr

        @staticmethod
        def is_ready(scr):
            return "READY" in scr

    def setUp(self):
        from types import SimpleNamespace
        tmp = Path(tempfile.mkdtemp(prefix="cc-agent0923-"))
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(tmp)]))
        self.log = tmp / "events.jsonl"
        self.log.touch()
        self.role = SimpleNamespace(session="cctest_agent_" + tmp.name, cli="claude", event_log=str(self.log))
        self.addCleanup(webui._AGENT_STATE.pop, self.role.session, None)
        self.screen = "READY"
        for mod, name, fake in ((webui.tmuxio, "session_exists", lambda s, *a, **k: True),
                                (webui.tmuxio, "capture", lambda s, *a, **k: self.screen),
                                (webui.adapters, "get", lambda cli: self.FakeAdapter)):
            self.addCleanup(setattr, mod, name, getattr(mod, name))
            setattr(mod, name, fake)

    def emit(self, name: str, **payload):
        with self.log.open("a") as f:
            f.write(json.dumps({"role": "author", "cli": "claude", "t": time.time(),
                                "payload": {"hook_event_name": name, **payload}}) + "\n")

    def test_done_survives_an_agreeing_idle_screen(self):
        self.emit("Stop", last_assistant_message="报告已写好")
        first = webui._agent_state(self.role)
        self.assertEqual((first["state"], first["source"]), ("done", "hook"))
        time.sleep(0.01)
        again = webui._agent_state(self.role)            # 没有新事件,屏上是空闲提示符
        self.assertEqual((again["state"], again["source"]), ("done", "hook"))
        self.assertEqual(again["since"], first["since"], "the verdict did not change, so neither does since")
        self.assertGreater(again["seen"], first["seen"], "agreeing screen evidence still counts as fresh")
        self.assertEqual(again["last"], "报告已写好")

    def test_contradicting_screen_still_wins(self):
        self.emit("Stop")
        webui._agent_state(self.role)
        self.screen = "BUSY"                               # hook 漏报了新一轮的开始
        st = webui._agent_state(self.role)
        self.assertEqual((st["state"], st["source"]), ("working", "screen"))

    def test_waiting_reported_by_a_hook_stays_attributed_to_it(self):
        self.emit("Notification", notification_type="permission_prompt", message="Allow Bash?")
        self.screen = "WAIT"
        webui._agent_state(self.role)
        st = webui._agent_state(self.role)
        self.assertEqual((st["state"], st["source"]), ("waiting", "hook"))

    def test_without_a_hook_channel_the_screen_decides(self):
        self.role.event_log = ""
        st = webui._agent_state(self.role)
        self.assertEqual((st["state"], st["source"]), ("idle", "screen"))


@unittest.skipUnless(shutil.which("tmux"), "tmux is required")
class LiveTerminalShowsEveryPaneRow(unittest.TestCase):
    """Real tmux on a private socket, session built by the production new_session()."""

    ROWS = 24

    def setUp(self):
        self.socket = "cctest" + uuid.uuid4().hex[:8]
        self.assertNotEqual(self.socket, webui.tmuxio.SOCKET)
        self.addCleanup(subprocess.run, ["tmux", "-L", self.socket, "kill-server"], capture_output=True)
        webui.tmuxio.new_session("rows", ["bash"], "/tmp", width=80, height=self.ROWS, socket=self.socket)
        self.addCleanup(setattr, webui, "_STREAM_HEARTBEAT_S", webui._STREAM_HEARTBEAT_S)
        webui._STREAM_HEARTBEAT_S = 0.3          # 没有新输出时别让 next() 等满 15 秒

    def tmux(self, *args):
        return subprocess.run(["tmux", "-L", self.socket, *args], check=True, capture_output=True, text=True).stdout

    def fill_pane(self):
        """Number every pane row; end on `sleep` so no prompt scrolls row 1 away."""
        self.tmux("send-keys", "-t", "rows",
                  f"clear; for i in $(seq -w 1 {self.ROWS - 1}); do echo ROW$i; done; printf ROW{self.ROWS}; sleep 60", "Enter")
        want = {f"{i:02d}" for i in range(1, self.ROWS + 1)}
        for _ in range(50):
            if set(re.findall(r"ROW(\d\d)", self.tmux("capture-pane", "-p", "-t", "rows"))) == want:
                return want
            time.sleep(0.1)
        self.fail("precondition: the pane never showed all numbered rows")

    def stream_rows(self):
        gen = webui._term_stream_events("rows", socket=self.socket)
        _, meta = next(gen)
        buf, deadline = b"", time.time() + 3
        while time.time() < deadline:
            kind, payload = next(gen)
            if kind == "data":
                buf += payload
            if kind == "exit":
                break
        gen.close()
        return meta, set(re.findall(r"ROW(\d\d)", buf.decode("utf-8", "replace")))

    def check(self, status: str, bar: int):
        self.tmux("set-option", "-t", "rows", "status", status)
        want = self.fill_pane()
        meta, seen = self.stream_rows()
        self.assertEqual(meta["rows"], self.ROWS + bar)
        self.assertEqual(sorted(want - seen), [], "pane rows missing from the web terminal")
        self.assertEqual(self.tmux("display-message", "-p", "-t", "rows", "#{pane_width}x#{pane_height}").strip(),
                         f"80x{self.ROWS}", "attaching must not resize the real pane")

    def test_every_row_visible_with_the_status_line_on(self):
        self.check("on", 1)

    def test_every_row_visible_with_the_status_line_off(self):
        self.check("off", 0)


if __name__ == "__main__":
    unittest.main()

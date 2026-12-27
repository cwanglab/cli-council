"""2026-11-23 — two councils in two workspaces can run at the same time.

Until 0.16.30 the engine took one lock for the whole machine (<code root>/.council-running), and the console
refused every start, resume, draft, prompt injection and manual key while any run was live anywhere.

Contract (council/engine.py: ws_key, live_runs, live_run, Engine._acquire_global_lock / LOCK_DIR;
council/webui.py: _live_runs, _lock_info, _lock_run_id, _any_running, _state; council/__main__.py: stop, decide):
- one lock per workspace, <code root>/.council-running.d/<workspace key>; the key is the prefix of that
  workspace's tmux session names, so "which workspace does this terminal belong to" needs no lookup;
- two workspaces may hold their locks together; a second run in the same workspace is refused;
- a run started before the upgrade still holds the old machine-wide file: it blocks its own workspace (every
  workspace when the old file names none) and nothing else;
- the console answers "is it busy" for the workspace asked about, and lists the runs of other workspaces
  under "elsewhere" so the page can say so and offer to switch;
- `council stop` / `council decide` act on the run of the workspace they are given.
No tmux, no CLI, no engine process: locks are written by hand with this test's own pid (alive) or a dead one.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from council import __main__ as cli
from council import engine, webui

ECHO = 'task = "t"\n[[roles]]\nname = "r"\ncli = "echo"\n'


def _tmp(case: unittest.TestCase) -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="cc-two1123-")).resolve()
    case.addCleanup(lambda: subprocess.run(["rm", "-rf", str(tmp)]))
    return tmp


def _dead_pid() -> int:
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


class Root(unittest.TestCase):
    """A stand-in code root: its own lock files and templates; nothing of the real one is read or written."""

    def setUp(self):
        self.root = _tmp(self)
        (self.root / "templates").mkdir()
        (self.root / "templates" / "t.toml").write_text(ECHO)
        self.old, self.dir = self.root / ".council-running", self.root / ".council-running.d"
        self.a, self.b = self.root / "ws-a", self.root / "ws-b"
        for target, name, value in ((engine.Engine, "GLOBAL_LOCK", self.old), (engine.Engine, "LOCK_DIR", self.dir),
                                    (webui, "ROOT", self.root), (webui, "_procs", {}), (webui, "_plans", lambda: [])):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def engine_for(self, ws: Path, run_id: str):
        council, _ = engine.load(self.root / "templates" / "t.toml", workspace=ws)
        eng = engine.Engine.__new__(engine.Engine)       # only the lock is exercised: no journal, no terminals
        eng.c, eng.run_id = council, run_id
        return eng

    def lock(self, ws: Path, run_id: str, pid: int | None = None) -> Path:
        self.dir.mkdir(exist_ok=True)
        f = self.dir / engine.ws_key(ws)
        f.write_text(f"{pid or os.getpid()} {run_id} {ws}\n")
        return f


class OneLockPerWorkspace(Root):
    def test_two_workspaces_hold_their_locks_together(self):
        ea, eb = self.engine_for(self.a, "run-a"), self.engine_for(self.b, "run-b")
        ea._acquire_global_lock()
        eb._acquire_global_lock()
        self.assertEqual(sorted(f.name for f in self.dir.iterdir()), sorted(engine.ws_key(w) for w in (self.a, self.b)))
        self.assertFalse(self.old.exists(), "the machine-wide file is no longer written")
        self.assertEqual(engine.Engine.live_run(self.a)["run_id"], "run-a")
        self.assertEqual(engine.Engine.live_run(self.b)["run_id"], "run-b")
        ea._release_global_lock()
        self.assertIsNone(engine.Engine.live_run(self.a))
        self.assertEqual(engine.Engine.live_run(self.b)["run_id"], "run-b", "releasing one leaves the other")

    def test_a_stale_release_cannot_drop_a_run_with_a_similar_name(self):
        lock = self.lock(self.a, "run-10")
        self.engine_for(self.a, "run-1")._release_global_lock()
        self.assertTrue(lock.exists())
        self.assertEqual(engine.Engine.live_run(self.a)["run_id"], "run-10")

    def test_a_second_run_in_the_same_workspace_is_refused(self):
        self.engine_for(self.a, "run-1")._acquire_global_lock()
        with self.assertRaises(engine.Stop) as cm:
            self.engine_for(self.a, "run-2")._acquire_global_lock()
        self.assertIn("同一个工作区一次只跑一个", str(cm.exception))
        self.assertEqual(engine.Engine.live_run(self.a)["run_id"], "run-1")

    def test_a_dead_holder_does_not_block(self):
        self.lock(self.a, "old-run", _dead_pid())
        self.assertIsNone(engine.Engine.live_run(self.a))
        self.engine_for(self.a, "run-2")._acquire_global_lock()
        self.assertEqual(engine.Engine.live_run(self.a)["run_id"], "run-2")

    def test_a_run_started_before_the_upgrade_blocks_only_its_own_workspace(self):
        self.old.write_text(f"{os.getpid()} run-old {self.a}\n")
        with self.assertRaises(engine.Stop):
            self.engine_for(self.a, "run-2")._acquire_global_lock()
        self.engine_for(self.b, "run-b")._acquire_global_lock()
        self.assertEqual([r["run_id"] for r in engine.live_runs(self.old, self.dir)], ["run-old", "run-b"])
        self.assertEqual(self.old.read_text().split()[1], "run-old", "the old engine's lock is left alone")

    def test_an_old_lock_that_names_no_workspace_blocks_everything(self):
        self.old.write_text(f"{os.getpid()} run-old\n")
        for ws in (self.a, self.b):
            with self.assertRaises(engine.Stop):
                self.engine_for(ws, "run-2")._acquire_global_lock()

    def test_the_lock_name_is_the_prefix_of_the_workspace_sessions(self):
        council, _ = engine.load(self.root / "templates" / "t.toml", workspace=self.a)
        self.assertEqual(council.role("r").session.split("_", 1)[0], engine.ws_key(council.workspace))
        self.assertNotEqual(engine.ws_key(self.a), engine.ws_key(self.b))


class TheConsoleAsksAboutOneWorkspace(Root):
    def test_a_run_elsewhere_does_not_make_this_workspace_busy(self):
        self.lock(self.b, "run-b")
        self.assertFalse(webui._any_running(self.a))
        self.assertTrue(webui._any_running(self.b))
        self.assertTrue(webui._any_running(), "asked about no workspace: anything anywhere")
        self.assertEqual((webui._lock_run_id(self.a), webui._lock_run_id(self.b)), (None, "run-b"))

    def test_state_says_what_runs_here_and_what_runs_elsewhere(self):
        self.lock(self.b, "run-b")
        here, there = webui._state(self.a), webui._state(self.b)
        self.assertEqual((here["running"], here["live"]), (False, None))
        self.assertEqual(here["elsewhere"], [{"run_id": "run-b", "workspace": str(self.b)}])
        self.assertEqual((there["running"], there["live"], there["elsewhere"]),
                         (True, {"run_id": "run-b", "workspace": str(self.b)}, []))
        json.dumps(here)                                 # it goes out as JSON: no Path objects

    def test_two_runs_at_once_each_see_the_other(self):
        self.lock(self.a, "run-a")
        self.lock(self.b, "run-b")
        sa = webui._state(self.a)
        self.assertEqual((sa["live"]["run_id"], [r["run_id"] for r in sa["elsewhere"]]), ("run-a", ["run-b"]))

    def test_starting_is_refused_only_where_a_run_is_live(self):
        self.lock(self.b, "run-b")
        with mock.patch.object(webui, "_spawn_council", return_value=Path("log")) as spawn:
            code, j = webui._start_run({"template": "t.toml", "workspace": str(self.b)})
            self.assertEqual(code, 409, j)
            self.assertIn("这个工作区已有", j["error"])
            spawn.assert_not_called()
            code, j = webui._start_run({"template": "t.toml", "workspace": str(self.a)})
            self.assertEqual(code, 200, j)
            self.assertEqual(spawn.call_args.args[0], self.a)

    def test_a_terminal_is_locked_only_by_its_own_workspaces_run(self):
        self.lock(self.b, "run-b")
        self.assertFalse(webui._any_running(session=f"{engine.ws_key(self.a)}_r"))
        self.assertTrue(webui._any_running(session=f"{engine.ws_key(self.b)}_r"))
        self.assertTrue(webui._any_running(session=f"{engine.ws_key(self.b)}__coordinator"))

    def test_a_process_this_console_started_counts_for_its_workspace_only(self):
        webui._procs[str(self.b)] = SimpleNamespace(poll=lambda: None)       # still running, lock not written yet
        webui._procs[str(self.a)] = SimpleNamespace(poll=lambda: 0)          # exited
        self.assertEqual((webui._any_running(self.a), webui._any_running(self.b)), (False, True))

    def test_drafting_keeps_only_its_own_workspace_busy(self):
        import time
        rec = {"state": "running", "workspace": str(self.b), "t": time.time()}
        with mock.patch.object(webui, "_plans", lambda: [rec]):
            self.assertEqual((webui._any_running(self.a), webui._any_running(self.b)), (False, True))

    def test_an_old_lock_without_a_workspace_keeps_everything_busy(self):
        self.old.write_text(f"{os.getpid()} run-old\n")
        self.assertTrue(webui._any_running(self.a))
        self.assertTrue(webui._any_running(session=f"{engine.ws_key(self.b)}_r"))
        s = webui._state(self.a)
        self.assertEqual((s["live"], s["elsewhere"]), ({"run_id": "run-old", "workspace": None}, []))


class StopAndDecideActOnTheWorkspaceGiven(Root):
    def setUp(self):
        super().setUp()
        for ws, run in ((self.a, "20261123-000000-aaaaaa"), (self.b, "20261123-000000-bbbbbb")):
            (ws / ".council" / "runs" / run).mkdir(parents=True)
            self.lock(ws, run)
        (self.a / ".council" / "runs" / "20261123-999999-zzzzzz").mkdir()     # a newer, dead run directory

    def test_stop_reaches_the_live_run_of_that_workspace(self):
        self.assertEqual(cli._cmd_stop(SimpleNamespace(workspace=str(self.a))), 0)
        runs = self.a / ".council" / "runs"
        self.assertEqual((runs / "20261123-000000-aaaaaa" / "control").read_text(), "stop\n")
        self.assertFalse((runs / "20261123-999999-zzzzzz" / "control").exists())
        self.assertFalse((self.b / ".council" / "runs" / "20261123-000000-bbbbbb" / "control").exists())

    def test_decide_is_written_to_that_workspaces_run(self):
        self.assertEqual(cli._cmd_decide(SimpleNamespace(workspace=str(self.b), choice="continue")), 0)
        self.assertEqual((self.b / ".council" / "runs" / "20261123-000000-bbbbbb" / "decision").read_text(), "continue\n")
        self.assertFalse((self.a / ".council" / "runs" / "20261123-000000-aaaaaa" / "decision").exists())

    def test_decide_refuses_a_workspace_with_no_live_run(self):
        (self.dir / engine.ws_key(self.a)).unlink()
        self.assertEqual(cli._cmd_decide(SimpleNamespace(workspace=str(self.a), choice="continue")), 1)


HARNESS = r"""
const els={};const $=id=>els[id]||(els[id]={style:{},dataset:{},setAttribute(){},removeAttribute(){},innerHTML:'',value:''});
const esc=s=>String(s).replace(/[&<>"]/g,c=>'&#'+c.charCodeAt(0)+';');
let T={flow:[]},PROG,PROG_AT;$('tpl').value='t.toml';
function pausePanel(){return ''} function dcModels(){}
%s
const out=JSON.parse(process.argv[2]).map(c=>{els.progbar={style:{},dataset:{},innerHTML:''};
  paintProgress(c.p,c.running,c.live,c.others);return {html:els.progbar.innerHTML,display:els.progbar.style.display};});
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(shutil.which("node"), "node is needed to run the page's own progress function")
class ThePageSaysWhatRunsElsewhere(unittest.TestCase):
    """paintProgress is cut out of the served page and run as it is, with a stand-in for the few DOM nodes it touches."""

    def paint(self, *cases) -> list:
        src = webui.PAGE[webui.PAGE.index("function paintProgress("):webui.PAGE.index("\nfunction quotaText(")]
        tmp = _tmp(self)
        (tmp / "h.js").write_text(HARNESS % src)
        r = subprocess.run(["node", str(tmp / "h.js"), json.dumps(cases)], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_runs_in_other_workspaces_are_listed_with_a_switch_button(self):
        others = [{"run_id": "run-b", "workspace": "/w/b"}, {"run_id": "run-c", "workspace": "/w/c"}]
        idle, busy, alone, old = self.paint(
            {"p": {"state": "none"}, "running": False, "live": None, "others": others},
            {"p": {"state": "running", "role": "r", "step": 2, "run_id": "run-a"}, "running": True,
             "live": {"run_id": "run-a", "workspace": "/w/a"}, "others": others},
            {"p": {"state": "none"}, "running": False, "live": None, "others": []},
            {"p": {"state": "none"}, "running": True, "live": {"run_id": "run-old", "workspace": None}, "others": []})
        self.assertIn("别的工作区有 2 个 run 正在跑", idle["html"])
        for o in others:
            self.assertIn(f'data-ws="{o["workspace"]}"', idle["html"])
            self.assertIn(o["run_id"], idle["html"])
        self.assertEqual(idle["html"].count("切到它"), 2)
        # the button does what picking a folder does: workspace box, then that workspace's terminals and state
        self.assertEqual(idle["html"].count("$('ws').value=this.dataset.ws;loadRoles().then(tickState)"), 2)
        self.assertIn("正在执行", busy["html"], "a workspace that is running shows its own progress")
        self.assertNotIn("切到它", busy["html"])
        self.assertEqual(alone["display"], "none")
        self.assertIn("run-old", old["html"])
        self.assertIn("不在当前工作区", old["html"])

    def test_the_status_pill_counts_them_and_the_page_survives_a_server_without_the_field(self):
        self.assertIn("const others=s.elsewhere||[];", webui.PAGE)
        self.assertIn("别的工作区在跑 ${others.length} 个", webui.PAGE)
        self.assertIn("paintProgress(s.progress||{}, s.running, s.live, others)", webui.PAGE)
        self.assertEqual(self.paint({"p": {"state": "none"}, "running": False, "live": None})[0]["display"], "none")


if __name__ == "__main__":
    unittest.main()

"""After a coordinator drafts a template, the page must be able to find and load it —
regardless of which tab started it, page reloads, or the page's current workspace.

Server side only (the browser half is checked against a real page). Temporary ROOT and
registry; no CLI, no tmux server is touched (session_exists is patched).
"""
import json
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from council import webui


class PlanRegistry(unittest.TestCase):
    def setUp(self):
        # resolve():macOS 的临时目录在 /var 下,/var 是指向 /private/var 的链接;服务端记的是真实路径
        tmp = Path(tempfile.mkdtemp(prefix="cc-plans-")).resolve()
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(tmp)]))
        self.root, self.ws = tmp / "root", tmp / "ws"
        (self.root / "templates").mkdir(parents=True)
        (self.ws / ".council").mkdir(parents=True)
        for name, val in (("ROOT", self.root), ("_PLANS", self.root / ".council" / "plans.jsonl")):
            self.addCleanup(setattr, webui, name, getattr(webui, name))
            setattr(webui, name, val)
        alive = mock.patch.object(webui.tmuxio, "session_exists", side_effect=lambda s: s == "ccplan__coordinator")
        alive.start()
        self.addCleanup(alive.stop)

    def plan(self, log_text, draft="draft-1.toml", age=0.0, write_draft=True):
        log = self.ws / ".council" / f"web-{len(list(self.ws.glob('.council/*.log')))}-plan.log"
        log.write_text(log_text)
        if write_draft:
            (self.root / "templates" / draft).write_text('task = "t"\n')
        webui._PLANS.parent.mkdir(parents=True, exist_ok=True)
        with open(webui._PLANS, "a") as f:
            f.write(json.dumps({"log": str(log), "workspace": str(self.ws), "draft": draft,
                                "t": time.time() - age}) + "\n")
        return log

    DONE = ("[01:02:07] launching planner (claude) in ccplan__coordinator\n"
            "[01:10:42] ✓ 草稿已生成: …/templates/draft-1.toml\ndraft: …/templates/draft-1.toml\n")

    def test_a_finished_plan_reports_its_draft_and_planner_session(self):
        self.plan(self.DONE)
        p = webui._plans()[0]
        self.assertEqual((p["state"], p["draft"], p["draft_exists"]), ("ok", "draft-1.toml", True))
        self.assertEqual((p["planner_session"], p["planner_alive"]), ("ccplan__coordinator", True))
        self.assertEqual(p["workspace"], str(self.ws))
        self.assertGreater(p["draft_mtime"], 0)

    def test_running_failed_and_stale_plans(self):
        self.plan("[01:00] launching planner (claude) in ccplan__coordinator\n→ drafting …\n", draft="d-run.toml",
                  write_draft=False)
        self.plan("failed: planner wrote no draft\n", draft="d-fail.toml", write_draft=False)
        self.plan(self.DONE, draft="d-old.toml", age=4 * 86400)
        by = {p["draft"]: p for p in webui._plans()}
        self.assertEqual(by["d-run.toml"]["state"], "running")
        self.assertFalse(by["d-run.toml"]["draft_exists"])
        self.assertEqual(by["d-fail.toml"]["state"], "failed")
        self.assertNotIn("d-old.toml", by, "older than 3 days")
        self.assertEqual(webui._plans()[0]["draft"], "d-fail.toml", "newest first")

    def test_start_plan_records_the_plan_whatever_the_page_shows_later(self):
        (self.root / "templates" / "base.toml").write_text('task = "t"\n')
        council = SimpleNamespace(coordinator=SimpleNamespace(cli="echo"))
        with mock.patch.object(webui.engine, "load", return_value=(council, "t")), \
             mock.patch.object(webui, "_any_running", return_value=False), \
             mock.patch.object(webui.subprocess, "Popen") as popen:
            code, body = webui._start_plan({"template": "base.toml", "task": "做点事", "workspace": str(self.ws),
                                            "out": "draft-x.toml"})
        self.assertEqual((code, body.get("draft")), (200, "draft-x.toml"), body)
        popen.assert_called_once()
        rec = json.loads(webui._PLANS.read_text().splitlines()[-1])
        self.assertEqual((rec["draft"], rec["workspace"]), ("draft-x.toml", str(self.ws)))
        self.assertTrue(rec["log"].endswith("-plan.log"))

    def test_roles_of_a_drafted_template_include_the_live_planner(self):
        self.plan(self.DONE)
        member = SimpleNamespace(name="a", cli="echo", session="ccws_a", launch_command=lambda: "python3")
        council = SimpleNamespace(coordinator=None, order=["a"], role=lambda n: member)
        with mock.patch.object(webui, "_load_council", return_value=council), \
             mock.patch.object(webui, "_cli_default", return_value=""):
            roles = webui._roles("draft-1.toml", None)
            other = webui._roles("some-other.toml", None)
        planner = [r for r in roles if r.get("planner")]
        self.assertEqual([r["session"] for r in planner], ["ccplan__coordinator"])
        self.assertFalse([r for r in other if r.get("planner")], "only for the template it drafted")

    def test_template_json_carries_its_disk_mtime(self):
        (self.root / "templates" / "m.toml").write_text('task = "t"\n')
        self.assertAlmostEqual(webui._template_json("m.toml")["mtime"],
                               (self.root / "templates" / "m.toml").stat().st_mtime)


if __name__ == "__main__":
    unittest.main()

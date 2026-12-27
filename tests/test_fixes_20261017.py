"""2026-10-17 — the models swap roles when the coordinator says ROTATE: yes.

Contract (council/engine.py: Council.rotate_roles / rotate_watch, _parse_decision, _rotation_section, _rotate_models,
_prepare_rotation; council/webui.py template round trip):
- the feature is off unless the template lists rotate_roles (two or more distinct, defined roles; never the coordinator);
- a NEXT decision with a `ROTATE: yes` line before BRIEFING rotates the models before ROLE is dispatched: each listed
  role takes the (cli, model, effort) of the role before it, the first takes the last's;
- a role whose new model will not start stays on its old model (its old session is relaunched); the others still rotate;
- the assignment is saved in the run directory and restored on resume, unless the template now uses a different set of
  models (then the template wins and the count restarts);
- the coordinator prompt shows the current and the rotated assignment, and how many lines of the application body
  changed since the last rotation, comparing the newest version of each document (guide-v11 → guide-v12 is one file);
- the web console keeps rotate_roles / rotate_watch when it saves a template.
No tmux, no CLI: _launch_role_session, run_turn, direct_step, journal, status and notify are stubbed.
"""
import json
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from council import engine, webui

ROLES = {"scout": ("claude", "fable", "max"), "panel": ("agy", "gemini-4-argon-high", "high"),
         "lead": ("claude", "claude-opus-5-5", "max")}


def _tmp(case: unittest.TestCase) -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="cc-rot1017-"))
    case.addCleanup(lambda: subprocess.run(["rm", "-rf", str(tmp)]))
    return tmp


def make_engine(case: unittest.TestCase, rotate: str = 'rotate_roles = ["scout", "panel", "lead"]\n'
                'rotate_watch = ["app/**/guide-v*.md"]\n'):
    tmp = _tmp(case)
    roles = "".join(f'[[roles]]\nname = "{n}"\ncli = "{c}"\nmodel = "{m}"\neffort = "{e}"\n'
                    for n, (c, m, e) in ROLES.items())
    (tmp / "t.toml").write_text('task = "t"\n[council]\nconverge_guard = false\ngap_seconds = 0\n' + rotate
                                + '[coordinator]\nenabled = true\ncli = "claude"\nmodel = "fable"\neffort = "max"\n'
                                + roles)
    council, _ = engine.load(tmp / "t.toml", workspace=tmp / "ws")
    eng = engine.Engine(council, "t", dry=False)
    eng.journal_events = []
    eng.journal = lambda **kw: eng.journal_events.append(kw)
    eng.status = lambda *a, **k: None
    eng.stop_requested = lambda: False
    eng.c.workspace.mkdir(parents=True, exist_ok=True)
    eng.state_dir.mkdir(parents=True, exist_ok=True)
    eng.launched = []

    def launch(role, cmd):
        eng.launched.append((role.name, cmd))
        return True
    eng._launch_role_session = launch
    return eng


def spec(eng, name):
    r = eng.c.role(name)
    return (r.cli, r.model, r.effort)


class TheDecisionAsksForARotation(unittest.TestCase):
    def test_rotate_counts_only_before_the_briefing_and_only_when_enabled(self):
        eng = make_engine(self)
        d = eng._parse_decision("DECISION: NEXT\nROLE: lead\nROTATE: yes\nBRIEFING:\nlook at it all again\n")
        self.assertTrue(d["rotate"])
        self.assertEqual(d["next"], "lead")
        d = eng._parse_decision("DECISION: NEXT\nROLE: lead\nBRIEFING:\nshould we write\nROTATE: yes\n")
        self.assertFalse(d["rotate"], "a ROTATE line inside the briefing text is not an order")
        self.assertFalse(eng._parse_decision("DECISION: NEXT\nROLE: lead\nBRIEFING:\nx\n")["rotate"])
        off = make_engine(self, rotate="")
        self.assertFalse(off._parse_decision("DECISION: NEXT\nROLE: lead\nROTATE: yes\nBRIEFING:\nx\n")["rotate"],
                         "a template without rotate_roles never rotates")

    def test_the_template_must_name_two_or_more_distinct_defined_roles(self):
        for bad in ('rotate_roles = ["scout", "ghost"]\n', 'rotate_roles = ["scout"]\n',
                    'rotate_roles = ["scout", "scout"]\n', 'rotate_roles = ["_coordinator", "scout"]\n'):
            with self.assertRaises(ValueError, msg=bad):
                make_engine(self, rotate=bad)


class TheModelsRotate(unittest.TestCase):
    def test_each_role_takes_the_model_of_the_role_before_it(self):
        self.assertEqual(engine._rotated(["a", "b", "c"]), ["c", "a", "b"])
        eng = make_engine(self)
        coord = (eng.c.coordinator.cli, eng.c.coordinator.model, eng.c.coordinator.effort)
        eng._rotate_models(5)
        self.assertEqual(spec(eng, "scout"), ROLES["lead"])
        self.assertEqual(spec(eng, "panel"), ROLES["scout"])
        self.assertEqual(spec(eng, "lead"), ROLES["panel"])
        self.assertEqual((eng.c.coordinator.cli, eng.c.coordinator.model, eng.c.coordinator.effort), coord,
                         "the coordinator never rotates")
        self.assertEqual([n for n, _ in eng.launched], ["scout", "panel", "lead"])
        self.assertIn("--model claude-opus-5-5 --effort max", dict(eng.launched)["scout"])
        self.assertIn("agy --model gemini-4-argon-high --effort high", dict(eng.launched)["lead"])
        ev = [e for e in eng.journal_events if e["kind"] == "rotate"][0]
        self.assertEqual(ev["failed"], {})
        st = json.loads((eng.state_dir / "rotate.json").read_text())
        self.assertEqual((st["step"], st["count"]), (5, 1))
        self.assertEqual(st["assign"]["lead"], list(ROLES["panel"]))

    def test_a_role_that_will_not_start_stays_on_its_old_model(self):
        eng = make_engine(self)

        def launch(role, cmd):
            eng.launched.append((role.name, cmd))
            return not (role.name == "panel" and "claude" in cmd)   # panel's new model (claude fable) fails
        eng._launch_role_session = launch
        eng._rotate_models(7)
        self.assertEqual(spec(eng, "panel"), ROLES["panel"], "panel keeps its old model")
        self.assertEqual(spec(eng, "scout"), ROLES["lead"], "the others still rotate")
        self.assertEqual(spec(eng, "lead"), ROLES["panel"])
        panel_cmds = [c for n, c in eng.launched if n == "panel"]
        self.assertEqual(len(panel_cmds), 2)
        self.assertTrue(panel_cmds[1].startswith("agy --model gemini-4-argon-high"), "its old session is relaunched")
        ev = [e for e in eng.journal_events if e["kind"] == "rotate"][0]
        self.assertIn("panel", ev["failed"])

    def test_the_directed_loop_rotates_before_dispatching_the_role(self):
        eng = make_engine(self)
        order = []
        decisions = [{"converged": False, "next": "lead", "text": "again, fresh eyes", "rotate": True},
                     {"converged": True, "next": "", "text": "done"}]
        eng.direct_step = lambda step: decisions.pop(0)
        real_rotate = eng._rotate_models
        eng._rotate_models = lambda step: (order.append(("rotate", step)), real_rotate(step))
        eng.run_turn = lambda role, rnd, addendum="", **kw: (order.append(("turn", role.name, role.model)) or
                                                             {"role": role.name, "round": rnd, "status": "ok",
                                                              "report": "VERDICT: APPROVE\n"})
        eng.harvest = lambda res: None
        eng.pace = lambda: None
        eng._honour_ask_request = lambda step: None
        self.assertEqual(eng._run_directed(), "converged")
        self.assertEqual(order, [("rotate", 1), ("turn", "lead", "gemini-4-argon-high")],
                         "lead is dispatched on its new model")


class TheAssignmentSurvivesAResume(unittest.TestCase):
    def test_a_saved_permutation_of_the_same_models_is_restored(self):
        eng = make_engine(self)
        eng._rotate_models(3)
        rotated = {n: spec(eng, n) for n in ROLES}
        again = make_engine(self)
        again.state_dir = eng.state_dir                     # the resumed engine reads the same run directory
        again._prepare_rotation()
        self.assertEqual({n: spec(again, n) for n in ROLES}, rotated)
        self.assertTrue(any(e["kind"] == "rotate_restored" for e in again.journal_events))

    def test_a_template_with_other_models_wins_and_the_count_restarts(self):
        eng = make_engine(self)
        (eng.state_dir / "rotate.json").write_text(json.dumps(
            {"count": 2, "step": 9, "base": {}, "assign": {"scout": ["codex", "gpt-6.1-sol", "max"],
                                                            "panel": ["claude", "fable", "max"],
                                                            "lead": ["agy", "gemini-4-argon-high", "high"]}}))
        eng._prepare_rotation()
        self.assertEqual({n: spec(eng, n) for n in ROLES}, ROLES)
        st = json.loads((eng.state_dir / "rotate.json").read_text())
        self.assertEqual(st["count"], 0)
        self.assertEqual(st["assign"]["lead"], list(ROLES["lead"]))


class TheCoordinatorSeesHowMuchTheBodyChanged(unittest.TestCase):
    def test_the_newest_version_of_each_document_is_compared(self):
        eng = make_engine(self)
        app = eng.c.workspace / "app"
        (app / "second").mkdir(parents=True)
        (app / "guide-v11.md").write_text("".join(f"line {i}\n" for i in range(10)))
        (app / "second" / "guide-v11.md").write_text("other\n")
        base = engine._latest_docs(eng.c.workspace, eng.c.rotate_watch)
        self.assertEqual(sorted(base), ["app/guide.md", "app/second/guide.md"])
        (app / "guide-v12.md").write_text("".join(f"line {i}\n" for i in range(9)) + "line 9 changed\n")
        ch = engine._body_change(base, engine._latest_docs(eng.c.workspace, eng.c.rotate_watch))
        self.assertEqual(ch["changed"], 2, "a version bump with one edited line is two diff lines, not a rewrite")
        self.assertEqual(ch["docs"], ["app/guide.md"])
        self.assertEqual(ch["total"], 11)

    def test_the_prompt_section_is_there_only_when_enabled(self):
        eng = make_engine(self)
        (eng.c.workspace / "app").mkdir()
        (eng.c.workspace / "app" / "guide-v1.md").write_text("a\nb\n")
        eng._prepare_rotation()
        (eng.c.workspace / "app" / "guide-v2.md").write_text("a\nc\n")
        sec = eng._rotation_section()
        self.assertIn("scout = claude:fable:max", sec)
        self.assertIn("lead = agy:gemini-4-argon-high:high", sec, "the rotated assignment is shown")
        self.assertIn("增删 2 行 / 现共 2 行", sec)
        self.assertIn("ROTATE: yes", sec)
        self.assertEqual(make_engine(self, rotate="")._rotation_section(), "")


class TheWebConsoleKeepsTheKeys(unittest.TestCase):
    def test_a_saved_template_round_trips_rotate_roles_and_rotate_watch(self):
        tmp = _tmp(self)
        src = tmp / "t.toml"
        src.write_text('task = "t"\n[council]\nrotate_roles = ["a", "b"]\nrotate_watch = ["app/**/guide-v*.md"]\n'
                       '[[roles]]\nname = "a"\ncli = "echo"\n[[roles]]\nname = "b"\ncli = "echo"\n')
        with mock.patch.object(webui, "ROOT", tmp.parent / tmp.name):
            (tmp / "templates").mkdir()
            (tmp / "templates" / "t.toml").write_text(src.read_text())
            d = webui._template_json("t.toml")
        back = tomllib.loads(webui._serialize_template(d))["council"]
        self.assertEqual(back["rotate_roles"], ["a", "b"])
        self.assertEqual(back["rotate_watch"], ["app/**/guide-v*.md"])


if __name__ == "__main__":
    unittest.main()

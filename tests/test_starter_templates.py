"""Check shipped examples without looking at personal templates or starting sessions."""
import unittest
from unittest.mock import patch

from council import engine, modeldefaults, webui


class StarterTemplates(unittest.TestCase):
    def load(self, name):
        path = webui.ROOT / "templates" / (name + ".toml")
        self.assertIn(path.name, webui.SHIPPED_TEMPLATES)
        with patch.object(modeldefaults, "load", return_value={}):
            config, _ = engine.load(path)
        self.assertIsNone(webui._validate_template_data(webui._template_json(path.name)))
        return config

    def test_pair_review(self):
        pair = self.load("pair-review")
        self.assertEqual(pair.role("author").cli, "claude")
        self.assertEqual(pair.role("reviewer").cli, "codex")
        self.assertEqual(pair.role("reviewer").visibility, "product_only")
        self.assertEqual(pair.gate_role, "reviewer")
        self.assertTrue(pair.coordinator)
        self.assertEqual([role for role, _ in pair.flow], ["author", "reviewer"] * 2)

    def test_audit_groups_only_the_two_reviewers(self):
        audit = self.load("code-audit")
        self.assertEqual(audit.flow_group(0), [0])
        self.assertEqual(audit.flow_group(1), [1, 2])
        self.assertEqual([audit.flow[i][0] for i in audit.flow_group(1)], ["logic-reviewer", "test-reviewer"])

    def test_docs_request_operator_feedback_before_editing(self):
        docs = self.load("doc-review")
        self.assertEqual(docs.role("editor").visibility, "product_only")
        self.assertEqual(docs.gate_role, "editor")
        self.assertRegex(docs.flow[0][1], r"(?m)^ASK-HUMAN: .+")
        self.assertEqual(docs.flow[1][0], "writer")

    def test_selftests_use_only_echo(self):
        for name in ("selftest", "selftest-flow", "selftest-coordinated"):
            with self.subTest(name=name):
                cfg = self.load(name)
                self.assertEqual({role.cli for role in cfg.roles}, {"echo"})
                if cfg.coordinator:
                    self.assertEqual(cfg.coordinator.cli, "echo")

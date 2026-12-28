# Copyright (c) 2026 cwanglab@HWU
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
# Original repository: https://github.com/cwanglab/cli-council

"""Release contracts run offline with a source archive or a checkout."""
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

from council import __version__, engine, modeldefaults, studio, webui


ROOT = Path(__file__).resolve().parents[1]
URL = "https://github.com/cwanglab/cli-council"
VERSION = "0.17.3"
LAB = "cwanglab@HWU"
HEADER = [
    f"Copyright (c) 2026 {LAB}",
    "SPDX-License-Identifier: LicenseRef-MITNC-1.1",
    "Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE",
    f"Original repository: {URL}",
]
NOTICE = "".join(f"# {line}\n" for line in HEADER)
TEMPLATES = {"code-audit.toml", "pair-review.toml", "doc-review.toml",
             "selftest.toml", "selftest-flow.toml", "selftest-coordinated.toml"}


class ReleaseMetadata(unittest.TestCase):
    def test_version_without_invoking_a_role(self):
        self.assertEqual(__version__, VERSION)
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, HOME=tmp, COLUMNS="80", PYTHONDONTWRITEBYTECODE="1")
            for command in ([sys.executable, "-m", "council", "-V"], ["bin/council", "--version"]):
                with self.subTest(command=command):
                    result = subprocess.run(command, cwd=ROOT, env=env, text=True,
                                            check=True, capture_output=True)
                    self.assertEqual(result.stdout, f"cli-council {VERSION} — {LAB} (LicenseRef-MITNC-1.1)\n")
                    self.assertFalse(result.stderr)

    def test_credit_appears_once_on_both_pages(self):
        for page in (webui.PAGE, studio.build_page()):
            self.assertEqual(page.count(f"Cli-Council {VERSION} · {LAB} · MITNC-1.1"), 1)

    def test_one_shared_language_switcher_and_local_catalog(self):
        asset = "/studio-assets/i18n.js"
        self.assertIn("i18n.js", studio.ASSET_TYPES)
        for page in (webui.PAGE, studio.build_page()):
            self.assertIn('<html lang="en">', page)
            self.assertEqual(page.count(f'<script src="{asset}"></script>'), 1)
            self.assertEqual(page.count('id="language-switch"'), 1)
            self.assertEqual(page.count('data-lang="en"'), 1)
            self.assertEqual(page.count('data-lang="zh"'), 1)
            self.assertLess(page.index(asset), page.index('UI.mount();'))

    def test_license_and_notice(self):
        self.assertEqual(hashlib.sha256((ROOT / "LICENSE").read_bytes()).hexdigest(),
                         "2f4bdef9410c701b766cb90dc9517a1b65f30177fef9e0558595113dda19cff2")
        notice = (ROOT / "NOTICE").read_text()
        self.assertEqual(notice.splitlines()[1], HEADER[0])
        for value in [*HEADER[:2], URL, "MIT + No Capture License (MITNC-1.1)", "Section 1",
                      "17 U.S.C. § 1202(c)", "xterm.js", "@xterm/addon-fit"]:
            self.assertIn(value, notice)
        for component in ("xterm", "addon-fit"):
            path = f"council/vendor/xterm/LICENSE.{component}"
            self.assertIn(path, notice)
            self.assertIn("Permission is hereby granted", (ROOT / path).read_text())

    def test_citation_entity_and_nonstandard_license(self):
        cff = (ROOT / "CITATION.cff").read_text()
        for line in ["cff-version: 1.2.0", "type: software", f'version: "{VERSION}"',
                     'date-released: "2026-12-28"', f'repository-code: "{URL}"', f'url: "{URL}"',
                     f'license-url: "{URL}/blob/main/LICENSE"',
                     'title: "Cli-Council: Ban-Safe, Zero-API Multi-CLI Orchestration over tmux"']:
            self.assertIn(line, cff.splitlines())
        self.assertIn(f'authors:\n  - name: "{LAB}"\n    website: "{URL}"\n', cff)
        self.assertIn('message: "If you use Cli-Council in research, engineering workflows, '
                      'or derivative tools, please cite it using this metadata."', cff.splitlines())
        self.assertNotRegex(cff, r"(?m)^\s*(?:license|email|family-names|given-names):")
        self.assertEqual(json.loads(cff.split("keywords: ", 1)[1].splitlines()[0]),
                         ["multi-agent", "cli-orchestration", "tmux", "codex", "gemini", "kimi",
                          "developer-tools", "reproducible-workflows"])

    def test_release_evidence_is_dated_after_the_tag(self):
        guide = (ROOT / "PROVENANCE.md").read_text()
        for item in (LAB, "provenance/v0.17.1/", "provenance/v0.17.2/", f"provenance/v{VERSION}/",
                     f"tag=v{VERSION}", f"cli-council-{VERSION}.tar.gz", URL + "/releases", "after tagging",
                     "git get-tar-commit-id", "shasum -a 256 -c SHA256SUMS",
                     "ots verify SHA256SUMS.ots", "Software Heritage", "Zenodo", "version DOI"):
            self.assertIn(item, guide)
        for tsa in ("freetsa", "digicert"):
            self.assertIn(f"openssl ts -verify -data SHA256SUMS -in SHA256SUMS.{tsa}.tsr", guide)

    def test_contributor_and_pull_request_checks(self):
        guide = (ROOT / "CONTRIBUTING.md").read_text()
        for item in (*HEADER, "git config core.hooksPath .githooks", "TMUX_TMPDIR",
                     "COUNCIL_HEADLESS=1", "unittest discover -s tests",
                     "tests/test_webui_p0_frontend.cjs", "tests/studio_headless_qa.cjs"):
            self.assertIn(item, guide)
        template = (ROOT / ".github/PULL_REQUEST_TEMPLATE.md").read_text()
        for item in ("## Summary", "## Testing", "macOS", "Linux", "- [ ]", "CMI"):
            self.assertIn(item, template)
        for document in (guide, template):
            for item in ("python3 -I scripts/git_ai_guard.py check HEAD", "co-author",
                         "MITNC-1.1", "telemetry", "tokens"):
                self.assertIn(item, document)

    def test_security_and_issue_routing(self):
        policy = (ROOT / "SECURITY.md").read_text()
        for item in ("0.17.x", URL + "/security/advisories/new", "127.0.0.1", "COUNCIL_ALLOWED_HOSTS",
                     "DNS rebinding", "single-user", "tmux", "no API keys", "no client telemetry"):
            self.assertIn(item, policy)
        config = (ROOT / ".github/ISSUE_TEMPLATE/config.yml").read_text()
        self.assertIn("blank_issues_enabled: false", config.splitlines())
        self.assertCountEqual(re.findall(r"^    url: (.+)$", config, re.M),
                              [URL + "/discussions", URL + "/blob/main/SECURITY.md"])

    def test_issue_form_fields_and_required_privacy_confirmation(self):
        # Check the shipped fields offline, without adding a YAML dependency to discovery.
        forms = ROOT / ".github/ISSUE_TEMPLATE"
        bug = (forms / "bug_report.yml").read_text()
        feature = (forms / "feature_request.yml").read_text()
        for form, fields in [
            (bug, "summary os os-version council-version python tmux cli-versions steps expected actual logs privacy"),
            (feature, "workflow proposal alternatives"),
        ]:
            self.assertRegex(form, r"^name: .+\ndescription: .+\nbody:\n")
            self.assertCountEqual(re.findall(r"^    id: ([\w-]+)$", form, re.M), fields.split())
            self.assertEqual(form.count("\n      label: "), len(fields.split()))
        self.assertIn(URL + "/security/advisories/new", bug)
        self.assertIn("        - macOS\n        - Linux", bug)
        self.assertIn("  - type: checkboxes\n    id: privacy", bug)
        self.assertRegex(bug.split("    id: privacy\n")[1], r"- label: .+\n          required: true\b")

    def test_original_sources_and_entry_points(self):
        for path in [*(ROOT / "council").glob("*.py"), ROOT / "scripts/git_ai_guard.py",
                     ROOT / "tests/test_git_ai_guard.py", ROOT / "tests/test_release_metadata.py"]:
            with self.subTest(path=path.name):
                self.assertTrue(path.read_text().startswith(NOTICE))
        assets = ROOT / "council/studio_assets"
        for path in [*assets.iterdir(), ROOT / "tests/studio_i18n_qa.js"]:
            if path.suffix not in (".css", ".js", ".html"):
                continue
            header = ("<!--\n" + "\n".join(HEADER) + "\n-->" if path.suffix == ".html"
                      else "/*\n" + "".join(f" * {line}\n" for line in HEADER) + " */")
            with self.subTest(path=path.name):
                self.assertTrue(path.read_text().startswith(header))
        shell = ["bin/council-hook", ".githooks/prepare-commit-msg", ".githooks/commit-msg",
                 ".githooks/pre-push"]
        for name, shebang in {"bin/council": "/usr/bin/env bash", "bin/pane-log": "/usr/bin/env python3",
                              **dict.fromkeys(shell, "/bin/sh")}.items():
            with self.subTest(name=name):
                self.assertTrue((ROOT / name).read_text().startswith(f"#!{shebang}\n{NOTICE}"))
                self.assertTrue(os.access(ROOT / name, os.X_OK))

    @patch.object(modeldefaults, "load", return_value={})
    def test_all_shipped_templates_keep_configuration_and_notice(self, _defaults):
        self.assertEqual(webui.SHIPPED_TEMPLATES, TEMPLATES)
        with tempfile.TemporaryDirectory() as tmp:
            for name in sorted(TEMPLATES):
                with self.subTest(name=name):
                    original = ROOT / "templates" / name
                    text = original.read_text()
                    self.assertTrue(text.startswith(NOTICE))
                    self.assertEqual(tomllib.loads(text), tomllib.loads(text.removeprefix(NOTICE)))
                    form = webui._template_json(name)
                    self.assertIsNone(webui._validate_template_data(form))
                    saved = webui._serialize_template(form)
                    self.assertTrue(saved.startswith(NOTICE))
                    self.assertEqual(saved.count(HEADER[0]), 1)
                    copy = Path(tmp) / name
                    copy.write_text(saved)
                    before, task = engine.load(original)
                    after, new_task = engine.load(copy)
                    self.assertEqual(task, new_task)
                    self.assertEqual(before, replace(after, template_path=before.template_path,
                                                     template_revision=before.template_revision))

    def test_personal_template_has_no_project_copyright_injected(self):
        self.assertNotIn(HEADER[0], webui._serialize_template({"task": "personal"}))


if __name__ == "__main__":
    unittest.main()

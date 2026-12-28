# Copyright (c) 2026 wanglab @ Heriot-Watt (Heriot-Watt University)
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
# Original repository: https://github.com/cwanglab/cli-council

"""Use a private repo and a disposable local bare remote. No network or global hooks."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
HUMAN = "Co-Authored-By: Project Contributor <contributor@example.invalid>"
SUBJECT = "fix: handle claude model selection"
CREDITS = [
    "Co-Authored-By: Claude Opus 4.6 <noreply@anthropic.com>",
    "co-authored-by: Anthropic <noreply@example.invalid>",
    "Co-Authored-By: OpenAI Codex <codex@openai.com>",
    "Co-authored-by: Gemini CLI <gemini@example.invalid>",
    "Co-authored-by: Kimi <bot@example.invalid>",
    "Co-authored-by: Kimi K2.5 <bot@example.invalid>",
    "Co-authored-by: Claude Code (Anthropic) <bot@example.invalid>",
    "Co-authored-by: GitHub Copilot <copilot@github.com>",
    "Co-authored-by: Cursor Agent <cursoragent@cursor.com>",
    "Co-authored-by: Bot <123+claude[bot]@users.noreply.github.com>",
    "Generated with Claude Code",
    "AI-Generated-By: Codex",
    "Assisted-by: Gemini Code Assist",
    "Signed-off-by: Copilot [bot] <bot@example.invalid>",
    "🤖 Generated with [Claude Code](https://claude.ai/code)",
    "Claude-Session: fixture-id",
]


class AttributionGuard(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "guard fixture"
        self.remote = self.repo.parent / "bare.git"
        self.repo.mkdir()
        self.env = dict(PATH=os.environ["PATH"], HOME=tmp.name, GIT_CONFIG_NOSYSTEM="1",
                        GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="file")
        self.git("init", "-q", "-b", "main")
        self.git("init", "-q", "--bare", str(self.remote))
        for key, value in [("core.hooksPath", ".githooks"), ("user.name", "Project Maintainer"),
                           ("user.email", "project@example.invalid")]:
            self.git("config", "--local", key, value)
        shutil.copytree(ROOT / ".githooks", self.repo / ".githooks")
        (self.repo / "scripts").mkdir()
        self.guard = self.repo / "scripts" / "git_ai_guard.py"
        shutil.copyfile(ROOT / "scripts" / self.guard.name, self.guard)
        self.git("commit", "--allow-empty", "-qm", "Initial")

    def git(self, *args, ok=True, **env):
        result = subprocess.run(["git", *args], cwd=self.repo, env={**self.env, **env},
                                capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        return result.stdout.strip() if ok else result.stderr

    def check_ci(self, tip, ok):
        result = subprocess.run([sys.executable, "-I", str(self.guard), "check", tip],
                                cwd=self.repo, env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, ok, result.stderr)
        if not ok:
            self.assertIn("AI ", result.stderr)

    def test_normal_and_no_verify_keep_subject_human_and_body(self):
        body = "The claude and gemini adapters share this test."
        for extra in ([], ["--no-verify"]):
            with self.subTest(extra=extra):
                self.git("commit", *extra, "--allow-empty", "-qm", SUBJECT, "-m", body,
                         "-m", "\n".join([*CREDITS, HUMAN]))
                self.assertEqual(self.git("log", "-1", "--format=%B"),
                                 f"{SUBJECT}\n\n{body}\n\n{HUMAN}")
        self.check_ci("HEAD", True)
        self.git("push", str(self.remote), "HEAD:refs/heads/main")

    def test_commit_msg_filters_additions_after_editor(self):
        message = self.repo / "message"
        message.write_bytes((SUBJECT + "\r\n\r\n" + CREDITS[-1] + "\r\n" + HUMAN + "\r\n").encode())
        subprocess.run([".githooks/commit-msg", str(message)], env=self.env, cwd=self.repo, check=True)
        self.assertEqual(message.read_bytes(), (SUBJECT + "\r\n\r\n" + HUMAN + "\r\n").encode())

    def test_author_and_committer_are_rejected_even_with_no_verify(self):
        for role, env in (("author", {"GIT_AUTHOR_NAME": "Claude Code"}),
                          ("committer", {"GIT_COMMITTER_EMAIL": "noreply@openai.com"})):
            with self.subTest(role=role):
                error = self.git("commit", "--allow-empty", "--no-verify", "-m", SUBJECT,
                                 ok=False, **env)
                self.assertIn("AI " + role, error)
        self.assertIn("AI author", self.git("commit", "--allow-empty", "--no-verify", "-m",
                                           SUBJECT, "--author=Copilot <bot@example.invalid>", ok=False))

    def test_plumbing_and_intermediate_commits_cannot_bypass_push_or_ci(self):
        for message, env in [(SUBJECT + "\n\n" + CREDITS[0], {}),
                             (SUBJECT + "\n\n" + CREDITS[-1], {}),
                             (SUBJECT, {"GIT_AUTHOR_EMAIL": "noreply@anthropic.com"}),
                             (SUBJECT, {"GIT_COMMITTER_NAME": "Cursor Agent"})]:
            with self.subTest(message=message, env=env):
                bad = self.git("commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", message, **env)
                tip = self.git("commit-tree", "HEAD^{tree}", "-p", bad, "-m", "Clean tip")
                self.assertIn("AI ", self.git("push", str(self.remote), tip + ":refs/heads/main",
                                               ok=False))
                self.check_ci(tip, False)

    def test_tracked_files_scanned_from_commits_even_if_removed(self):
        path = self.repo / "source with spaces.txt"
        path.write_text("# " + CREDITS[-1] + "\n")
        self.git("add", path.name)
        self.git("commit", "-qm", "Add file")
        self.git("rm", path.name)
        self.git("commit", "-qm", "Remove file")
        self.assertIn(path.name, self.git("push", str(self.remote), "HEAD:refs/heads/main", ok=False))
        self.check_ci("HEAD", False)


if __name__ == "__main__":
    unittest.main()

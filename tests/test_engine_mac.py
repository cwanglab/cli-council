"""macOS entry points and adapter fingerprints. No desktop events or vendor commands."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

from council import adapters, engine, hostos, switching, tmuxio
from tests.test_switching import FakeClaude

ROOT = Path(__file__).resolve().parents[1]


class MacHelpers(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    @unittest.skipUnless(shutil.which("osacompile"), "macOS AppleScript compiler needed")
    def test_notification_and_picker_compile_without_displaying_ui(self):
        title = '等待 "选择" \\ 文件夹\n下一行'
        with patch.object(hostos, "IS_MAC", True), patch.object(hostos, "headless", return_value=False), \
                patch.object(hostos.subprocess, "run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = b"/tmp"
            hostos.notify(title, "额度不足，请处理 🚦")
            hostos.pick_dir(title)
        self.assertEqual(run.call_count, 2)
        for call in run.call_args_list:
            script = call.args[0][-1]
            result = subprocess.run(["osacompile", "-o", str(self.root / "check.scpt"), "-e", script],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("等待", script)
            self.assertNotIn("\\u", script)

    def test_terminal_script_quotes_title_socket_session_and_absolute_binary(self):
        binary = self.root / "fake tmux"
        binary.write_text("#!/bin/bash\nprintf '<%s>' \"$@\"\n")
        binary.chmod(0o700)
        session, socket = "a b; echo BAD", "test socket"
        with patch.object(hostos, "IS_MAC", True), patch.object(hostos, "headless", return_value=False), \
                patch.object(hostos, "_SOCKET", socket), patch.object(hostos.shutil, "which", return_value=str(binary)), \
                patch.object(hostos.subprocess, "run"):
            hostos.open_terminal_attached(self.root, session, 80, 24, "A's %s\x07\n中文", stem="test")
        # Never let an unqualified tmux command reach a real executable.
        p = subprocess.run(["/bin/bash", str(self.root / "test.command")], env={"PATH": "/usr/bin:/bin"},
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("A's %s", p.stdout)
        self.assertEqual(p.stdout.count("\x07"), 1)
        self.assertTrue(p.stdout.endswith(f"<-L><{socket}><attach><-t><{session}>"), p.stdout)

    def test_terminal_script_has_homebrew_fallback_without_a_resolved_binary(self):
        with patch.object(hostos, "IS_MAC", True), patch.object(hostos, "headless", return_value=False), \
                patch.object(hostos.shutil, "which", return_value=None), patch.object(hostos.subprocess, "run"):
            hostos.open_terminal_attached(self.root, "demo", 80, 24)
        script = (self.root / "demo.command").read_text()
        self.assertIn("/opt/homebrew/bin:/usr/local/bin", script)
        self.assertLess(script.index("export PATH"), script.index("exec tmux"))

    def test_workspace_key_canonicalises_links(self):
        (self.root / "ws").mkdir()
        alias = self.root / "alias"
        alias.symlink_to(self.root / "ws")
        self.assertEqual(engine.ws_key(alias), engine.ws_key(alias.resolve()))
        if sys.platform == "darwin":
            self.assertEqual(engine.ws_key("/tmp"), engine.ws_key("/private/tmp"))

    @unittest.skipUnless(sys.platform == "darwin", "macOS path bootstrap")
    def test_noninteractive_path_for_module_and_launcher(self):
        env = dict(os.environ, HOME=str(self.root), PATH="/usr/bin:/bin")
        paths = ["/opt/homebrew/bin", "/usr/local/bin", str(self.root / ".local/bin"),
                 str(self.root / ".kimi-code/bin")]
        py = self.root / "py"
        py.mkdir()
        fake = py / "python3"
        fake.write_text('#!/bin/bash\nprintf "%s" "$PATH"\n')
        fake.chmod(0o700)
        env["PATH"] = f"{py}:/usr/bin:/bin"
        for cmd in ([sys.executable, "-B", "-c", 'import os,council.tmuxio;print(os.environ["PATH"])'],
                    ["/bin/bash", str(ROOT / "bin" / "council"), "--help"]):
            result = subprocess.run(cmd, env=env, cwd=ROOT, capture_output=True, text=True, check=True)
            parts = result.stdout.strip().split(":")
            self.assertEqual(parts[0], str(py))
            for path in paths:
                self.assertEqual(parts.count(path), 1, result.stdout)

    @unittest.skipUnless(shutil.which("tmux"), "tmux needed for private socket test")
    def test_bound_capture_and_bracketed_paste_use_one_private_pane(self):
        socket = "cc-bound-" + uuid.uuid4().hex[:10]
        self.addCleanup(subprocess.run, ["tmux", "-L", socket, "kill-server"], capture_output=True)
        subprocess.run(["tmux", "-f", "/dev/null", "-L", socket, "new-session", "-d", "-s", "demo",
                        "-c", str(self.root), "cat"], check=True)
        tmuxio._tmux("set-option", "-t", "demo", "@council_cli", "echo", socket=socket)
        pane = tmuxio.pane_info("demo", socket=socket)
        self.assertEqual(pane.identity[-1], "echo")
        self.assertIsNone(tmuxio.pane_info("dem", socket=socket))
        phases = []
        tmuxio.dispatch_line(pane.target, "private echo test", socket=socket,
                             cancel=lambda: False, before_write=phases.append)
        self.assertEqual(phases, [False, True])
        frame = tmuxio.capture_result(pane.target, socket=socket, lines=0)
        self.assertTrue(frame.ok)
        self.assertIn("private echo test", frame.text)
        self.assertEqual(pane.identity, tmuxio.pane_info("demo", socket=socket).identity)


class AdapterCoverage(unittest.TestCase):
    def test_agy_effort_footers_and_banner(self):
        ad = adapters.get("agy")
        for effort in ["low", "medium", "high", "xhigh", "max"]:
            with self.subTest(effort=effort):
                footer = "accept-edits · Gemini 4 Neon · " + effort
                self.assertTrue(ad.is_ready(footer))
                self.assertEqual(ad.identity(footer), "Gemini 4 Neon · " + effort)
                self.assertEqual(ad.identity(f"Gemini 4 Neon ({effort.title()})").lower(),
                                 "gemini 4 neon · " + effort)

    def test_best_uses_council_alias_and_session_only_switch(self):
        with tempfile.TemporaryDirectory() as d, patch.object(switching, "CLAUDE_ALIASES",
                                                                Path(d) / "alias.json", create=True):
            switching.CLAUDE_ALIASES.write_text(json.dumps({"best": "claude-opus-5-5"}))
            io = FakeClaude()
            self.assertEqual(switching.switch(io, "claude", "best", ""), "")
            self.assertEqual(io.current, "Opus 5.5")
            self.assertEqual(io.keys[-1], "s")
            self.assertNotIn("Enter", io.keys)
            switching.CLAUDE_ALIASES.write_text("{}")
            self.assertTrue(switching.switch(io, "claude", "best", ""))
            self.assertEqual(io.keys.count("s"), 1)

    def test_new_claude_family_without_spinner_false_positive(self):
        self.assertEqual(switching._claude_target("claude-alpha-6-1"), ("alpha", "6.1"))
        ad = adapters.get("claude")
        self.assertEqual(ad.identity("Alpha 6.1 with high effort · Claude Max"), "Alpha 6.1 · high")
        self.assertEqual(ad.identity("Set model to Alpha 6.1 for this session only with max effort"),
                         "Alpha 6.1 · max")
        self.assertEqual(ad.identity("✢ Roosting… (11m · ↓44.5k tokens · thinking more with max effort)"), "")

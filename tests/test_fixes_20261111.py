"""2026-11-11 — council sessions keep tmux's mouse off (tmux 3.8 turned it on by default).

On tmux 3.8 (mouse on by default) one wheel scroll in a terminal attached to a council session put the pane into
copy-mode. The engine's next paste then arrived without bracketed-paste markers and copy-mode ate its Enter, so the
dispatch never submitted (measured 2026-11-11, tmux 3.8). The web stream also switched xterm.js into mouse reporting.

Contract (council/tmuxio.py: new_session):
- a session made by new_session has mouse off;
- a wheel event from an attached terminal does not put the pane into copy-mode;
- the web stream of such a session never turns mouse reporting on (no ESC[?1000h / 1002h / 1003h / 1006h).
Real tmux on a private -L socket; the pane runs a plain shell. No AI CLI, never the cli-council socket.
"""
from __future__ import annotations

import os
import pty
import select
import shutil
import subprocess
import tempfile
import time
import unittest
import uuid
from unittest import mock

from council import tmuxio, webui

SESSION = "cctest_mouse"
MOUSE_ON = (b"\x1b[?1000h", b"\x1b[?1002h", b"\x1b[?1003h", b"\x1b[?1006h")


def _drain(fd: int, seconds: float) -> bytes:
    out, end = b"", time.time() + seconds
    while time.time() < end:
        if select.select([fd], [], [], 0.1)[0]:
            try:
                out += os.read(fd, 65536)
            except OSError:
                break
    return out


@unittest.skipUnless(shutil.which("tmux"), "tmux is required")
class CouncilSessionMouseOff(unittest.TestCase):
    def setUp(self):
        self.socket = "cctest" + uuid.uuid4().hex[:8]
        self.addCleanup(subprocess.run, ["tmux", "-L", self.socket, "kill-server"], capture_output=True)
        cwd = tempfile.mkdtemp(prefix="cc-mouse-")
        self.addCleanup(shutil.rmtree, cwd, ignore_errors=True)
        tmuxio.new_session(SESSION, [], cwd=cwd, width=120, height=30, socket=self.socket)

    def test_mouse_option_off(self):
        r = tmuxio._tmux("show-options", "-t", SESSION, "-v", "mouse", socket=self.socket)
        self.assertEqual(r.stdout.decode().strip(), "off")

    def test_wheel_in_attached_terminal_does_not_enter_copy_mode(self):
        master, slave = pty.openpty()
        env = {k: v for k, v in os.environ.items() if k != "TMUX"}
        env["TERM"] = "xterm-256color"
        proc = subprocess.Popen(["tmux", "-L", self.socket, "attach-session", "-t", SESSION],
                                stdin=slave, stdout=slave, stderr=slave, start_new_session=True, env=env)
        os.close(slave)
        try:
            for _ in range(50):                            # wait until the client is attached
                _drain(master, 0.1)
                if tmuxio._tmux("list-clients", socket=self.socket).stdout.strip():
                    break
            _drain(master, 0.5)
            os.write(master, b"\x1b[<64;10;5M")             # SGR mouse report: wheel up
            _drain(master, 0.8)
            mode = tmuxio._tmux("display-message", "-p", "-t", SESSION, "#{pane_in_mode}",
                                socket=self.socket).stdout.decode().strip()
            self.assertEqual(mode, "0", "a wheel scroll must not put a council pane into copy-mode")
        finally:
            proc.terminate()
            proc.wait(timeout=5)
            os.close(master)

    def test_stream_never_enables_mouse_reporting(self):
        with mock.patch.object(webui, "_STREAM_HEARTBEAT_S", 0.2):
            gen = webui._term_stream_events(SESSION, socket=self.socket)
            try:
                self.assertEqual(next(gen)[0], "meta")
                seen, end = b"", time.time() + 2.0
                while time.time() < end:
                    kind, payload = next(gen)
                    if kind == "data":
                        seen += payload
                    elif kind == "exit":
                        break
            finally:
                gen.close()
        self.assertTrue(seen, "the stream drew nothing")
        for seq in MOUSE_ON:
            self.assertNotIn(seq, seen)


if __name__ == "__main__":
    unittest.main(verbosity=2)

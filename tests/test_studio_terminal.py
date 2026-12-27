"""Cli-Council terminal API integration with a disposable, isolated tmux server.

Only a local Python echo process is started. No AI CLI, user tmux socket,
shell startup file, or tmux configuration is used. TemporaryDirectory respects
TMPDIR. Optional CLI_COUNCIL_TEST_ARTIFACT_DIR preserves captures and the command
audit after cleanup; otherwise all test files are removed.

Official tmux manual: https://man.openbsd.org/tmux.1
  -S chooses an explicit socket path; -f selects the configuration file.
  A multi-argument new-session runs the program directly, without sh -c.
  resize-window -x/-y sets dimensions and switches window-size to manual.
  capture-pane -p prints content; negative -S includes scrollback.
The same reference is shipped in tmux's man/man1/tmux.1 installation.

This tests the real capture/input API path, not browser viewport scrolling.
"""
from __future__ import annotations

from contextlib import ExitStack
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))


@unittest.skipUnless(shutil.which('tmux'), 'tmux is required for the isolated terminal test')
class StudioTerminalTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory(prefix='cct-')))
        self.socket = self.root / 'socket'
        if len(os.fsencode(self.socket)) >= 100:
            self.skipTest('TMPDIR path is too long for a portable Unix-domain socket')
        self.tmux_binary = shutil.which('tmux')
        self.session = 'cctest_echo'
        self.marker = 'CC_READY_' + uuid.uuid4().hex[:8] + '> '
        self.commands = []
        self.command_results = []
        self.captures = {}
        self.cleaned = False
        self.stack.callback(self.cleanup_server)
        self.env = dict(os.environ)
        self.env.pop('TMUX', None)
        self.env.pop('TMUX_PANE', None)
        self.env['PYTHONDONTWRITEBYTECODE'] = '1'
        self.env['TERM'] = 'xterm-256color'

        from council import studio, tmuxio, webui
        self.studio, self.tmuxio, self.webui = studio, tmuxio, webui
        # These are separate module references, not a global subprocess monkeypatch:
        # the test runner alone may launch tmux, after checking its full -S prefix.
        forbidden = Mock(side_effect=AssertionError('Unadapted production subprocess call'))
        blocked_processes = SimpleNamespace(run=forbidden, Popen=forbidden)
        self.stack.enter_context(patch.object(tmuxio, 'subprocess', blocked_processes))
        self.stack.enter_context(patch.object(webui, 'subprocess', blocked_processes))
        self.stack.enter_context(patch.object(tmuxio, '_tmux', self.adapt_tmux))
        # session_exists bypasses _tmux in production; explicitly redirect it too.
        self.stack.enter_context(patch.object(tmuxio, 'session_exists',
            lambda name, socket=tmuxio.SOCKET: self.tmux('has-session', '-t', name, check=False).returncode == 0))
        self.stack.enter_context(patch.object(webui, 'ROOT', self.root))
        self.stack.enter_context(patch.object(webui, '_any_running', return_value=False))
        self.stack.enter_context(patch.object(webui, '_identity', return_value='local-python-echo'))
        self.record = self.stack.enter_context(patch.object(webui.ledger, 'record'))

        fixture = self.root / 'echo.py'
        fixture.write_text(
            'import sys\n'
            'for number in range(260):\n'
            '    print("CC_OUTPUT_%03d" % number)\n'
            'while True:\n'
            '    try:\n'
            f'        line = input({self.marker!r})\n'
            '    except EOFError:\n'
            '        break\n'
            '    print("CC_ECHO:" + line, flush=True)\n', encoding='utf-8')
        # Multiple argv elements cause direct exec: no shell or user RC files.
        started = self.tmux('new-session', '-d', '-s', self.session, '-x', '80', '-y', '24',
                            '-c', str(self.root), sys.executable, '-I', '-u', str(fixture))
        self.assertTrue(self.socket.exists(), 'Private tmux socket was not created: '
                        + started.stderr.decode(errors='replace'))
        self.wait_for_tail(self.marker)

    def tmux(self, *args, input_bytes=None, check=True):
        allowed = {'new-session', 'has-session', 'capture-pane', 'send-keys',
                   'display-message', 'resize-window', 'set-option', 'pipe-pane', 'kill-server'}
        if not args or args[0] not in allowed:
            raise AssertionError('Unexpected tmux command: ' + repr(args))
        command = [self.tmux_binary, '-f', '/dev/null', '-S', str(self.socket), *args]
        if '-L' in command or command[4] != str(self.socket):
            raise AssertionError('A test command attempted to escape its private socket')
        self.commands.append(command)
        result = subprocess.run(command, input=input_bytes, capture_output=True,
                                env=self.env, cwd=self.root, timeout=10)
        self.command_results.append({'command': args[0], 'returncode': result.returncode,
                                     'stderr': result.stderr.decode(errors='replace')})
        if check and result.returncode:
            raise AssertionError('Isolated tmux failed: ' + result.stderr.decode(errors='replace'))
        return result

    def adapt_tmux(self, *args, socket=None, input_text=None, check=True):
        # The legacy socket argument must never be forwarded to the real executable.
        return self.tmux(*args, input_bytes=input_text.encode() if input_text is not None else None,
                         check=check)

    def request(self, method, path, payload=None):
        handler = object.__new__(self.studio.StudioHandler)
        handler.path = path
        body = json.dumps(payload).encode() if payload is not None else b''
        handler.headers = {'Content-Length': str(len(body))}
        handler.rfile, handler.wfile = io.BytesIO(body), io.BytesIO()
        codes = []
        handler.send_response = lambda code, *args: codes.append(code)
        handler.send_header = lambda *args: None
        handler.end_headers = lambda: None
        getattr(handler, 'do_' + method)()
        self.assertEqual(len(codes), 1)
        return codes[0], json.loads(handler.wfile.getvalue())

    def capture(self):
        code, result = self.request('GET', '/api/term?session=' + self.session)
        self.assertEqual(code, 200)
        self.assertTrue(result['alive'])
        return result['text']

    def wait_for_tail(self, expected):
        deadline, text = time.monotonic() + 8, ''
        while time.monotonic() < deadline:
            text = self.capture()
            # capture-pane omits right-padding unless -N is requested; normalize
            # the prompt's cosmetic trailing space, not its identifying content.
            if expected.rstrip() in text and text.rstrip().endswith(self.marker.rstrip()):
                return text
            time.sleep(0.05)
        self.fail('Expected terminal output or bottom input marker missing:\n' + text)

    def test_tail_input_and_resize_through_original_api(self):
        initial = self.capture()
        self.assertIn('CC_OUTPUT_259', initial)
        self.assertNotIn('CC_OUTPUT_000', initial, 'Fixture must exceed the captured history range')
        for width, height in ((80, 24), (40, 10), (200, 50)):
            with self.subTest(size=f'{width}x{height}'):
                self.tmux('resize-window', '-t', self.session, '-x', str(width), '-y', str(height))
                actual = self.tmux('display-message', '-p', '-t', self.session,
                                   '#{pane_width}x#{pane_height}').stdout.decode().strip()
                self.assertEqual(actual, f'{width}x{height}')
                self.wait_for_tail(self.marker)
                phrase = f'input_{width}x{height}'
                self.assertEqual(self.request('POST', '/api/keys', {
                    'session': self.session, 'text': phrase, 'enter': False}), (200, {'ok': True}))
                # The literal text is visible in the composer, with no echo response
                # until the separate Enter request reaches the same pane.
                deadline, pasted = time.monotonic() + 5, ''
                while time.monotonic() < deadline:
                    pasted = self.capture()
                    if phrase in pasted:
                        break
                    time.sleep(0.05)
                self.assertIn(phrase, pasted)
                self.assertNotIn('CC_ECHO:' + phrase, pasted)
                self.assertEqual(self.request('POST', '/api/keys', {
                    'session': self.session, 'key': 'Enter'}), (200, {'ok': True}))
                text = self.wait_for_tail('CC_ECHO:' + phrase)
                self.assertIn('CC_ECHO:' + phrase, text)
                self.assertEqual(text.rstrip().splitlines()[-1], self.marker.rstrip())
                self.captures[f'{width}x{height}'] = text
        self.assertEqual(self.record.call_count, 6)
        for call in self.record.call_args_list:
            self.assertEqual(call.args[0].resolve(), self.root.resolve())

    def test_tmux_formats_in_workspace_and_pipe_paths_stay_literal(self):
        # Keep the test off login shells and user startup files even for new_session().
        self.tmux('set-option', '-g', 'default-shell', '/bin/sh')
        self.tmux('set-option', '-g', 'default-command', 'exec /bin/cat')
        session = 'cctest_path'
        workspace = self.root / "project #S #{session_name} #1"
        workspace.mkdir()
        self.tmuxio.new_session(session, [], str(workspace))
        with self.subTest(target='workspace'):
            self.assertEqual(Path(self.tmuxio.pane_path(session)).resolve(), workspace.resolve())
        with self.subTest(target='log'):
            log = self.root / "team's #S #{session_name} ##.log"
            self.assertTrue(self.tmuxio.pipe_pane(session, str(log)))
            self.tmux('send-keys', '-t', session, 'log-ready', 'Enter')
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if log.exists() and b'log-ready' in log.read_bytes():
                    break
                time.sleep(0.05)
            self.assertTrue(log.exists(), sorted(p.name for p in self.root.glob('*.log')))
            self.assertIn('log-ready', log.read_text())
            self.assertEqual(list(self.root.glob('*.log')), [log])

    def test_leading_dashes_reach_cat_verbatim(self):
        # Direct argv avoids shell parsing. Check the bytes cat received, not terminal echo.
        session = 'cctest_cat'
        received = self.root / 'received'
        self.tmux('new-session', '-d', '-s', session, '-c', str(self.root),
                  '/bin/sh', '-c', 'stty -echo && exec /bin/cat > received')
        deadline = time.monotonic() + 5
        while not received.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(received.exists())
        lines = ['--resume', '-5', '-l', '-R', '-X cancel', '-t other', '--', '-', '- a list item']
        for text in lines:
            with self.subTest(text=text):
                self.assertEqual(self.request('POST', '/api/keys', {'session': session, 'text': text}),
                                 (200, {'ok': True}))
        expected = ''.join(line + '\n' for line in lines).encode()
        deadline = time.monotonic() + 5
        while received.stat().st_size < len(expected) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(received.read_bytes(), expected)
        self.captures['cat'] = received.read_text()

    def cleanup_server(self):
        try:
            stopped = self.tmux('kill-server', check=False)
            self.cleaned = (stopped.returncode == 0 and
                            self.tmux('has-session', '-t', self.session, check=False).returncode != 0)
        finally:
            artifact_dir = os.environ.get('CLI_COUNCIL_TEST_ARTIFACT_DIR')
            if artifact_dir:
                destination = Path(artifact_dir)
                destination.mkdir(parents=True, exist_ok=True)
                for size, text in self.captures.items():
                    (destination / f'capture-{size}.txt').write_text(text, encoding='utf-8')
                (destination / 'terminal-audit.json').write_text(json.dumps({
                    'software': 'Cli-Council', 'session': self.session,
                    'socket': str(self.socket), 'private_server_cleaned': self.cleaned,
                    'program': 'isolated local Python echo; no AI CLI',
                    'sizes_completed': list(self.captures), 'commands': self.commands,
                    'command_results': self.command_results,
                    'upstream_reference': 'https://man.openbsd.org/tmux.1',
                    'scope': 'Real terminal API capture and input; browser scrolling is a separate test.'
                }, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        self.assertTrue(self.cleaned, 'Private tmux server was not terminated')


if __name__ == '__main__':
    unittest.main(verbosity=2)

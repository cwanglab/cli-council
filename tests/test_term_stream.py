"""Live terminal stream (0.13.0) tests: SSE framing, route contracts, real tmux.

Contract tests use no HTTP listener and no tmux. The integration section drives
_term_stream_events directly against a disposable, isolated tmux server (-L
unique name) running a local `cat` echo process — no AI CLI, no user socket.
"""
from __future__ import annotations

import base64
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))


class StreamContractTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for entry in ('subprocess.run', 'subprocess.Popen', 'subprocess.call',
                      'subprocess.check_call', 'subprocess.check_output',
                      'os.system', 'os.popen'):
            self.stack.enter_context(patch(entry, side_effect=AssertionError(
                'Unexpected external command: ' + entry)))
        from council import studio, webui
        self.studio, self.webui = studio, webui
        self.temp = self.stack.enter_context(tempfile.TemporaryDirectory(
            prefix='cli-council-stream-'))
        self.root = Path(self.temp).resolve()
        (self.root / 'templates').mkdir()
        self.stack.enter_context(patch.object(webui, 'ROOT', self.root))
        self.stack.enter_context(patch.object(webui, '_templates', return_value=[]))

    def request(self, path):
        handler = object.__new__(self.studio.StudioHandler)
        handler.path = path
        handler.headers = {'Content-Length': '0'}
        handler.rfile = io.BytesIO(b'')
        handler.wfile = io.BytesIO()
        status, headers = [], {}
        handler.send_response = lambda code, *args: status.append(code)
        handler.send_header = lambda key, value: headers.__setitem__(key.lower(), value)
        handler.end_headers = lambda: None
        handler.do_GET()
        self.assertEqual(len(status), 1, (path, status))
        return status[0], headers, handler.wfile.getvalue()

    def request_json(self, path):
        code, headers, body = self.request(path)
        self.assertTrue(headers.get('content-type', '').startswith('application/json'))
        return code, json.loads(body)

    def test_stream_route_validation(self):
        code, body = self.request_json('/api/term/stream?session=evil')
        self.assertEqual((code, 'error' in body), (400, True))
        with patch.object(self.webui.tmuxio, 'session_exists', return_value=False):
            code, body = self.request_json('/api/term/stream?session=ccabc_alpha')
        self.assertEqual((code, 'error' in body), (404, True))

    def test_vendor_whitelist_and_traversal(self):
        for url, mime in (('/vendor/xterm.js', 'text/javascript'),
                          ('/vendor/xterm.css', 'text/css'),
                          ('/vendor/addon-fit.js', 'text/javascript')):
            with self.subTest(asset=url):
                code, headers, body = self.request(url)
                self.assertEqual(code, 200)
                self.assertTrue(headers['content-type'].startswith(mime))
                self.assertGreater(len(body), 1000)
        for url in ('/vendor/../webui.py', '/vendor/%2e%2e%2fwebui.py',
                    '/vendor/xterm.min.js', '/vendor/', '/vendor//etc/passwd',
                    '/vendor/..\\webui.py'):
            with self.subTest(traversal=url):
                self.assertEqual(self.request(url)[0], 404)

    def test_sse_frame_formats(self):
        f = self.webui._sse_frame('meta', {'cols': 180, 'rows': 42})
        self.assertEqual(f, b'event: meta\ndata: {"cols": 180, "rows": 42}\n\n')
        f = self.webui._sse_frame('data', b'hello')
        self.assertEqual(f, b'data: aGVsbG8=\n\n')
        self.assertEqual(base64.b64decode(f.split(b': ', 1)[1]), b'hello')
        f = self.webui._sse_frame('ping', b'')
        self.assertEqual(f, b': ping\n\n')
        f = self.webui._sse_frame('exit', '会话结束')
        self.assertEqual(json.loads(f.decode().split('data: ', 1)[1]),
                         {'reason': '会话结束'})

    def test_page_has_xterm_hooks(self):
        for label, page in (('original', self.webui.PAGE),
                            ('studio', self.studio.build_page())):
            with self.subTest(page=label):
                for needle in ('/vendor/xterm.js', '/vendor/xterm.css',
                               '/api/term/stream', 'EventSource', 'XTERM_READY',
                               'xhost', 'upgradeTerm', 'xtermInput',
                               'teardownTerm', 'resetXterms'):
                    self.assertIn(needle, page, (label, needle))


@unittest.skipUnless(shutil.which('tmux'), 'tmux is required for the stream test')
class StreamIntegrationTests(unittest.TestCase):
    """Real tmux, isolated -L socket, local `cat` echo — no AI CLI involved."""

    def setUp(self):
        self.socket = 'cctest' + uuid.uuid4().hex[:8]
        self.session = 'cctest_echo'
        self.addCleanup(subprocess.run,
                        ['tmux', '-L', self.socket, 'kill-server'],
                        capture_output=True)
        subprocess.run(['tmux', '-L', self.socket, 'new-session', '-d',
                        '-s', self.session, '-x', '120', '-y', '30', 'cat'],
                       check=True, capture_output=True)

    def tmux(self, *args):
        return subprocess.run(['tmux', '-L', self.socket, *args],
                              check=True, capture_output=True)

    def test_stream_roundtrip_and_session_survives_detach(self):
        from council import webui
        self.tmux('set-option', '-t', self.session, 'status', 'on')
        gen = webui._term_stream_events(self.session, socket=self.socket)
        kind, meta = next(gen)
        self.assertEqual(kind, 'meta')
        # pane 120×30 加客户端的一行状态栏;只给 30 行时窗格第一行显示不出来
        self.assertEqual((meta['cols'], meta['rows']), (120, 31))
        kind, first = next(gen)          # attach 连上后的首帧全屏重绘
        self.assertEqual(kind, 'data')
        self.tmux('send-keys', '-t', self.session, '-l', 'HELLO_STREAM_42')
        seen = bytearray(first)
        for _ in range(20):              # 读到我们敲进去的回显为止
            kind, payload = next(gen)
            if kind == 'data':
                seen += payload
            if b'HELLO_STREAM_42' in seen:
                break
        self.assertIn(b'HELLO_STREAM_42', bytes(seen))
        gen.close()                      # 模拟浏览器断开:只杀 attach 客户端
        alive = subprocess.run(['tmux', '-L', self.socket, 'has-session',
                                '-t', self.session], capture_output=True)
        self.assertEqual(alive.returncode, 0, '断开网页流不得杀掉 tmux 会话')

    def test_exit_event_when_session_dies(self):
        from council import webui
        gen = webui._term_stream_events(self.session, socket=self.socket)
        next(gen)                        # meta
        next(gen)                        # 首帧
        self.tmux('kill-session', '-t', self.session)
        for _ in range(20):
            kind, payload = next(gen)
            if kind == 'exit':
                break
        self.assertEqual(kind, 'exit', '会话死亡必须收到 exit 事件')
        gen.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)

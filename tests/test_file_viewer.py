"""In-browser artifact viewer (0.12.0, review item #2) contracts.

Covers GET /api/file added to council/webui.py: same-handler routing, the
_top-level-files-only_ allowlist, binary detection and the 256 KB cap.
No HTTP listener, tmux or vendor processes; external commands are blocked.
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))


class FileViewerTests(unittest.TestCase):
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
            prefix='cli-council-fileview-'))
        self.root = Path(self.temp).resolve()
        (self.root / 'templates').mkdir()
        self.ws = self.root / 'ws'
        self.ws.mkdir()
        self.stack.enter_context(patch.object(webui, 'ROOT', self.root))
        self.stack.enter_context(patch.object(webui, '_templates', return_value=[]))
        (self.ws / 'REPORT.md').write_text('# 报告\n正文内容\n', encoding='utf-8')
        (self.ws / 'data.bin').write_bytes(b'\x00\x01\x02binary')
        (self.ws / 'subdir').mkdir()

    def request_json(self, path):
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
        self.assertTrue(headers.get('content-type', '').startswith('application/json'))
        return status[0], json.loads(handler.wfile.getvalue())

    def url(self, name):
        from urllib.parse import quote
        return f'/api/file?workspace={quote(str(self.ws))}&name={quote(name)}'

    def test_text_file_roundtrip(self):
        code, body = self.request_json(self.url('REPORT.md'))
        self.assertEqual(code, 200)
        self.assertEqual(body, {'ok': True, 'name': 'REPORT.md',
                                'size': len('# 报告\n正文内容\n'.encode()),
                                'binary': False, 'truncated': False,
                                'text': '# 报告\n正文内容\n'})

    def test_traversal_and_hidden_dirs_rejected(self):
        for name in ('../webui.py', 'a/b', '.council', '.council/x', '..', '.',
                     '', 'sub\\..\\x'):
            with self.subTest(name=name):
                code, body = self.request_json(self.url(name))
                self.assertEqual(code, 400, body)
                self.assertIn('error', body)

    def test_directory_and_missing_rejected(self):
        code, body = self.request_json(self.url('subdir'))
        self.assertEqual((code, 'error' in body), (400, True))
        code, body = self.request_json(self.url('nope.md'))
        self.assertEqual((code, 'error' in body), (404, True))

    def test_symlink_escaping_workspace_rejected(self):
        outside = self.root / 'secret.txt'
        outside.write_text('secret', encoding='utf-8')
        link = self.ws / 'link.txt'
        try:
            os.symlink(outside, link)
        except OSError:
            self.skipTest('symlink not permitted on this platform')
        code, body = self.request_json(self.url('link.txt'))
        self.assertEqual((code, 'error' in body), (400, True))

    def test_binary_sniffing(self):
        code, body = self.request_json(self.url('data.bin'))
        self.assertEqual(code, 200)
        self.assertEqual(body, {'ok': True, 'name': 'data.bin', 'size': 9,
                                'binary': True})
        self.assertNotIn('text', body)

    def test_large_file_truncated_at_cap(self):
        big = self.ws / 'big.log'
        payload = 'x' * (self.webui._FILE_VIEW_CAP + 4096)
        big.write_text(payload, encoding='utf-8')
        code, body = self.request_json(self.url('big.log'))
        self.assertEqual(code, 200)
        self.assertTrue(body['truncated'])
        self.assertEqual(len(body['text']), self.webui._FILE_VIEW_CAP)
        self.assertEqual(body['size'], len(payload))

    def test_viewer_dom_present_in_both_pages(self):
        for label, page in (('original', self.webui.PAGE),
                            ('studio', self.studio.build_page())):
            with self.subTest(page=label):
                for ident in ('id="files"', 'id="fileviewbar"',
                              'id="fileviewname"', 'id="fileview"'):
                    self.assertEqual(page.count(ident), 1, (label, ident))
                for fn in ('viewFile(', 'closeFileView(', 'paintFiles('):
                    self.assertIn(fn, page, (label, fn))


if __name__ == '__main__':
    unittest.main(verbosity=2)

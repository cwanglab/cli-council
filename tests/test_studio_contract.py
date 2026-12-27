"""Cli-Council Studio contracts; no HTTP listener, tmux or vendor processes.

Run with PYTHONDONTWRITEBYTECODE=1. Temporary files use the platform temporary
directory; set TMPDIR to choose an isolated location. External commands are blocked.
These tests exercise routing and payload preservation, not live CLI behavior.
"""
from __future__ import annotations

import io
import json
from collections import Counter
from contextlib import ExitStack
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import unittest
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))


class PageContract(HTMLParser):
    def __init__(self, text):
        super().__init__(convert_charrefs=False)
        self.ids = []
        self.events = []
        self.scripts = []
        self.assets = []
        self.script = None
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if 'id' in attrs:
            self.ids.append(attrs['id'])
        for name, value in attrs.items():
            if name.startswith('on'):
                self.events.append((tag, name, value))
        for name in ('src', 'href'):
            value = attrs.get(name) or ''
            if value.startswith('/studio-assets/'):
                self.assets.append(value)
        if tag == 'script':
            self.script = [] if not attrs.get('src') else None

    def handle_data(self, data):
        if self.script is not None:
            self.script.append(data)

    def handle_endtag(self, tag):
        if tag == 'script' and self.script is not None:
            self.scripts.append(''.join(self.script))
            self.script = None


class StudioContractTests(unittest.TestCase):
    """Every test patches subprocess calls before importing the new module."""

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
            prefix='cli-council-studio-'))
        self.root = Path(self.temp).resolve()
        (self.root / 'templates').mkdir()
        self.template = self.root / 'templates' / 'fixture.toml'
        self.template.write_text('task = "fixture"\n', encoding='utf-8')
        self.stack.enter_context(patch.object(webui, 'ROOT', self.root))
        self.stack.enter_context(patch.object(webui, '_templates', return_value=['fixture.toml']))

    def request(self, method, path, payload=None):
        handler = object.__new__(self.studio.StudioHandler)
        handler.path = path
        body = json.dumps(payload).encode() if payload is not None else b''
        handler.headers = {'Content-Length': str(len(body))}
        handler.rfile = io.BytesIO(body)
        handler.wfile = io.BytesIO()
        status, headers = [], {}
        handler.send_response = lambda code, *args: status.append(code)
        handler.send_header = lambda key, value: headers.__setitem__(key.lower(), value)
        handler.end_headers = lambda: None
        getattr(handler, 'do_' + method)()
        self.assertEqual(len(status), 1, (method, path, status))
        return status[0], headers, handler.wfile.getvalue()

    def request_json(self, method, path, payload=None):
        code, headers, body = self.request(method, path, payload)
        self.assertTrue(headers.get('content-type', '').startswith('application/json'))
        return code, json.loads(body)

    def test_original_page_and_post_handler_are_unchanged(self):
        before = self.webui.PAGE.encode()
        self.studio.build_page()
        self.assertEqual(self.webui.PAGE.encode(), before)
        self.assertIs(self.studio.StudioHandler.do_POST, self.webui.Handler.do_POST)
        code, _, body = self.request('GET', '/')
        self.assertEqual(code, 200)
        self.assertEqual(body, before)

    def test_original_ids_business_scripts_and_handlers_survive_once(self):
        old = PageContract(self.webui.PAGE)
        new = PageContract(self.studio.build_page())
        self.assertTrue(old.ids)
        self.assertTrue(old.scripts)
        self.assertEqual(len(new.ids), len(set(new.ids)), 'Duplicate DOM ids')
        for ident in old.ids:
            with self.subTest(original_id=ident):
                self.assertEqual(new.ids.count(ident), 1)
        for ident in set(new.ids) - set(old.ids):
            with self.subTest(added_id=ident):
                # Shared palette widget keeps its established id; the uniqueness
                # assertion above still protects the original page's ids.
                self.assertTrue(ident.startswith(('studio-', 'appearance-'))
                                or ident == 'theme-options', ident)
        missing_scripts = Counter(old.scripts) - Counter(new.scripts)
        self.assertFalse(missing_scripts, 'Original inline business script was changed or removed')
        self.assertFalse(Counter(old.events) - Counter(new.events),
                         'Original inline event handlers were changed or removed')

    def test_eight_get_api_contracts(self):
        cases = [
            ('/api/state?workspace=' + str(self.root), '_state', (self.root,), {}),
            ('/api/template?name=fixture.toml', '_template_json', ('fixture.toml',), {}),
            ('/api/feedback', '_feedback_list', (), {}),
            ('/api/models?refresh=1', '_catalog', (), {}),     # GET 只读缓存;刷新走 POST(会装新版本、发验证调用)
            ('/api/files?workspace=' + str(self.root), '_files', (self.root,), {}),
            ('/api/roles?template=fixture.toml&workspace=' + str(self.root),
             '_roles', ('fixture.toml', str(self.root)), {}),
        ]
        for url, helper, args, kwargs in cases:
            with self.subTest(route=url), patch.object(self.webui, helper,
                    return_value={'route': helper, 'probe': ['原样', 42]}) as mocked:
                code, body = self.request_json('GET', url)
                self.assertEqual(code, 200)
                self.assertEqual(body, {'route': helper, 'probe': ['原样', 42]})
                mocked.assert_called_once_with(*args, **kwargs)
        code, body = self.request_json('GET', '/api/template_raw?name=fixture.toml')
        self.assertEqual((code, body), (200, {'text': 'task = "fixture"\n'}))
        with patch.object(self.webui.tmuxio, 'session_exists', return_value=True) as exists, \
             patch.object(self.webui.tmuxio, 'capture', return_value='\x1b[32mREAL\n') as capture, \
             patch.object(self.webui, '_identity', return_value='fixture-cli'):
            code, body = self.request_json('GET', '/api/term?session=ccabc_alpha')
            self.assertEqual(code, 200)
            self.assertEqual(body, {'alive': True, 'text': '\x1b[32mREAL\n', 'identity': 'fixture-cli'})
            exists.assert_called_once_with('ccabc_alpha')
            capture.assert_called_once_with('ccabc_alpha', lines=60, esc=True)

    def test_fourteen_post_api_contracts(self):
        forwarded = {
            '/api/run': '_start_run', '/api/resume': '_start_resume',
            '/api/plan': '_start_plan', '/api/feedback': '_feedback_add',
            '/api/inject': '_inject_prompt', '/api/keys': '_send_keys',
            '/api/template': '_save_template', '/api/template_rename': '_rename_template',
            '/api/openws': '_openws', '/api/model_defaults': '_save_model_defaults',
        }
        payload = {'template': 'fixture.toml', 'workspace': str(self.root),
                   'task': '保留完整任务\n第二行', 'session': 'ccabc_alpha',
                   'text': '多行草稿\n不提交', 'submit': False, 'enter': False,
                   'confirm': False, 'fresh': True, 'extra': {'nested': [1, '原样']}}
        for url, helper in forwarded.items():
            with self.subTest(route=url), patch.object(self.webui, helper,
                    return_value=(202, {'ok': True, 'source': helper})) as mocked:
                code, body = self.request_json('POST', url, payload)
                self.assertEqual((code, body), (202, {'ok': True, 'source': helper}))
                mocked.assert_called_once_with(payload)
        with patch.object(self.webui, '_refresh_models', return_value=(200, {'catalog': {}, 'log': []})) as mocked:
            self.assertEqual(self.request_json('POST', '/api/models/refresh', {}), (200, {'catalog': {}, 'log': []}))
            mocked.assert_called_once_with()
        with patch.object(self.webui, '_stop', return_value=(200, {'stopped': True})) as mocked:
            self.assertEqual(self.request_json('POST', '/api/stop', {'workspace': str(self.root)}),
                             (200, {'stopped': True}))
            mocked.assert_called_once_with(self.root)
        with patch.object(self.webui, '_pick_dir', return_value=(200, {'canceled': True})) as mocked:
            self.assertEqual(self.request_json('POST', '/api/pickdir', {'title': '选择'}),
                             (200, {'canceled': True}))
            mocked.assert_called_once_with('选择')
        with patch.object(self.webui, '_launch_role', return_value=(200, {'session': 'ccabc_alpha'})) as mocked:
            self.assertEqual(self.request_json('POST', '/api/launch', {
                'template': 'fixture.toml', 'role': 'alpha', 'workspace': str(self.root), 'relaunch': True}),
                (200, {'session': 'ccabc_alpha'}))
            mocked.assert_called_once_with('fixture.toml', 'alpha', str(self.root), True, False)   # relaunch, apply
        with patch.object(self.webui.tmuxio, 'session_exists', return_value=True), \
             patch.object(self.webui, '_load_council', return_value=SimpleNamespace(pane_width=180, pane_height=42)), \
             patch.object(self.webui, '_open_system_terminal', return_value='attach command') as mocked:
            self.assertEqual(self.request_json('POST', '/api/open', payload),
                             (200, {'ok': True, 'note': 'attach command'}))
            mocked.assert_called_once_with('ccabc_alpha', 180, 42)
        self.assertEqual(self.request_json('POST', '/api/template_raw', {
            'name': 'fixture.toml', 'text': 'task = "完整源码"\n'}), (200, {'ok': True}))
        self.assertEqual(self.template.read_text(), 'task = "完整源码"\n')

    def test_error_status_and_message_are_not_masked(self):
        for route, helper, status in (
            ('/api/run', '_start_run', 409), ('/api/resume', '_start_resume', 400),
            ('/api/inject', '_inject_prompt', 409), ('/api/keys', '_send_keys', 403)):
            with self.subTest(route=route), patch.object(self.webui, helper,
                    return_value=(status, {'error': '已有运行 / 等待人工', 'detail': 'retain'})):
                self.assertEqual(self.request_json('POST', route, {'submit': False}),
                                 (status, {'error': '已有运行 / 等待人工', 'detail': 'retain'}))
        self.assertEqual(self.request_json('GET', '/api/term?session=invalid')[0], 400)
        self.assertEqual(self.request_json('GET', '/api/template?name=missing.toml')[0], 400)
        self.assertEqual(self.request_json('POST', '/api/template_raw', {
            'name': 'fixture.toml', 'text': '[broken'})[0], 400)
        self.assertEqual(self.template.read_text(), 'task = "fixture"\n')

    def test_studio_route_assets_and_path_traversal(self):
        code, _, body = self.request('GET', '/studio')
        self.assertEqual(code, 200)
        self.assertEqual(body.decode(), self.studio.build_page())
        assets = PageContract(body.decode()).assets
        self.assertTrue(assets, 'New page must reference its local assets')
        for url in set(assets):
            with self.subTest(asset=url):
                code, _, content = self.request('GET', url)
                self.assertEqual(code, 200)
                self.assertTrue(content)
        for url in ('/studio-assets/../webui.py', '/studio-assets/%2e%2e/webui.py',
                    '/studio-assets/%2e%2e%2fwebui.py', '/studio-assets/sub/../../webui.py',
                    '/studio-assets/%252e%252e%252fwebui.py', '/studio-assets/unknown.js',
                    '/studio-assets//etc/passwd', '/studio-assets/..\\webui.py'):
            with self.subTest(traversal=url):
                self.assertEqual(self.request('GET', url)[0], 404)


if __name__ == '__main__':
    unittest.main(verbosity=2)

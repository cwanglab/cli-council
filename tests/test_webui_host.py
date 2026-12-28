"""Direct HTTP tests of the shared console and Studio Host check."""
import http.client
import json
import os
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from council import studio, webui


class ARebindingSiteIsNotThePage(unittest.TestCase):
    """The console has no login; it is protected by listening on 127.0.0.1 only and by refusing POSTs whose Origin is
    not the Host they were sent to. Neither stops DNS rebinding: a web page on attacker.example re-points its own
    name at 127.0.0.1, and from then on the browser sends its requests to the console as same-origin ones — Host and
    Origin both say attacker.example, so they agree. The page could read every terminal and workspace file, rewrite
    a role's launch command and start it. A browser cannot forge the Host header, so the server now answers only
    to names that cannot be re-pointed: localhost, *.localhost, IP literals, and what COUNCIL_ALLOWED_HOSTS lists.

    Real servers on a free loopback port, real HTTP. POST /api/stop on an empty workspace: 404 = it reached the
    handler ("no runs"), 403 = refused. Nothing is written and no tmux or CLI is involved."""

    EVIL = "rebind.attacker.example"

    @classmethod
    def setUpClass(cls):
        cls.port = {}
        for handler in (webui.Handler, studio.StudioHandler):
            srv = webui.ThreadingHTTPServer(("127.0.0.1", 0), handler)
            threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
            cls.addClassCleanup(srv.server_close)
            cls.addClassCleanup(srv.shutdown)
            cls.port[handler] = srv.server_address[1]

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Path(tmp.name).resolve()
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("COUNCIL_ALLOWED_HOSTS", None)

    def ask(self, method: str, path: str, host: str | None, headers: dict | None = None, cls=webui.Handler) -> int:
        conn = http.client.HTTPConnection("127.0.0.1", self.port[cls], timeout=10)
        try:
            conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            if host is not None:
                conn.putheader("Host", host)
            body = json.dumps({"workspace": str(self.ws)}).encode() if method == "POST" else b""
            if body:
                conn.putheader("Content-Type", "application/json")
                conn.putheader("Content-Length", str(len(body)))
            for k, v in (headers or {}).items():
                conn.putheader(k, v)
            conn.endheaders(body)
            response = conn.getresponse()
            response.read()
            return response.status
        finally:
            conn.close()

    def stop(self, host, headers=None, cls=webui.Handler) -> int:
        return self.ask("POST", "/api/stop", host, headers, cls)

    def test_a_rebound_name_cannot_post(self):
        host = f"{self.EVIL}:{self.port[webui.Handler]}"
        self.assertEqual(self.stop(host, {"Origin": f"http://{host}"}), 403)
        self.assertEqual(self.stop(host), 403)

    def test_a_rebound_name_cannot_read(self):
        host = f"{self.EVIL}:{self.port[webui.Handler]}"
        for path in ("/", "/studio-assets/i18n.js", "/api/model_defaults", f"/api/files?workspace={self.ws}", "/vendor/xterm.css"):
            with self.subTest(path=path):
                self.assertEqual(self.ask("GET", path, host), 403)

    def test_a_forwarded_host_header_does_not_vouch_for_it(self):      # a same-origin fetch() may add this header
        host = f"{self.EVIL}:{self.port[webui.Handler]}"
        self.assertEqual(self.stop(host, {"Origin": f"http://{host}", "X-Forwarded-Host": host}), 403)
        self.assertEqual(self.stop(host, {"Origin": f"http://{host}", "X-Forwarded-Host": "127.0.0.1"}), 403)

    def test_the_studio_gui_is_covered_too(self):
        cls = studio.StudioHandler
        host = f"{self.EVIL}:{self.port[cls]}"
        self.assertEqual(self.stop(host, {"Origin": f"http://{host}"}, cls), 403)
        for path in ("/studio", "/studio-assets/studio.js", "/studio-assets/i18n.js", "/api/model_defaults"):
            with self.subTest(path=path):
                self.assertEqual(self.ask("GET", path, host, cls=cls), 403)
                self.assertEqual(self.ask("GET", path, f"127.0.0.1:{self.port[cls]}", cls=cls), 200)

    def test_this_machine_s_own_names_are_served(self):
        port = self.port[webui.Handler]
        for host in (f"127.0.0.1:{port}", f"localhost:{port}", f"LOCALHOST:{port}", f"[::1]:{port}", "127.0.0.1",
                     "localhost", f"council.localhost:{port}", f"localhost.:{port}",
                     "127.0.0.1:17788",                 # an ssh tunnel on another port
                     "192.0.2.7:17788", "[2001:db8::1]:7788"):  # forwarded by address
            with self.subTest(host=host):
                self.assertEqual(self.ask("GET", "/vendor/xterm.css", host), 200)
                origin = {"Origin": f"http://{host}"}
                self.assertEqual(self.stop(host, origin), 404)

    def test_the_classic_server_provides_its_language_catalog(self):
        host = f"127.0.0.1:{self.port[webui.Handler]}"
        self.assertEqual(self.ask("GET", "/studio-assets/i18n.js", host), 200)

    def test_a_reverse_proxy_that_forwards_to_loopback_is_served(self):   # the shape tests/test_post_origin.py pins
        self.assertEqual(self.stop("127.0.0.1:7788", {"X-Forwarded-Host": "proxy.example",
                                                      "Origin": "https://proxy.example"}), 404)

    def test_names_the_operator_lists_are_served(self):
        os.environ["COUNCIL_ALLOWED_HOSTS"] = "council.tailnet.example, Other.Example:8443"
        for host in ("council.tailnet.example", "council.tailnet.example:443", "other.example:8443", "OTHER.example"):
            with self.subTest(host=host):
                self.assertEqual(self.ask("GET", "/vendor/xterm.css", host), 200)
                self.assertEqual(self.stop(host, {"Origin": f"https://{host}"}), 404)
        for host in (self.EVIL, "tailnet.example", "evil-council.tailnet.example", "council.tailnet.example.evil.example"):
            with self.subTest(host=host):
                self.assertEqual(self.ask("GET", "/vendor/xterm.css", host), 403)

    def test_a_malformed_host_is_refused(self):
        for host in ("evil.example@127.0.0.1", "127.0.0.1:7788/x", "127.0.0.1 evil.example", "[::1", "a_b.example"):
            with self.subTest(host=host):
                self.assertEqual(self.ask("GET", "/vendor/xterm.css", host), 403)

    def test_the_refusal_says_how_to_allow_the_name(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port[webui.Handler], timeout=10)
        self.addCleanup(conn.close)
        conn.request("GET", "/api/model_defaults", headers={"Host": "council.tailnet.example"})
        response = conn.getresponse()
        error = json.loads(response.read())["error"]
        self.assertEqual(response.status, 403)
        self.assertIn("COUNCIL_ALLOWED_HOSTS=council.tailnet.example", error)

    def raw(self, headers, method="GET", version="1.1", suffix=""):
        request = f"{method} /vendor/xterm.css HTTP/{version}\r\n{headers}\r\n{suffix}"
        with socket.create_connection(("127.0.0.1", self.port[webui.Handler]), timeout=5) as client:
            client.sendall(request.encode("ascii"))
            response = client.makefile("rb")
            with response:
                return response.read().split(b"\r\n\r\n", 1)

    def test_missing_host_only_allowed_for_http_1_0(self):
        self.assertIn(b" 200 ", self.raw("", version="1.0")[0])
        self.assertIn(b" 403 ", self.raw("")[0])
        head, body = self.raw("Content-Length: 0\r\n", method="POST", version="1.0")
        self.assertIn(b" 404 ", head)
        self.assertEqual(json.loads(body), {"error": "not found"})

    def test_empty_or_multiple_hosts_are_rejected_for_both_protocol_versions(self):
        for version in ("1.0", "1.1"):
            for headers in ("Host:\r\n", "Host:   \t \r\n", "Host: localhost\r\nhost: localhost\r\n",
                            "Host: localhost\r\nHost: other.example\r\n", "Host: other.example\r\nHost: localhost\r\n"):
                with self.subTest(version=version, headers=headers):
                    head, body = self.raw(headers, version=version)
                    self.assertIn(b" 403 ", head)
                    self.assertIn(b"connection: close", head.lower())
                    self.assertIn("error", json.loads(body))

    def test_rejected_head_sends_headers_only_and_closes_before_a_second_request(self):
        head, body = self.raw("Host: other.example\r\nConnection: keep-alive\r\n", method="HEAD",
                              suffix="GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
        self.assertIn(b" 403 ", head)
        self.assertIn(b"connection: close", head.lower())
        self.assertRegex(head, rb"Content-Length: [1-9][0-9]*")
        self.assertEqual(body, b"")

    def test_invalid_authorities_and_zone_identifiers_are_never_allowlisted(self):
        for value in ("[::1%25lo0]", "[2001:db8::1%25en0]:7788", "[127.0.0.1]", "[]", "[::::]",
                      "[[::1]]", "[::1]x", "::1", "localhost:65536", "localhost:0", "localhost:",
                      ".localhost", "a..localhost", "-x.localhost", "localhost..", "x-.localhost",
                      "a" * 64 + ".localhost", "localhost,other.example", "user@localhost"):
            with self.subTest(value=value), mock.patch.dict(os.environ, COUNCIL_ALLOWED_HOSTS=value):
                self.assertEqual(self.ask("GET", "/vendor/xterm.css", value), 403)

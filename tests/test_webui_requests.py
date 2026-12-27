"""Malformed HTTP messages fail before dispatch. Terminal probes can run without tmux."""
import http.client
import json
import os
import socket
import tempfile
import threading
import unittest
from unittest import mock

from council import webui


class RequestValidation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server = webui.ThreadingHTTPServer(("127.0.0.1", 0), webui.Handler)
        cls.address = server.server_address
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        cls.addClassCleanup(server.server_close)
        cls.addClassCleanup(server.shutdown)

    def post(self, headers, data, expected=400):
        request = b"POST /api/stop HTTP/1.1\r\nHost: localhost\r\n" + headers + b"\r\n\r\n" + data
        with socket.create_connection(self.address, timeout=5) as client:
            client.sendall(request)
            client.shutdown(socket.SHUT_WR)
            with http.client.HTTPResponse(client) as response:
                response.begin()
                self.assertEqual(response.status, expected)
                self.assertEqual(response.headers.get_content_type(), "application/json")
                self.assertTrue(json.loads(response.read())["error"])

    def test_invalid_body_and_length_never_reach_stop(self):
        with mock.patch.object(webui, "_stop", return_value=(200, {"ok": True})) as stop:
            for length in (b"", b"-1", b"+2", b"1_0", b"oops", b"3", b"2\r\nContent-Length: 2"):
                with self.subTest(length=length):
                    self.post(b"Content-Length: " + length, b"{}")
            for data in (b"\xff", b'"oops"', b"null", b"7", b"true", b"[]", b"{", b"{\0}\0"):
                with self.subTest(data=data):
                    self.post(b"Content-Length: %d" % len(data), data)
            self.post(b"Transfer-Encoding: chunked", b"0\r\n\r\n")
            self.post(b"Content-Length: 999999999999999999999", b"", 413)
            stop.assert_not_called()

    def test_absent_tmux_is_reported_without_entering_a_stream(self):
        with tempfile.TemporaryDirectory() as empty, mock.patch.dict(os.environ, PATH=empty):
            for path in ("/api/term?session=cc_demo", "/api/term/stream?session=cc_demo",
                         "/api/roles?template=selftest.toml"):
                with self.subTest(path=path):
                    conn = http.client.HTTPConnection(*self.address, timeout=5)
                    try:
                        conn.request("GET", path)
                        with conn.getresponse() as response:
                            self.assertEqual(response.status, 503)
                            self.assertIn("tmux", json.loads(response.read())["error"])
                    finally:
                        conn.close()

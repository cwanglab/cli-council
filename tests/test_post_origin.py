"""POST requests from another site must be refused before any handler runs.

The probe is POST /api/stop on an empty temporary workspace: an accepted request
reaches _stop() and gets 404 ("no runs"); a refused one gets 403. Nothing is written.
"""
import io
import json
import tempfile
import unittest

from council import studio, webui


class PostOriginCheck(unittest.TestCase):
    def setUp(self):
        self.ws = tempfile.mkdtemp(prefix="cc-origin-")

    def post(self, headers, cls=webui.Handler):
        handler = object.__new__(cls)
        handler.path = "/api/stop"
        body = json.dumps({"workspace": self.ws}).encode()
        handler.headers = {"Content-Length": str(len(body)), "Content-Type": "application/json", **headers}
        handler.rfile = io.BytesIO(body)
        handler.wfile = io.BytesIO()
        status = []
        handler.send_response = lambda code, *a: status.append(code)
        handler.send_header = lambda *a: None
        handler.end_headers = lambda: None
        handler.do_POST()
        return status[0]

    def test_clients_without_origin_are_served(self):          # curl / urllib / selftest.sh
        self.assertEqual(self.post({"Host": "127.0.0.1:7788"}), 404)

    def test_the_page_itself_is_served(self):
        self.assertEqual(self.post({"Host": "127.0.0.1:7788", "Origin": "http://127.0.0.1:7788"}), 404)

    def test_an_ssh_tunnel_port_is_served(self):
        self.assertEqual(self.post({"Host": "127.0.0.1:17788", "Origin": "http://127.0.0.1:17788"}), 404)

    def test_a_reverse_proxy_is_served(self):                   # e.g. tailscale serve
        self.assertEqual(self.post({"Host": "127.0.0.1:7788", "X-Forwarded-Host": "proxy.example",
                                    "Origin": "https://proxy.example"}), 404)

    def test_another_site_is_refused(self):
        self.assertEqual(self.post({"Host": "127.0.0.1:7788", "Origin": "http://other.example"}), 403)

    def test_another_local_port_is_refused(self):
        self.assertEqual(self.post({"Host": "127.0.0.1:7788", "Origin": "http://127.0.0.1:3000"}), 403)

    def test_opaque_origin_is_refused(self):
        self.assertEqual(self.post({"Host": "127.0.0.1:7788", "Origin": "null"}), 403)

    def test_the_studio_gui_inherits_the_check(self):
        self.assertEqual(self.post({"Host": "127.0.0.1:7788", "Origin": "http://other.example"},
                                   cls=studio.StudioHandler), 403)


if __name__ == "__main__":
    unittest.main()

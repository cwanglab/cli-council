# Copyright (c) 2026 wanglab @ Heriot-Watt (Heriot-Watt University)
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
# Original repository: https://github.com/cwanglab/cli-council

"""Optional Council GUI. Original engine, API handlers and page are reused verbatim.

Run: python3 -m council.studio --port 7788
The original console remains at /; the new interface is /studio.
This module never launches an AI CLI on import or while building its HTML.
"""
from __future__ import annotations

import argparse
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from . import webui

ASSETS = Path(__file__).with_name("studio_assets")
ASSET_TYPES = {
    "design.css": "text/css; charset=utf-8",
    "themes.css": "text/css; charset=utf-8",
    "studio.css": "text/css; charset=utf-8",
    "layout.js": "text/javascript; charset=utf-8",
    "studio.js": "text/javascript; charset=utf-8",
    "themes.js": "text/javascript; charset=utf-8",
}


def build_page() -> str:
    page = webui.PAGE
    if page.count("</head><body>") != 1 or page.count("<script>") != 1:
        raise ValueError("Council page structure changed; review the GUI adapter before use")
    head, body = page.split("</head><body>", 1)
    head = head.replace("<title>cli-council</title>", "<title>Cli-Council — 工作台</title>")
    legacy, script = body.split("<script>", 1)
    shell = (ASSETS / "shell.html").read_text(encoding="utf-8")
    return (
        head
        + '<meta name="viewport" content="width=device-width,initial-scale=1">'
        + '<link rel="icon" href="data:,">'
        + '<link rel="stylesheet" href="/studio-assets/design.css">'
        + '<link rel="stylesheet" href="/studio-assets/themes.css">'
        + '<link rel="stylesheet" href="/studio-assets/studio.css">'
        + '<script src="/studio-assets/themes.js"></script></head><body>'
        + shell
        + '<div id="studio-legacy">' + legacy + '</div>'
        + '<script src="/studio-assets/layout.js"></script>'
        + '<script>' + script.replace(
            "</script></body></html>",
            '</script><script src="/studio-assets/studio.js"></script></body></html>',
        )
    )


class StudioHandler(webui.Handler):
    """Only new document routes; GET APIs and all POSTs use the original handler."""

    def _asset(self, content: bytes, mime: str) -> None:
        self._respond(200, mime, content, (("Cache-Control", "no-cache"),))

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path in ("/studio", "/studio/"):
            return self._asset(build_page().encode("utf-8"), "text/html; charset=utf-8")
        if path.startswith("/studio-assets/"):
            name = path.removeprefix("/studio-assets/")
            if name not in ASSET_TYPES:
                return self._json(404, {"error": "not found"})
            return self._asset((ASSETS / name).read_bytes(), ASSET_TYPES[name])
        return super().do_GET()


def serve(port: int = 7788) -> None:
    with ThreadingHTTPServer(("127.0.0.1", port), StudioHandler) as server:
        print(f"Cli-Council GUI: http://127.0.0.1:{port}/studio", flush=True)
        print(f"Original console: http://127.0.0.1:{port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nGUI server stopped. Council sessions are not terminated.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=7788)
    serve(parser.parse_args().port)

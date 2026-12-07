"""AC-5: favicon served as SVG at /favicon.svg and /favicon.ico, linked from app.html and index.html."""

from __future__ import annotations

import threading
from http.client import HTTPConnection
from pathlib import Path
import pytest
from atlas.__main__ import make_server

STATIC = Path(__file__).resolve().parents[1] / "atlas" / "static"


@pytest.mark.parametrize("path", ["/favicon.svg", "/favicon.ico"])
def test_favicon_routes_return_svg(tmp_path: Path, path: str) -> None:
    server = make_server(tmp_path, 0, watch=False)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        conn = HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("GET", path, headers={"Host": f"127.0.0.1:{port}"})
            resp = conn.getresponse()
            body, ctype = resp.read(), resp.getheader("Content-Type")
        finally:
            conn.close()
        assert resp.status == 200 and ctype == "image/svg+xml"
        assert b"<svg" in body and b"<circle" in body
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=2)


def test_html_pages_link_favicon() -> None:
    for name in ("app.html", "index.html"):
        assert '<link rel="icon" href="/favicon.svg">' in (STATIC / name).read_text(encoding="utf-8")

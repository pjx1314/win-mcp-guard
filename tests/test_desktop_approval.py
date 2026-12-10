from __future__ import annotations

import json
import socket
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from win_mcp_guard import desktop_approval

pytestmark = pytest.mark.core


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        empty = self.headers.get("x-guard-local-token") == "empty"
        pending = [] if empty else [{"approval_id": "a1", "tool": "write_file"}]
        body = json.dumps({"pending": pending}).encode("utf-8")
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


@pytest.fixture
def approvals_url():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_loopback_request_ignores_system_proxy(approvals_url, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    target = approvals_url + "/api/local/approvals"

    # 对照：默认 opener 会把回环请求交给代理。
    with pytest.raises(urllib.error.URLError):
        urllib.request.build_opener().open(target, timeout=2)

    data = desktop_approval._request(target, "token")

    assert data["pending"][0]["approval_id"] == "a1"


def test_probe_distinguishes_pending_gone_and_offline(approvals_url):
    assert desktop_approval._probe(approvals_url, "token", "a1")[0] == "pending"
    assert desktop_approval._probe(approvals_url, "empty", "a1")[0] == "gone"

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    assert desktop_approval._probe(f"http://127.0.0.1:{port}", "token", "a1")[0] == "offline"

"""The API key goes only to safe URLs and never follows a redirect."""

import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from agentqueue import worker


@pytest.mark.parametrize(
    "url, sent",
    [
        ("https://api.example.com", True),
        ("http://127.0.0.1:8080", True),
        ("http://localhost:8080", True),
        ("http://[::1]:8080", True),
        ("http://LOCALHOST:8080", True),
        ("http://localhost@evil.example.com", False),
        ("http://localhost.evil.example.com", False),
        ("http://api.example.com", False),
    ],
)
def test_key_only_goes_to_safe_urls(monkeypatch, url, sent):
    monkeypatch.setenv("AGENTQUEUE_API_KEY", "test-key")
    assert ("Authorization" in worker._auth_header(url)) is sent


def test_no_key_means_no_header(monkeypatch):
    monkeypatch.delenv("AGENTQUEUE_API_KEY", raising=False)
    assert worker._auth_header("https://api.example.com") == {}


def test_redirects_are_refused():
    hits = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            hits.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_GET = do_POST

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/start"
        req = worker.urllib.request.Request(url, data=b"{}", method="POST")
        with pytest.raises(urllib.error.HTTPError) as err:
            worker._NO_PROXY.open(req, timeout=5)
        assert err.value.code == 302
        assert hits == ["/start"]
    finally:
        server.shutdown()
        server.server_close()

"""Tests für den Jellyfin-Scan (app/jellyfin.py) mit einem lokalen Fake-Server."""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from app import jellyfin


@pytest.fixture
def server():
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def _ok(self):
            return self.headers.get("X-Emby-Token") == "key123"

        def do_GET(self):
            calls.append(("GET", self.path))
            if not self._ok():
                self.send_response(401)
                self.end_headers()
                return
            body = json.dumps({"ServerName": "Wohnzimmer", "Version": "10.10.0"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            calls.append(("POST", self.path))
            self.send_response(204 if self._ok() else 401)
            self.end_headers()

        def log_message(self, *a):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{httpd.server_port}", calls
    httpd.shutdown()


def test_test_connection(server, monkeypatch):
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    monkeypatch.delenv("http_proxy", raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    url, _ = server
    ok, msg = jellyfin.test_connection(url + "/", "key123")
    assert ok and "Wohnzimmer" in msg
    ok, msg = jellyfin.test_connection(url, "falsch")
    assert not ok and "API-Key" in msg
    assert not jellyfin.test_connection("ftp://x", "k")[0]


def test_refresh_only_when_configured_and_new(server, monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    url, calls = server
    cfg = {"jellyfin": {"enabled": True, "url": url, "api_key": "key123"}}
    assert jellyfin.refresh_after_run(cfg, 0) is None
    assert jellyfin.refresh_after_run({"jellyfin": {"enabled": False, "url": url, "api_key": "k"}}, 3) is None
    t = jellyfin.refresh_after_run(cfg, 2)
    t.join(5)
    assert ("POST", "/Library/Refresh") in calls

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from lakepull import config
from lakepull.sources import breweries


@pytest.fixture(autouse=True)
def isolated_dirs(tmp_path, monkeypatch):
    """Point platformdirs at tmp_path so tests never touch the real home."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    assert tmp_path in config.config_file().parents
    assert tmp_path in config.default_data_dir().parents


@pytest.fixture
def cfg_ready(isolated_dirs):
    config.init()
    return config.load_config()


class FakeApi:
    """Loopback HTTP server serving scripted (status, body) responses in order.

    Once the script runs out, the last entry repeats.
    """

    def __init__(self):
        self.script: list[tuple[int, object]] = []
        self.requests: list[dict] = []
        api = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                api.requests.append({"path": self.path, "ua": self.headers.get("User-Agent")})
                i = min(len(api.requests), len(api.script)) - 1
                status, body = api.script[i]
                payload = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1/breweries"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def api(monkeypatch):
    fake = FakeApi()
    monkeypatch.setattr(breweries, "URL", fake.url)
    yield fake
    fake.close()


def brewery(i, **extra):
    return {"id": f"b{i}", "name": f" Brew {i} ", "longitude": "1.5", "latitude": None, **extra}


@pytest.fixture
def make_brewery():
    return brewery


def _first_values(pairs):
    """Like most servers: when a parameter is repeated, the first value wins."""
    out = {}
    for k, v in pairs:
        out.setdefault(k, v)
    return out


class Resp:
    """One scripted reply from `Site`. A dict/list body is sent as JSON; bytes/str are sent as is."""

    def __init__(self, body=None, status=200, headers=None, ctype="application/json", delay=0.0):
        self.body, self.status, self.headers, self.ctype, self.delay = body, status, headers or {}, ctype, delay


class Site:
    """Loopback server whose replies come from `route(request) -> Resp`.

    request has .path, .query (dict of the first value of each param) and .headers.
    """

    def __init__(self):
        import time
        from types import SimpleNamespace
        from urllib.parse import parse_qsl, urlsplit

        self.requests: list = []
        self.route = lambda req: Resp([])
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                parts = urlsplit(self.path)
                req = SimpleNamespace(path=parts.path, query=_first_values(parse_qsl(parts.query)), headers=self.headers, raw=self.path)
                site.requests.append(req)
                resp = site.route(req)
                if resp.delay:
                    time.sleep(resp.delay)
                body = resp.body
                payload = body if isinstance(body, bytes) else body.encode() if isinstance(body, str) else json.dumps(body).encode()
                self.send_response(resp.status)
                self.send_header("Content-Type", resp.ctype)
                self.send_header("Content-Length", str(len(payload)))
                for k, v in resp.headers.items():
                    self.send_header(k, v)
                self.end_headers()
                try:
                    self.wfile.write(payload)
                except OSError:  # client gave up (timeout test)
                    pass

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def url(self, path="/items"):
        return self.base + path

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def site():
    s = Site()
    yield s
    s.close()

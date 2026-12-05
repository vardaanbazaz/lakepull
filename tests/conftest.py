import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import keyring
import pytest
from keyring.backend import KeyringBackend

from lakepull import config


class FakeKeyring(KeyringBackend):
    """In-memory keychain: tests never touch the real one."""

    priority = 1

    def __init__(self):
        super().__init__()
        self.store = {}

    def get_password(self, service, username):
        return self.store.get((service, username))

    def set_password(self, service, username, password):
        self.store[(service, username)] = password

    def delete_password(self, service, username):
        del self.store[(service, username)]


@pytest.fixture(autouse=True)
def fake_keyring(monkeypatch):
    for var in [v for v in os.environ if v.startswith("LAKEPULL_KEY")]:
        monkeypatch.delenv(var)
    before = keyring.get_keyring()
    fake = FakeKeyring()
    keyring.set_keyring(fake)
    yield fake
    keyring.set_keyring(before)


@pytest.fixture(autouse=True)
def isolated_dirs(tmp_path, monkeypatch):
    """Point platformdirs at tmp_path so tests never touch the real home."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    assert tmp_path in config.config_file().parents
    assert tmp_path in config.default_data_dir().parents


@pytest.fixture(autouse=True)
def one_duckdb_thread(monkeypatch):
    """Every DuckDB connection starts a thread per core; small test tables gain nothing from them."""
    import duckdb

    real = duckdb.connect

    def connect(*args, **kw):
        kw["config"] = {"threads": 1, **kw.get("config", {})}
        return real(*args, **kw)

    monkeypatch.setattr(duckdb, "connect", connect)


@pytest.fixture
def cfg_ready(isolated_dirs):
    config.init()
    return config.load_config()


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
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.005}, daemon=True).start()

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


def paged(items, per_page=2, wrap="data"):
    """Route serving `items` as pages: ?page=N, wrapped as {wrap: [...]} (or a bare list)."""

    def route(req):
        n = int(req.query.get("page", 1))
        chunk = items[(n - 1) * per_page : n * per_page]
        return Resp({wrap: chunk} if wrap else chunk)

    return route


def item(i, **extra):
    return {"id": i, "name": f" Item {i} ", "address": {"city": f"c{i}", "geo": {"lat": i}}, "tags": ["a", "b"], **extra}


TUI_FILES = {"test_tui.py", "test_tui_simple.py", "test_tui_ask.py"}


def pytest_collection_modifyitems(items):
    for it in items:
        if it.path.name in TUI_FILES:
            it.add_marker(pytest.mark.tui)

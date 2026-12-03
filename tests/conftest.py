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

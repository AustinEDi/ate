"""A tiny local HTTP server so fetcher tests never touch the real internet."""

from __future__ import annotations

import gzip
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

BIG = ("x" * 1000 + "\n") * 50  # about 50 KB


class ServerState:
    """What the test server has seen, and what its robots.txt says. Reset for every test."""

    def __init__(self) -> None:
        self.hits: list[str] = []
        self.robots: tuple[int, bytes] = (404, b"not found")

    def set_robots(self, body: str, status: int = 200) -> None:
        self.robots = (status, body.encode())

    def pages(self) -> list[str]:
        """Paths requested, without robots.txt and query strings."""
        return [h.split("?")[0] for h in self.hits if h.split("?")[0] != "/robots.txt"]


STATE = ServerState()


@pytest.fixture(autouse=True)
def _isolated_state(tmp_path, monkeypatch):
    """Every test gets its own cache and rules files, never the user's real ones."""
    monkeypatch.setenv("ATE_CACHE_PATH", str(tmp_path / "cache.db"))
    monkeypatch.setenv("ATE_DOMAINS_FILE", str(tmp_path / "domains.json"))
    names = (
        "ATE_CACHE",
        "ATE_CACHE_TTL",
        "ATE_NEGATIVE_TTL",
        "ATE_CACHE_MAX_MB",
        "ATE_MIN_DELAY",
        "ATE_MAX_WAIT",
        "ATE_MAX_CONCURRENCY",
        "ATE_ROBOTS",
        "ATE_DETECT",
        "ATE_ALLOW_PRIVATE",
        "ATE_API_TOKEN",
    )
    for name in names:
        monkeypatch.delenv(name, raising=False)
    STATE.__init__()


@pytest.fixture
def ctl() -> ServerState:
    return STATE


class QuietServer(ThreadingHTTPServer):
    """Clients that time out on purpose (the /slow route) leave a dead socket behind;
    that is expected, so do not print a traceback for it."""

    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        if isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError)):
            return
        super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:  # keep test output quiet
        pass

    def _send(self, code: int, body: bytes, ctype: str = "text/html; charset=utf-8", **extra):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for key, value in extra.items():
            self.send_header(key.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        STATE.hits.append(self.path)
        path = self.path.split("?")[0]
        if path == "/robots.txt":
            status, body = STATE.robots
            self._send(status, body, "text/plain")
        elif path == "/ok":
            self._send(200, b"<html><body><p>hello world</p></body></html>")
        elif path == "/echo-headers":
            body = "\n".join(f"{k}: {v}" for k, v in self.headers.items()).encode()
            self._send(200, body, "text/plain")
        elif path == "/empty":
            self._send(200, b"   \n")
        elif path == "/gzip":
            self._send(200, gzip.compress(b"<p>zipped</p>"), Content_Encoding="gzip")
        elif path == "/gzip-big":
            self._send(200, gzip.compress(BIG.encode()), Content_Encoding="gzip")
        elif path == "/big":
            self._send(200, BIG.encode())
        elif path == "/article":
            self._send(
                200,
                b"<html lang='en'><head><title>Story title</title></head><body>"
                b"<nav><a href='/home'>Home menu</a></nav>"
                b"<main><h1>Big Heading</h1>"
                b"<p>Body text with a <a href='/more'>link</a>.</p></main>"
                b"<footer>Footer junk</footer><script>var x=1;</script></body></html>",
            )
        elif path == "/shell":
            self._send(
                200,
                b"<html><body><div id='root'></div><script src='/app.js'></script></body></html>",
            )
        elif path == "/challenge":
            self._send(
                200,
                b"<html><head><title>Just a moment...</title></head><body>"
                b"<p>Checking your browser before accessing the site.</p>"
                b"<script src='/cdn-cgi/challenge-platform/h/b/orchestrate'></script>"
                b"</body></html>",
            )
        elif path == "/denied":
            self._send(
                200,
                b"<html><head><title>Access Denied</title></head><body>"
                b"<h1>Access Denied</h1><p>You don't have permission to access this page.</p>"
                b"</body></html>",
            )
        elif path == "/login":
            self._send(
                200,
                b"<html><head><title>Sign in</title></head><body><h1>Sign in</h1>"
                b"<form><input type='text' name='u'><input type='password' name='p'>"
                b"<button>Sign in</button></form></body></html>",
            )
        elif path == "/blank":
            self._send(200, b"<html><head><title>x</title></head><body></body></html>")
        elif path == "/br":
            self._send(200, b"nope", Content_Encoding="br")
        elif path == "/redirect":
            self._send(302, b"", Location="/ok")
        elif path == "/forbidden":
            self._send(403, b"denied")
        elif path == "/limited":
            self._send(429, b"slow down", Retry_After="30")
        elif path == "/missing":
            self._send(404, b"nope")
        elif path == "/boom":
            self._send(500, b"oops")
        elif path == "/pdf":
            self._send(200, b"%PDF-1.4", "application/pdf")
        elif path == "/latin1":
            self._send(200, "café".encode("latin-1"), "text/html; charset=latin-1")
        elif path == "/badcharset":
            self._send(200, b"plain", "text/html; charset=nonsense")
        elif path == "/cookie":
            self._send(200, b"set", Set_Cookie="sid=abc123; Path=/")
        elif path == "/needs-cookie":
            ok = "sid=abc123" in (self.headers.get("Cookie") or "")
            self._send(200 if ok else 403, b"cookie ok" if ok else b"no cookie")
        elif path == "/slow":
            threading.Event().wait(1.5)
            self._send(200, b"late")
        else:
            self._send(404, b"unknown")


@pytest.fixture(scope="session")
def server() -> Iterator[str]:
    httpd = QuietServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        httpd.server_close()

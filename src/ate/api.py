"""HTTP API: lets Claude, a local LLM or any script fetch pages through Atë.

    GET  /health                       liveness, no authentication
    GET  /fetch?url=...&raw=1&refresh=1&max_chars=N
    POST /fetch   {"url": "...", "raw": false, "refresh": false, "max_chars": 0}
    GET  /stats                        cache numbers

A fetch that finished answers 200 whatever the page did; look at "status" ("ok", "blocked",
"empty", "error") and "kind" in the JSON. HTTP errors are for bad calls: 400 bad request,
401 missing or wrong token, 404 unknown path, 405 wrong method, 413 body too large,
503 too many requests in flight.
"""

from __future__ import annotations

import hmac
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

from ate._version import __version__
from ate.cache import Cache, CacheError
from ate.extract import extract_result
from ate.fetchers import Fetcher
from ate.models import FetchResult

MAX_REQUEST_BYTES = 16 * 1024
MAX_URL_LENGTH = 2048
MAX_IN_FLIGHT = 32
SOCKET_TIMEOUT = 30.0
_TRUE = frozenset({"1", "true", "yes", "on"})


class ApiServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        address: tuple[str, int],
        fetcher: Fetcher,
        *,
        refreshing: Fetcher | None = None,
        cache: Cache | None = None,
        token: str = "",
        verbose: bool = False,
        max_in_flight: int = MAX_IN_FLIGHT,
    ) -> None:
        super().__init__(address, _Handler)
        self.fetcher = fetcher
        self.refreshing = refreshing or fetcher
        self.cache = cache
        self.token = token
        self.verbose = verbose
        self.slots = threading.BoundedSemaphore(max_in_flight)

    def handle_error(self, request, client_address) -> None:  # noqa: ANN001
        if isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError, TimeoutError)):
            return  # the caller went away; nothing to report
        super().handle_error(request, client_address)


def is_loopback(host: str) -> bool:
    return host in ("127.0.0.1", "::1", "localhost")


class _Handler(BaseHTTPRequestHandler):
    server: ApiServer
    timeout = SOCKET_TIMEOUT
    server_version = f"Ate/{__version__}"
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        if self.server.verbose:
            print(f"ate: {self.address_string()} {format % args}", file=sys.stderr)

    # -- routing ----------------------------------------------------------------

    def do_GET(self) -> None:  # noqa: N802
        self._route("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._route("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._route("PUT")

    do_DELETE = do_PATCH = do_PUT  # noqa: N815

    def _route(self, method: str) -> None:
        parts = urlsplit(self.path)
        path = parts.path.rstrip("/") or "/"
        routes = {"/health": ("GET",), "/stats": ("GET",), "/fetch": ("GET", "POST")}
        if path not in routes:
            return self._error(404, "unknown path; try /fetch, /stats or /health")
        if path == "/health" and method == "GET":
            return self._json(200, {"status": "ok", "version": __version__})
        if not self._authorized():
            return self._error(401, "missing or wrong bearer token", close=True)
        if method not in routes[path]:
            return self._error(405, f"use {' or '.join(routes[path])} for {path}")
        if path == "/stats":
            return self._stats()
        self._fetch(method, parse_qs(parts.query))

    # -- endpoints --------------------------------------------------------------

    def _stats(self) -> None:
        data: dict[str, Any] = {"version": __version__, "cache": None}
        if self.server.cache is not None:
            try:
                stats = self.server.cache.stats()
                data["cache"] = {
                    "path": stats.path,
                    "entries": stats.entries,
                    "expired": stats.expired,
                    "bytes": stats.bytes,
                    "max_bytes": stats.max_bytes,
                }
            except CacheError as exc:
                data["cache"] = {"error": str(exc)}
        self._json(200, data)

    def _fetch(self, method: str, query: dict[str, list[str]]) -> None:
        if method == "POST":
            params = self._read_json()
            if params is None:
                return
        else:
            params = {k: v[-1] for k, v in query.items()}

        url = params.get("url")
        if not isinstance(url, str) or not url.strip():
            return self._error(400, "'url' is required")
        url = url.strip()
        if len(url) > MAX_URL_LENGTH:
            return self._error(400, f"url is longer than {MAX_URL_LENGTH} characters")
        if urlsplit(url).scheme not in ("http", "https"):
            return self._error(400, "url must start with http:// or https://")
        raw = _flag(params.get("raw"))
        refresh = _flag(params.get("refresh"))
        max_chars = _whole(params.get("max_chars"))
        if raw is None or refresh is None or max_chars is None:
            return self._error(400, "raw/refresh must be true or false, max_chars a number >= 0")

        if not self.server.slots.acquire(blocking=False):
            return self._error(503, "too many requests in flight", headers={"Retry-After": "1"})
        try:
            fetcher = self.server.refreshing if refresh else self.server.fetcher
            result = fetcher.fetch(url)
        except Exception as exc:  # a bug in a fetcher must not kill the server
            return self._error(500, f"internal error: {type(exc).__name__}")
        finally:
            self.server.slots.release()
        self._json(200, render(result, raw=raw, max_chars=max_chars))

    # -- helpers ----------------------------------------------------------------

    def _authorized(self) -> bool:
        token = self.server.token
        if not token:
            return True
        header = self.headers.get("Authorization", "")
        scheme, _, given = header.partition(" ")
        if scheme.lower() != "bearer":
            return False
        return hmac.compare_digest(given.strip().encode(), token.encode())

    def _read_json(self) -> dict[str, Any] | None:
        length = self.headers.get("Content-Length")
        if length is None or not length.isdigit():
            self._error(411, "send a Content-Length header", close=True)
            return None
        if int(length) > MAX_REQUEST_BYTES:
            self._error(413, f"body larger than {MAX_REQUEST_BYTES} bytes", close=True)
            return None
        try:
            data = json.loads(self.rfile.read(int(length)) or b"null")
        except (ValueError, UnicodeDecodeError):
            self._error(400, "body is not valid JSON")
            return None
        if not isinstance(data, dict):
            self._error(400, "body must be a JSON object")
            return None
        return data

    def _error(
        self, code: int, message: str, *, close: bool = False, headers: dict[str, str] | None = None
    ) -> None:
        self._json(code, {"error": message}, close=close, headers=headers)

    def _json(
        self,
        code: int,
        data: dict[str, Any],
        *,
        close: bool = False,
        headers: dict[str, str] | None = None,
    ) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if close:
            self.send_header("Connection", "close")
            self.close_connection = True
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)


def render(result: FetchResult, *, raw: bool = False, max_chars: int = 0) -> dict[str, Any]:
    """The JSON for one fetch: the result, plus the extracted page unless raw."""
    data = result.to_dict()
    page = None if raw else extract_result(result)
    if not raw:
        data["body"] = ""  # the page's markdown replaces the raw body
    data["page"] = page.to_dict() if page else None
    data["markdown_truncated"] = False
    if page is not None and max_chars and len(page.markdown) > max_chars:
        data["page"]["markdown"] = page.markdown[:max_chars].rstrip()
        data["markdown_truncated"] = True
    return data


def _flag(value: object) -> bool | None:
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in _TRUE | {"0", "false", "no", "off", ""}:
        return value.lower() in _TRUE
    return None


def _whole(value: object) -> int | None:
    if value is None or value == "":
        return 0
    if isinstance(value, bool):
        return None
    try:
        number = int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None

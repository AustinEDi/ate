"""Plain HTTP fetcher (tier "http"), standard library only."""

from __future__ import annotations

import http.client
import math
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections.abc import Callable
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.cookiejar import CookieJar
from urllib.parse import urlsplit

from ate.config import Config
from ate.fetchers.base import Fetcher
from ate.models import FetchResult, FetchStatus

TEXT_CONTENT_TYPES = frozenset(
    {
        "application/xhtml+xml",
        "application/xml",
        "application/json",
        "application/javascript",
    }
)
BLOCKED_KINDS = {401: "auth", 403: "forbidden", 407: "proxy_auth", 429: "rate_limited"}
BLOCKED_HTTP_CODES = frozenset(BLOCKED_KINDS)
_CHUNK = 64 * 1024


class UnsupportedEncodingError(ValueError):
    """The server used a content encoding Atë does not handle."""


class TargetRefusedError(Exception):
    """The URL (or a redirect target) failed the caller's address check."""


class HttpFetcher(Fetcher):
    """Fetches a page with a plain HTTP request and keeps cookies between calls.

    `url_check` is called with the URL and with every redirect target; it returns a reason
    to refuse the request or None to allow it.
    """

    name = "http"

    def __init__(
        self,
        config: Config | None = None,
        url_check: Callable[[str], str | None] | None = None,
    ) -> None:
        self._config = config or Config()
        self._cookies = CookieJar()
        self._url_check = url_check
        self._opener = _build_opener(self._cookies, url_check)

    def fetch(self, url: str) -> FetchResult:
        started = time.monotonic()
        result = self._fetch(url)
        result.elapsed_ms = int((time.monotonic() - started) * 1000)
        return result

    def _fetch(self, url: str) -> FetchResult:
        try:
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or not parts.netloc:
                return self._failure(url, "unsupported or invalid URL (need http:// or https://)")
            if self._url_check is not None:
                refusal = self._url_check(url)
                if refusal:
                    raise TargetRefusedError(refusal)
            request = urllib.request.Request(url, headers=self._headers())
            with self._opener.open(request, timeout=self._config.timeout) as response:
                return self._from_response(url, response)
        except TargetRefusedError as exc:
            return FetchResult(
                url=url,
                status=FetchStatus.BLOCKED,
                tier=self.name,
                reason=str(exc),
                kind="private",
            )
        except urllib.error.HTTPError as exc:
            return self._from_http_error(url, exc)
        except urllib.error.URLError as exc:
            return self._failure(url, f"connection failed: {exc.reason}")
        except TimeoutError:
            return self._failure(url, f"timed out after {self._config.timeout:g}s")
        except (OSError, http.client.HTTPException, zlib.error, ValueError) as exc:
            return self._failure(url, f"{type(exc).__name__}: {exc}")

    def _headers(self) -> dict[str, str]:
        return {
            "User-Agent": self._config.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": self._config.accept_language,
            "Accept-Encoding": "gzip",
        }

    def _from_response(self, url: str, response: http.client.HTTPResponse) -> FetchResult:
        headers = response.headers
        content_type = headers.get_content_type() if headers.get("Content-Type") else ""
        final_url = response.geturl()

        if content_type and not _is_text(content_type):
            return FetchResult(
                url=url,
                status=FetchStatus.ERROR,
                tier=self.name,
                reason=f"unsupported content type: {content_type}",
                final_url=final_url,
                http_status=response.status,
                content_type=content_type,
            )

        raw, truncated = self._read_body(response)
        text = _decode(raw, headers.get_content_charset())
        has_content = bool(text.strip())
        return FetchResult(
            url=url,
            status=FetchStatus.OK if has_content else FetchStatus.EMPTY,
            tier=self.name,
            reason="" if has_content else "empty body",
            kind="" if has_content else "empty",
            final_url=final_url,
            http_status=response.status,
            content_type=content_type,
            body=text,
            truncated=truncated,
        )

    def _from_http_error(self, url: str, exc: urllib.error.HTTPError) -> FetchResult:
        try:
            blocked = exc.code in BLOCKED_HTTP_CODES
            reason = f"HTTP {exc.code} {exc.reason}".strip()
            retry_header = exc.headers.get("Retry-After") if exc.headers else None
            if retry_header:
                reason += f" (retry after {retry_header})"
            has_type = bool(exc.headers and exc.headers.get("Content-Type"))
            content_type = exc.headers.get_content_type() if has_type else ""
            return FetchResult(
                url=url,
                status=FetchStatus.BLOCKED if blocked else FetchStatus.ERROR,
                tier=self.name,
                reason=reason,
                kind=BLOCKED_KINDS.get(exc.code, ""),
                final_url=exc.geturl() or url,
                http_status=exc.code,
                content_type=content_type,
                retry_after=_parse_retry_after(retry_header),
            )
        finally:
            exc.close()

    def _failure(self, url: str, reason: str) -> FetchResult:
        return FetchResult(url=url, status=FetchStatus.ERROR, tier=self.name, reason=reason)

    def _read_body(self, response: http.client.HTTPResponse) -> tuple[bytes, bool]:
        """Read at most max_bytes of decoded body. Returns (bytes, truncated)."""
        limit = self._config.max_bytes
        encoding = (response.headers.get("Content-Encoding") or "").strip().lower()
        if encoding in ("", "identity"):
            decompressor = None
        elif encoding in ("gzip", "x-gzip"):
            decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
        else:
            raise UnsupportedEncodingError(f"unsupported content encoding: {encoding}")

        out = bytearray()
        while len(out) <= limit:
            chunk = response.read(_CHUNK)
            if not chunk:
                break
            if decompressor is None:
                out.extend(chunk)
                continue
            data = chunk
            while data and len(out) <= limit:
                out.extend(decompressor.decompress(data, limit - len(out) + 1))
                data = decompressor.unconsumed_tail
            if decompressor.eof:
                break

        truncated = len(out) > limit
        if truncated:
            del out[limit:]
        return bytes(out), truncated


class _CheckedRedirects(urllib.request.HTTPRedirectHandler):
    def __init__(self, url_check: Callable[[str], str | None] | None) -> None:
        self._url_check = url_check

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        if self._url_check is not None:
            refusal = self._url_check(urllib.parse.urljoin(req.full_url, newurl))
            if refusal:
                raise TargetRefusedError(f"redirect refused: {refusal}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _build_opener(
    cookies: CookieJar, url_check: Callable[[str], str | None] | None = None
) -> urllib.request.OpenerDirector:
    """An opener limited to http(s): no ftp:// or file:// via redirects."""
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.ProxyHandler(),
        urllib.request.HTTPHandler(),
        urllib.request.HTTPSHandler(),
        _CheckedRedirects(url_check),
        urllib.request.HTTPCookieProcessor(cookies),
        urllib.request.HTTPDefaultErrorHandler(),
        urllib.request.HTTPErrorProcessor(),
    ):
        opener.add_handler(handler)
    return opener


def _parse_retry_after(value: str | None) -> int | None:
    """Seconds from a Retry-After header, which is either a number or an HTTP date."""
    if not value or not value.strip():
        return None
    value = value.strip()
    if value.isdigit():
        return int(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0, math.ceil((when - datetime.now(timezone.utc)).total_seconds()))


def _is_text(content_type: str) -> bool:
    return (
        content_type.startswith("text/")
        or content_type in TEXT_CONTENT_TYPES
        or content_type.endswith(("+xml", "+json"))
    )


def _decode(raw: bytes, charset: str | None) -> str:
    try:
        return raw.decode(charset or "utf-8", errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")

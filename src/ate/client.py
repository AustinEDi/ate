"""Use Atë from Python.

    from ate import Ate, AteClient

    with Ate() as ate:                       # in-process: no server needed
        page = ate.fetch("https://example.com/")
        if page.ok:
            print(page.markdown)

    client = AteClient("http://127.0.0.1:8787", token="...")   # talk to `ate serve`
    pages = client.fetch_many(urls, workers=4)

Both return `Fetched` objects and never raise for a page that could not be read: check `ok`,
`status` and `kind`. `AteClient` raises `AteClientError` only when the server itself cannot be
reached or rejects the call. `fetch_many` keeps the order of the URLs and never raises; a call
that failed becomes a `Fetched` with status "error".
"""

from __future__ import annotations

import contextlib
import json
import os
import urllib.error
import urllib.request
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from ate.api import render
from ate.cache import Cache, CacheError, CachePolicy
from ate.config import Config
from ate.domains import DomainRules, load_rules
from ate.extract import Page
from ate.fetchers import Fetcher
from ate.models import FetchResult, FetchStatus
from ate.stack import build_fetcher

DEFAULT_URL = "http://127.0.0.1:8787"
MAX_WORKERS = 16
CLIENT_TIMEOUT = 120.0


class AteClientError(Exception):
    """The Atë server could not be reached or refused the call (not a page problem)."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class FetchFailedError(Exception):
    """Raised by `Fetched.require()` when the page could not be read."""

    def __init__(self, fetched: Fetched) -> None:
        r = fetched.result
        detail = f"{r.status.value}" + (f" ({r.kind})" if r.kind else "")
        if r.reason:
            detail += f": {r.reason}"
        super().__init__(f"{r.url}: {detail}")
        self.fetched = fetched


@dataclass
class Fetched:
    """One fetch: the result, plus the extracted page when there is one."""

    result: FetchResult
    page: Page | None = None
    markdown_truncated: bool = False

    @property
    def ok(self) -> bool:
        return self.result.ok

    @property
    def status(self) -> str:
        return self.result.status.value

    @property
    def kind(self) -> str:
        return self.result.kind

    @property
    def url(self) -> str:
        return self.result.url

    @property
    def markdown(self) -> str:
        """The page as markdown, or the raw body for a raw fetch; empty when not ok."""
        if not self.ok:
            return ""
        return self.page.markdown if self.page else self.result.body

    @property
    def title(self) -> str:
        return self.page.title if self.page else ""

    def require(self) -> Fetched:
        """Return self when the page was read, otherwise raise FetchFailedError."""
        if not self.ok:
            raise FetchFailedError(self)
        return self

    def to_dict(self) -> dict[str, Any]:
        data = self.result.to_dict()
        data["page"] = self.page.to_dict() if self.page else None
        data["markdown_truncated"] = self.markdown_truncated
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Fetched:
        page = data.get("page")
        return cls(
            result=FetchResult.from_dict(data),
            page=Page.from_dict(page) if isinstance(page, dict) else None,
            markdown_truncated=bool(data.get("markdown_truncated")),
        )


def _failure(url: str, reason: str) -> Fetched:
    result = FetchResult(
        url=url, status=FetchStatus.ERROR, tier="client", reason=reason, kind="client"
    )
    return Fetched(result=result)


class _Base:
    def fetch(
        self, url: str, *, max_chars: int = 0, raw: bool = False, refresh: bool = False
    ) -> Fetched:
        raise NotImplementedError

    def fetch_many(
        self,
        urls: Iterable[str],
        *,
        workers: int = 4,
        max_chars: int = 0,
        raw: bool = False,
        refresh: bool = False,
    ) -> list[Fetched]:
        """Fetch several URLs at once, results in the same order as the URLs.

        Pacing still applies per site, so many URLs on one site are spread out, not hammered.
        """
        items = list(urls)
        if not items:
            return []
        workers = max(1, min(int(workers), MAX_WORKERS, len(items)))

        def one(url: str) -> Fetched:
            try:
                return self.fetch(url, max_chars=max_chars, raw=raw, refresh=refresh)
            except Exception as exc:
                return _failure(url, f"{type(exc).__name__}: {exc}")

        with ThreadPoolExecutor(max_workers=workers) as pool:
            return list(pool.map(one, items))


class Ate(_Base):
    """Atë inside your own program: the full fetcher chain, no server needed."""

    def __init__(
        self,
        config: Config | None = None,
        rules: DomainRules | None = None,
        *,
        guard: bool = False,
    ) -> None:
        self.config = config or Config.from_env()
        self.rules = rules if rules is not None else load_rules(self.config.domains_path)
        self.cache: Cache | None = None
        if self.config.cache_enabled:
            with contextlib.suppress(CacheError):
                self.cache = Cache(
                    self.config.cache_file,
                    CachePolicy.from_config(self.config, self.rules.cache_ttls()),
                )
        self._fetcher: Fetcher = build_fetcher(self.config, self.rules, self.cache, guard=guard)
        self._refreshing: Fetcher = build_fetcher(
            self.config, self.rules, self.cache, refresh=True, guard=guard
        )

    def fetch(
        self, url: str, *, max_chars: int = 0, raw: bool = False, refresh: bool = False
    ) -> Fetched:
        fetcher = self._refreshing if refresh else self._fetcher
        return Fetched.from_dict(render(fetcher.fetch(url), raw=raw, max_chars=max_chars))

    def close(self) -> None:
        if self.cache is not None:
            self.cache.close()

    def __enter__(self) -> Ate:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


class AteClient(_Base):
    """Talks to a running `ate serve`."""

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        *,
        timeout: float = CLIENT_TIMEOUT,
    ) -> None:
        self.base_url = (base_url or os.environ.get("ATE_URL") or DEFAULT_URL).rstrip("/")
        self.token = token if token is not None else os.environ.get("ATE_API_TOKEN", "")
        self.timeout = timeout
        host = urlsplit(self.base_url).hostname or ""
        loopback = host in ("127.0.0.1", "::1", "localhost")
        proxies = urllib.request.ProxyHandler({}) if loopback else urllib.request.ProxyHandler()
        self._opener = urllib.request.build_opener(proxies)

    def fetch(
        self, url: str, *, max_chars: int = 0, raw: bool = False, refresh: bool = False
    ) -> Fetched:
        body: dict[str, Any] = {"url": url, "raw": raw, "refresh": refresh}
        if max_chars:
            body["max_chars"] = max_chars
        return Fetched.from_dict(self._call("POST", "/fetch", body))

    def health(self) -> dict[str, Any]:
        return self._call("GET", "/health")

    def stats(self) -> dict[str, Any]:
        return self._call("GET", "/stats")

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(self.base_url + path, data=data, method=method)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        if self.token:
            request.add_header("Authorization", f"Bearer {self.token}")
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as exc:
            try:
                message = json.loads(exc.read()).get("error", "")
            except (ValueError, AttributeError):
                message = ""
            raise AteClientError(f"Atë said {exc.code}: {message or exc.reason}", exc.code) from exc
        except urllib.error.URLError as exc:
            raise AteClientError(f"cannot reach Atë at {self.base_url}: {exc.reason}") from exc
        except (TimeoutError, OSError) as exc:
            raise AteClientError(f"cannot talk to Atë at {self.base_url}: {exc}") from exc
        except ValueError as exc:
            raise AteClientError(f"Atë at {self.base_url} sent something that is not JSON") from exc

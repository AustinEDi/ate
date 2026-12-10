from __future__ import annotations

import pytest

from ate import (
    Cache,
    CachedFetcher,
    CacheError,
    CachePolicy,
    Config,
    Fetcher,
    FetchResult,
    FetchStatus,
    HttpFetcher,
)


class FakeFetcher(Fetcher):
    name = "fake"

    def __init__(self, status=FetchStatus.OK, body="page body") -> None:
        self.calls: list[str] = []
        self.status = status
        self.body = body

    def fetch(self, url: str) -> FetchResult:
        self.calls.append(url)
        return FetchResult(url=url, status=self.status, tier="http", body=self.body)


class BrokenCache(Cache):
    def get(self, url):
        raise CacheError("disk on fire")

    def put(self, result):
        raise CacheError("disk on fire")


URL = "https://example.com/a"


@pytest.fixture
def cache(tmp_path):
    with Cache(tmp_path / "c.db", CachePolicy(default_ttl=100, negative_ttl=10)) as c:
        yield c


def test_second_fetch_comes_from_cache(cache):
    inner = FakeFetcher()
    fetcher = CachedFetcher(inner, cache)
    first = fetcher.fetch(URL)
    second = fetcher.fetch(URL)
    assert inner.calls == [URL]
    assert first.tier == "http"
    assert second.tier == "cache" and second.origin_tier == "http"
    assert second.body == "page body" and second.ok


def test_different_urls_are_fetched_separately(cache):
    inner = FakeFetcher()
    fetcher = CachedFetcher(inner, cache)
    fetcher.fetch(URL)
    fetcher.fetch(URL + "2")
    assert len(inner.calls) == 2


def test_refresh_skips_the_read_but_updates_the_entry(cache):
    inner = FakeFetcher(body="v1")
    CachedFetcher(inner, cache).fetch(URL)
    inner.body = "v2"
    refreshed = CachedFetcher(inner, cache, refresh=True).fetch(URL)
    assert refreshed.tier == "http" and refreshed.body == "v2"
    assert len(inner.calls) == 2
    later = CachedFetcher(inner, cache).fetch(URL)
    assert later.tier == "cache" and later.body == "v2"


def test_errors_are_not_cached(cache):
    inner = FakeFetcher(status=FetchStatus.ERROR, body="")
    fetcher = CachedFetcher(inner, cache)
    fetcher.fetch(URL)
    fetcher.fetch(URL)
    assert len(inner.calls) == 2


def test_blocked_results_are_remembered_briefly(cache):
    inner = FakeFetcher(status=FetchStatus.BLOCKED, body="")
    fetcher = CachedFetcher(inner, cache)
    fetcher.fetch(URL)
    again = fetcher.fetch(URL)
    assert len(inner.calls) == 1
    assert again.status is FetchStatus.BLOCKED and again.tier == "cache"


def test_a_failing_cache_never_breaks_fetching(tmp_path):
    inner = FakeFetcher()
    with BrokenCache(tmp_path / "c.db") as broken:
        fetcher = CachedFetcher(inner, broken)
        assert fetcher.fetch(URL).ok
        assert fetcher.fetch(URL).ok
    assert len(inner.calls) == 2


@pytest.fixture
def no_proxy(monkeypatch):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")


def test_with_the_real_http_fetcher(server, cache, no_proxy):
    fetcher = CachedFetcher(HttpFetcher(Config()), cache)
    first = fetcher.fetch(server + "/ok")
    second = fetcher.fetch(server + "/ok")
    assert first.tier == "http" and second.tier == "cache"
    assert "hello world" in second.body
    assert second.fetched_at == first.fetched_at


def test_real_gateway_errors_are_not_cached(server, cache, no_proxy):
    fetcher = CachedFetcher(HttpFetcher(Config()), cache)
    assert fetcher.fetch(server + "/boom").status is FetchStatus.ERROR
    assert fetcher.fetch(server + "/boom").tier == "http"


def test_results_made_up_by_the_governor_are_not_cached(cache):
    class Refusing(Fetcher):
        name = "refusing"

        def __init__(self) -> None:
            self.calls = 0

        def fetch(self, url: str) -> FetchResult:
            self.calls += 1
            return FetchResult(
                url=url, status=FetchStatus.BLOCKED, tier="governor", reason="backing off"
            )

    inner = Refusing()
    fetcher = CachedFetcher(inner, cache)
    fetcher.fetch(URL)
    again = fetcher.fetch(URL)
    assert inner.calls == 2 and again.tier == "governor"
    assert cache.stats().entries == 0

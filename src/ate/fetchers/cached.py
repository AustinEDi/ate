"""Cache wrapper: serve fresh pages from the cache, store what the inner fetcher returns."""

from __future__ import annotations

import contextlib

from ate.cache import Cache, CacheError
from ate.fetchers.base import Fetcher
from ate.models import FetchResult

#: Results made up by Atë itself (a refusal, a backoff) describe the moment, not the page.
NOT_CACHED_TIERS = frozenset({"governor"})


class CachedFetcher(Fetcher):
    """Wraps any fetcher. A cache that fails is skipped, never fatal."""

    name = "cache"

    def __init__(self, inner: Fetcher, cache: Cache, *, refresh: bool = False) -> None:
        self._inner = inner
        self._cache = cache
        self._refresh = refresh

    def fetch(self, url: str) -> FetchResult:
        if not self._refresh:
            try:
                cached = self._cache.get(url)
            except CacheError:
                cached = None
            if cached is not None:
                return cached

        result = self._inner.fetch(url)
        if result.tier not in NOT_CACHED_TIERS:
            with contextlib.suppress(CacheError):
                self._cache.put(result)
        return result

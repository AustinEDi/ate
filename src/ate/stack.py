"""Builds the fetcher chain shared by the CLI and the API."""

from __future__ import annotations

from collections.abc import Callable

from ate.cache import Cache
from ate.config import Config
from ate.domains import DomainRules
from ate.fetchers import CachedFetcher, CheckedFetcher, Fetcher, GovernedFetcher, HttpFetcher
from ate.governor import Governor
from ate.models import FetchResult, FetchStatus
from ate.netguard import private_reason
from ate.robots import RobotsChecker


class _Guarded(Fetcher):
    """Outermost layer: refuse non-public targets before the cache can answer for them.

    The cache file is shared with the CLI, which may have fetched a private address earlier.
    """

    name = "guarded"

    def __init__(self, inner: Fetcher, check: Callable[[str], str | None]) -> None:
        self._inner = inner
        self._check = check

    def fetch(self, url: str) -> FetchResult:
        reason = self._check(url)
        if reason:
            return FetchResult(
                url=url, status=FetchStatus.BLOCKED, tier="http", reason=reason, kind="private"
            )
        return self._inner.fetch(url)


def build_fetcher(
    config: Config,
    rules: DomainRules,
    cache: Cache | None,
    *,
    refresh: bool = False,
    guard: bool = False,
) -> Fetcher:
    """cache -> governor (rules, robots.txt, pacing) -> block detection -> HTTP.

    With guard=True, requests to non-public addresses are refused (see netguard).
    """
    return build_pair(config, rules, cache, guard=guard)[1 if refresh else 0]


def build_pair(
    config: Config, rules: DomainRules, cache: Cache | None, *, guard: bool = False
) -> tuple[Fetcher, Fetcher]:
    """Two fetchers over one shared chain: (normal, refreshing).

    They share pacing state and the cache, so a long-running server can honour a per-request
    "refresh" without building a second governor.
    """
    check = private_reason if guard and not config.allow_private else None
    http = HttpFetcher(config, url_check=check)
    robots = None
    if config.respect_robots:
        # robots.txt goes through the cache too, so it is not re-downloaded on every run
        source: Fetcher = CachedFetcher(http, cache) if cache is not None else http
        robots = RobotsChecker(source, agent=config.robots_agent)
    inner: Fetcher = CheckedFetcher(http) if config.detect_blocks else http
    governed: Fetcher = GovernedFetcher(inner, Governor.from_config(config), rules, robots)
    if cache is None:
        pair: tuple[Fetcher, Fetcher] = (governed, governed)
    else:
        pair = (CachedFetcher(governed, cache), CachedFetcher(governed, cache, refresh=True))
    if check is None:
        return pair
    return _Guarded(pair[0], check), _Guarded(pair[1], check)

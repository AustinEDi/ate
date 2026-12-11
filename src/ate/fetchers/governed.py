"""Polite wrapper: domain rules, robots.txt and pacing in front of any fetcher."""

from __future__ import annotations

from ate.domains import DomainRules
from ate.fetchers.base import Fetcher
from ate.governor import TIER, Governor
from ate.models import FetchResult, FetchStatus
from ate.robots import RobotsChecker
from ate.urls import domain_of


class GovernedFetcher(Fetcher):
    """Order of checks: domain rules, robots.txt, then the paced request itself.

    Anything refused here comes back as status "blocked" with tier "governor" and a reason.
    """

    name = "governed"

    def __init__(
        self,
        inner: Fetcher,
        governor: Governor,
        rules: DomainRules | None = None,
        robots: RobotsChecker | None = None,
    ) -> None:
        self._inner = inner
        self._governor = governor
        self._rules = rules or DomainRules()
        self._robots = robots

    def fetch(self, url: str) -> FetchResult:
        domain = domain_of(url)
        if not domain:
            return self._inner.fetch(url)  # let the fetcher report the bad URL

        rule = self._rules.for_url(url)
        if rule.blocked:
            return _refusal(url, f"{domain} is blocked by your domain rules", "rules")

        crawl_delay = None
        if self._robots is not None and rule.robots is not False:
            decision = self._robots.check(url)
            if not decision.allowed:
                return _refusal(url, decision.reason, "robots")
            crawl_delay = decision.crawl_delay

        delay = rule.min_delay if rule.min_delay is not None else self._governor.min_delay
        if crawl_delay is not None:
            delay = max(delay, crawl_delay)
        return self._governor.run(url, domain, lambda: self._inner.fetch(url), min_delay=delay)


def _refusal(url: str, reason: str, kind: str) -> FetchResult:
    return FetchResult(url=url, status=FetchStatus.BLOCKED, tier=TIER, reason=reason, kind=kind)

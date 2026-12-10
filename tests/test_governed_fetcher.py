from __future__ import annotations

import pytest

from ate import (
    Cache,
    CachedFetcher,
    CachePolicy,
    Config,
    DomainRules,
    Fetcher,
    FetchResult,
    FetchStatus,
    GovernedFetcher,
    Governor,
    HttpFetcher,
    RobotsChecker,
    parse_rules,
)

URL = "https://example.com/page"


class FakeTime:
    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class Inner(Fetcher):
    name = "inner"

    def __init__(self) -> None:
        self.calls: list[str] = []

    def fetch(self, url: str) -> FetchResult:
        self.calls.append(url)
        return FetchResult(
            url=url, status=FetchStatus.OK, tier="http", body="page", http_status=200
        )


class Robots(Fetcher):
    """A site whose robots.txt says whatever we tell it."""

    name = "robots-source"

    def __init__(self, body: str | None = None) -> None:
        self.body = body
        self.calls: list[str] = []

    def fetch(self, url: str) -> FetchResult:
        self.calls.append(url)
        if self.body is None:
            return FetchResult(url=url, status=FetchStatus.ERROR, tier="http", http_status=404)
        return FetchResult(
            url=url, status=FetchStatus.OK, tier="http", body=self.body, http_status=200
        )


def build(ft=None, robots_body=None, use_robots=True, rules=None, **gov):
    ft = ft or FakeTime()
    gov.setdefault("min_delay", 2.0)
    gov.setdefault("jitter", 0.0)
    governor = Governor(clock=ft.clock, sleep=ft.sleep, **gov)
    source = Robots(robots_body)
    inner = Inner()
    fetcher = GovernedFetcher(inner, governor, rules, RobotsChecker(source) if use_robots else None)
    return fetcher, inner, source, ft


def test_an_allowed_page_is_fetched():
    fetcher, inner, source, _ = build()
    result = fetcher.fetch(URL)
    assert result.ok and result.tier == "http" and result.body == "page"
    assert inner.calls == [URL]
    assert source.calls == ["https://example.com/robots.txt"]


def test_robots_disallow_refuses_without_touching_the_page():
    fetcher, inner, _, _ = build(robots_body="User-agent: *\nDisallow: /page\n")
    result = fetcher.fetch(URL)
    assert result.status is FetchStatus.BLOCKED and result.tier == "governor"
    assert result.reason == "disallowed by robots.txt"
    assert inner.calls == []


def test_robots_failure_refuses_for_now():
    fetcher, inner, source, _ = build()
    source.fetch = lambda url: FetchResult(  # type: ignore[method-assign]
        url=url, status=FetchStatus.ERROR, tier="http", http_status=503
    )
    result = fetcher.fetch(URL)
    assert result.status is FetchStatus.BLOCKED and "HTTP 503" in result.reason
    assert inner.calls == []


def test_a_blocked_domain_rule_refuses_everything():
    rules = parse_rules({"example.com": {"blocked": True}})
    fetcher, inner, source, _ = build(rules=rules)
    result = fetcher.fetch("https://news.example.com/x")
    assert result.status is FetchStatus.BLOCKED and result.tier == "governor"
    assert "blocked by your domain rules" in result.reason
    assert inner.calls == [] and source.calls == []


def test_a_robots_off_rule_skips_the_check():
    rules = parse_rules({"example.com": {"robots": False}})
    fetcher, inner, source, _ = build(robots_body="User-agent: *\nDisallow: /\n", rules=rules)
    assert fetcher.fetch(URL).ok
    assert source.calls == []


def test_without_a_robots_checker_nothing_is_checked():
    fetcher, inner, source, _ = build(robots_body="User-agent: *\nDisallow: /\n", use_robots=False)
    assert fetcher.fetch(URL).ok
    assert source.calls == []


def test_repeat_requests_are_paced():
    fetcher, _, _, ft = build()
    fetcher.fetch(URL)
    fetcher.fetch(URL + "2")
    assert ft.sleeps == [2.0]


def test_a_domain_rule_sets_its_own_delay():
    rules = parse_rules({"example.com": {"min_delay": 8}})
    fetcher, _, _, ft = build(rules=rules)
    fetcher.fetch(URL)
    fetcher.fetch(URL + "2")
    assert ft.sleeps == [8.0]


def test_a_star_rule_sets_the_default_delay():
    rules = parse_rules({"*": {"min_delay": 3}})
    fetcher, _, _, ft = build(rules=rules)
    fetcher.fetch(URL)
    fetcher.fetch("https://other.org/x")
    fetcher.fetch(URL + "2")
    assert ft.sleeps == [3.0]


def test_the_sites_crawl_delay_is_used_when_longer():
    fetcher, _, _, ft = build(robots_body="User-agent: *\nCrawl-delay: 10\n")
    fetcher.fetch(URL)
    fetcher.fetch(URL + "2")
    assert ft.sleeps == [10.0]


def test_a_short_crawl_delay_does_not_speed_us_up():
    fetcher, _, _, ft = build(robots_body="User-agent: *\nCrawl-delay: 1\n")
    fetcher.fetch(URL)
    fetcher.fetch(URL + "2")
    assert ft.sleeps == [2.0]


def test_a_bad_url_goes_straight_to_the_fetcher_to_report():
    fetcher, inner, source, _ = build()
    fetcher.fetch("not a url")
    assert inner.calls == ["not a url"] and source.calls == []


# -- with the real HTTP fetcher and the local test server ------------------------------------


@pytest.fixture
def no_proxy(monkeypatch):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")


def real(ft: FakeTime, rules: DomainRules | None = None, **gov) -> GovernedFetcher:
    http = HttpFetcher(Config(timeout=5))
    gov.setdefault("min_delay", 0.0)
    gov.setdefault("jitter", 0.0)
    governor = Governor(clock=ft.clock, sleep=ft.sleep, **gov)
    return GovernedFetcher(http, governor, rules, RobotsChecker(http))


def test_real_robots_txt_keeps_us_out_of_a_path(server, ctl, no_proxy):
    ctl.set_robots("User-agent: *\nDisallow: /article\n")
    fetcher = real(FakeTime())
    assert fetcher.fetch(server + "/ok").ok
    refused = fetcher.fetch(server + "/article")
    assert refused.status is FetchStatus.BLOCKED and refused.tier == "governor"
    assert ctl.pages() == ["/ok"]  # the disallowed page was never requested
    assert ctl.hits.count("/robots.txt") == 1


def test_real_429_with_retry_after_slows_the_next_request(server, ctl, no_proxy):
    ft = FakeTime()
    fetcher = real(ft, max_wait=60)
    first = fetcher.fetch(server + "/limited")
    assert first.status is FetchStatus.BLOCKED and first.retry_after == 30
    assert fetcher.fetch(server + "/ok").ok
    assert ft.sleeps == [30.0]
    assert ctl.pages() == ["/limited", "/ok"]


def test_real_long_backoff_is_refused_and_not_cached(server, ctl, no_proxy, tmp_path):
    ft = FakeTime()
    governed = real(ft, max_wait=10)
    with Cache(tmp_path / "c.db", CachePolicy(default_ttl=100, negative_ttl=100)) as cache:
        fetcher = CachedFetcher(governed, cache)
        assert fetcher.fetch(server + "/limited").retry_after == 30
        refused = fetcher.fetch(server + "/ok")
        assert refused.tier == "governor" and refused.retry_after == 30
        assert ctl.pages() == ["/limited"]  # backing off: the server was left alone

        ft.now += 31  # the backoff is over; the refusal must not have been cached
        again = fetcher.fetch(server + "/ok")
        assert again.ok and again.tier == "http"
        assert ctl.pages() == ["/limited", "/ok"]

from __future__ import annotations

import threading
import time

import pytest

from ate import Fetcher, FetchResult, FetchStatus, RobotsChecker
from ate.robots import origin_of, parse_robots


class FakeSite(Fetcher):
    """Serves one canned robots.txt response and counts how often it was asked."""

    name = "fake"

    def __init__(self, status=FetchStatus.OK, body="", http_status=200, delay=0.0) -> None:
        self.status, self.body, self.http_status, self.delay = status, body, http_status, delay
        self.calls: list[str] = []

    def fetch(self, url: str) -> FetchResult:
        self.calls.append(url)
        if self.delay:
            time.sleep(self.delay)
        return FetchResult(
            url=url,
            status=self.status,
            tier="http",
            body=self.body,
            http_status=self.http_status,
        )


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_rules_are_followed():
    site = FakeSite(body="User-agent: *\nDisallow: /private\n")
    c = RobotsChecker(site)
    assert c.check("https://e.com/public/page").allowed
    denied = c.check("https://e.com/private/page")
    assert not denied.allowed and denied.reason == "disallowed by robots.txt"


def test_rules_for_our_own_agent_beat_the_star_rules():
    body = "User-agent: Ate\nDisallow: /\n\nUser-agent: *\nAllow: /\n"
    assert not RobotsChecker(FakeSite(body=body)).check("https://e.com/x").allowed
    assert RobotsChecker(FakeSite(body=body), agent="OtherBot").check("https://e.com/x").allowed


def test_allow_overrides_a_broader_disallow():
    body = "User-agent: *\nAllow: /public\nDisallow: /\n"
    c = RobotsChecker(FakeSite(body=body))
    assert c.check("https://e.com/public/a").allowed
    assert not c.check("https://e.com/secret").allowed


def test_crawl_delay_is_reported():
    c = RobotsChecker(FakeSite(body="User-agent: *\nCrawl-delay: 7\n"))
    decision = c.check("https://e.com/x")
    assert decision.allowed and decision.crawl_delay == 7.0


def test_no_crawl_delay_means_none():
    assert (
        RobotsChecker(FakeSite(body="User-agent: *\n")).check("https://e.com/").crawl_delay is None
    )


def test_asks_for_robots_txt_at_the_origin_once():
    site = FakeSite(body="User-agent: *\nDisallow: /x\n")
    c = RobotsChecker(site)
    for path in ("/a", "/b", "/x"):
        c.check(f"https://e.com{path}")
    assert site.calls == ["https://e.com/robots.txt"]


def test_robots_expire_and_are_fetched_again():
    clock, site = Clock(), FakeSite(body="User-agent: *\n")
    c = RobotsChecker(site, ttl=100, clock=clock)
    c.check("https://e.com/a")
    clock.now += 99
    c.check("https://e.com/a")
    assert len(site.calls) == 1
    clock.now += 2
    c.check("https://e.com/a")
    assert len(site.calls) == 2


def test_each_origin_has_its_own_robots():
    site = FakeSite()
    c = RobotsChecker(site)
    for url in ("https://e.com/", "http://e.com/", "https://e.com:8443/", "https://other.org/"):
        c.check(url)
    assert site.calls == [
        "https://e.com/robots.txt",
        "http://e.com/robots.txt",
        "https://e.com:8443/robots.txt",
        "https://other.org/robots.txt",
    ]


def test_missing_robots_allows_everything():
    site = FakeSite(status=FetchStatus.ERROR, http_status=404)
    assert RobotsChecker(site).check("https://e.com/anything").allowed


@pytest.mark.parametrize("http_status", [401, 403, 410])
def test_other_4xx_also_allows_everything(http_status):
    status = FetchStatus.BLOCKED if http_status in (401, 403) else FetchStatus.ERROR
    site = FakeSite(status=status, http_status=http_status)
    assert RobotsChecker(site).check("https://e.com/anything").allowed


def test_empty_robots_allows_everything():
    site = FakeSite(status=FetchStatus.EMPTY, http_status=200)
    assert RobotsChecker(site).check("https://e.com/anything").allowed


@pytest.mark.parametrize("http_status", [500, 502, 503, 429])
def test_struggling_site_is_refused_for_a_while(http_status):
    status = FetchStatus.BLOCKED if http_status == 429 else FetchStatus.ERROR
    clock = Clock()
    site = FakeSite(status=status, http_status=http_status)
    c = RobotsChecker(site, unreachable_ttl=300, clock=clock)
    decision = c.check("https://e.com/x")
    assert not decision.allowed and f"HTTP {http_status}" in decision.reason
    c.check("https://e.com/y")
    assert len(site.calls) == 1  # remembered for the unreachable window

    clock.now += 301  # the site recovers
    site.status, site.http_status, site.body = FetchStatus.OK, 200, "User-agent: *\n"
    assert c.check("https://e.com/x").allowed
    assert len(site.calls) == 2


def test_a_connection_failure_allows_but_is_not_remembered():
    site = FakeSite(status=FetchStatus.ERROR, http_status=None)
    c = RobotsChecker(site)
    assert c.check("https://e.com/x").allowed
    assert c.check("https://e.com/x").allowed
    assert len(site.calls) == 2


@pytest.mark.parametrize("url", ["ftp://e.com/x", "file:///etc/passwd", "nonsense", "", "http://"])
def test_non_http_urls_are_not_checked(url):
    site = FakeSite()
    assert RobotsChecker(site).check(url).allowed
    assert site.calls == []


def test_concurrent_checks_fetch_robots_once():
    site = FakeSite(body="User-agent: *\n", delay=0.05)
    c = RobotsChecker(site)
    threads = [threading.Thread(target=c.check, args=("https://e.com/x",)) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(site.calls) == 1


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://Example.com/a/b?c=1#d", "https://example.com"),
        ("http://example.com:8080/x", "http://example.com:8080"),
        ("http://[::1]:9000/x", "http://[::1]:9000"),
        ("ftp://example.com/x", None),
        ("example.com", None),
        ("http://[bad", None),
    ],
)
def test_origin_of(url, expected):
    assert origin_of(url) == expected


# -- the parser itself ---------------------------------------------------------------------


def allows(text: str, url: str, agent: str = "Ate") -> bool:
    return parse_robots(text, agent).allows(url)


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://e.com/doc.pdf", False),
        ("https://e.com/a/b/doc.pdf", False),
        ("https://e.com/doc.pdf?download=1", True),  # "$" means the URL ends there
        ("https://e.com/doc.pdfx", True),
        ("https://e.com/doc.html", True),
    ],
)
def test_wildcard_and_end_anchor(url, expected):
    assert allows("User-agent: *\nDisallow: /*.pdf$\n", url) is expected


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://e.com/page?session=abc", False),
        ("https://e.com/a/b?x=1&session=2", False),
        ("https://e.com/page?other=1", True),
        ("https://e.com/page", True),
    ],
)
def test_wildcards_match_the_query_string(url, expected):
    assert allows("User-agent: *\nDisallow: /*?*session=\n", url) is expected


def test_the_longest_matching_rule_wins():
    text = "User-agent: *\nDisallow: /a\nAllow: /a/b\nDisallow: /a/b/c\n"
    assert allows(text, "https://e.com/a/x") is False
    assert allows(text, "https://e.com/a/b/x") is True
    assert allows(text, "https://e.com/a/b/c/d") is False


def test_allow_wins_a_tie():
    assert allows("User-agent: *\nDisallow: /same\nAllow: /same\n", "https://e.com/same")
    assert allows("User-agent: *\nAllow: /same\nDisallow: /same\n", "https://e.com/same")


def test_an_empty_disallow_allows_everything():
    assert allows("User-agent: *\nDisallow:\n", "https://e.com/anything")


def test_disallow_everything_and_root():
    assert not allows("User-agent: *\nDisallow: /\n", "https://e.com/")
    assert not allows("User-agent: *\nDisallow: /\n", "https://e.com")


def test_paths_are_prefix_matches_and_case_sensitive():
    text = "User-agent: *\nDisallow: /Private\n"
    assert not allows(text, "https://e.com/Private/x")
    assert not allows(text, "https://e.com/Privately")
    assert allows(text, "https://e.com/private")


def test_comments_blank_lines_crlf_and_bom_are_handled():
    text = "﻿# top\r\n\r\nUSER-AGENT: *  # everyone\r\nDISALLOW: /x # no\r\n"
    assert not allows(text, "https://e.com/x/1")
    assert allows(text, "https://e.com/y")


def test_groups_with_several_agent_lines_and_rules_before_any_agent():
    text = "Disallow: /ignored\nUser-agent: Foo\nUser-agent: Ate\nDisallow: /both\n"
    assert not allows(text, "https://e.com/both")
    assert allows(text, "https://e.com/ignored")


def test_two_groups_for_the_same_agent_are_merged():
    text = "User-agent: Ate\nDisallow: /one\n\nUser-agent: Other\nDisallow: /x\n\n"
    text += "User-agent: ate\nDisallow: /two\n"
    assert not allows(text, "https://e.com/one")
    assert not allows(text, "https://e.com/two")
    assert allows(text, "https://e.com/x")


def test_a_named_group_replaces_the_star_group():
    text = "User-agent: Ate\nAllow: /\n\nUser-agent: *\nDisallow: /\n"
    assert allows(text, "https://e.com/x")
    assert not allows(text, "https://e.com/x", agent="Someone")


def test_agent_names_must_match_exactly():
    text = "User-agent: Ate-Bot\nDisallow: /\n\nUser-agent: *\nAllow: /\n"
    assert allows(text, "https://e.com/x")


def test_no_matching_group_allows_everything():
    assert allows("User-agent: Other\nDisallow: /\n", "https://e.com/x")
    assert allows("", "https://e.com/x")


@pytest.mark.parametrize(
    "value,expected", [("7", 7.0), ("2.5", 2.5), ("0", None), ("-3", None), ("soon", None)]
)
def test_crawl_delay_values(value, expected):
    assert parse_robots(f"User-agent: *\nCrawl-delay: {value}\n").crawl_delay == expected


def test_sitemap_lines_and_unknown_fields_are_ignored():
    text = "Sitemap: https://e.com/s.xml\nUser-agent: *\nHost: e.com\nDisallow: /x\n"
    assert not allows(text, "https://e.com/x")


def test_a_hostile_pattern_cannot_stall_the_matcher():
    text = "User-agent: *\nDisallow: /" + "*a" * 3000 + "b$\n"
    started = time.monotonic()
    assert allows(text, "https://e.com/" + "a" * 6000)
    assert time.monotonic() - started < 2

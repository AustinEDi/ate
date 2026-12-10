from __future__ import annotations

import pytest

from ate.urls import domain_chain, domain_of, normalize_url


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("HTTP://Example.COM/Path", "http://example.com/Path"),
        ("https://example.com", "https://example.com/"),
        ("https://example.com:443/a", "https://example.com/a"),
        ("http://example.com:80/a", "http://example.com/a"),
        ("http://example.com:8080/a", "http://example.com:8080/a"),
        ("https://example.com/a#section", "https://example.com/a"),
        ("https://example.com/a?utm_source=x&id=7", "https://example.com/a?id=7"),
        ("https://example.com/a?id=7&fbclid=abc&gclid=1", "https://example.com/a?id=7"),
        ("https://example.com/a?UTM_Medium=x", "https://example.com/a"),
        ("https://example.com/a?", "https://example.com/a"),
        ("https://example.com/a?b=2&&a=1", "https://example.com/a?b=2&a=1"),
        ("  https://example.com/a  ", "https://example.com/a"),
        ("https://user:pw@Example.com/a", "https://user:pw@example.com/a"),
        ("http://[::1]:8000/x", "http://[::1]:8000/x"),
    ],
)
def test_normalize_url(raw, expected):
    assert normalize_url(raw) == expected


def test_query_order_is_kept():
    assert normalize_url("https://e.com/?b=1&a=2") == "https://e.com/?b=1&a=2"


@pytest.mark.parametrize(
    "raw",
    ["", "example.com", "ftp://example.com/x", "file:///etc/passwd", "http://[bad", "http://"],
)
def test_invalid_urls_are_returned_unchanged(raw):
    assert normalize_url(raw) == raw.strip()


def test_bad_port_does_not_raise():
    assert normalize_url("http://example.com:99999/x") == "http://example.com:99999/x"


def test_domain_of():
    assert domain_of("https://News.Example.com:8080/a?b=1") == "news.example.com"
    assert domain_of("not a url") == ""
    assert domain_of("http://[bad") == ""


def test_domain_chain():
    assert domain_chain("a.b.example.com") == ["a.b.example.com", "b.example.com", "example.com"]
    assert domain_chain("example.com") == ["example.com"]
    assert domain_chain("localhost") == ["localhost"]
    assert domain_chain("127.0.0.1") == ["127.0.0.1"]
    assert domain_chain("::1") == ["::1"]
    assert domain_chain("") == [""]

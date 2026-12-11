"""Block-page and empty-page detection."""

from __future__ import annotations

import time

import pytest

from ate.detect import classify
from ate.models import FetchResult, FetchStatus

LONG = " ".join(f"word{i}" for i in range(600))


def ok(html: str, content_type: str = "text/html") -> FetchResult:
    return FetchResult(
        url="https://example.com/",
        status=FetchStatus.OK,
        tier="http",
        http_status=200,
        content_type=content_type,
        body=html,
    )


def page(title: str, body: str, head: str = "") -> str:
    return f"<html><head><title>{title}</title>{head}</head><body>{body}</body></html>"


@pytest.mark.parametrize(
    ("html", "vendor"),
    [
        (page("Just a moment...", "<p>Checking your browser</p>"), "bot check"),
        (
            page("x", "<p>Hi</p><script src='/cdn-cgi/challenge-platform/h/b'></script>"),
            "Cloudflare",
        ),
        (page("x", "<p>Cloudflare Ray ID: 123abc</p>"), "Cloudflare"),
        (page("x", "<p>Incapsula incident ID: 1-2</p>"), "Imperva"),
        (page("Pardon Our Interruption", "<p>Please wait</p>"), "bot check"),
        (page("x", "<div id='px-captcha'></div><p>Press &amp; Hold</p>"), "PerimeterX"),
        (
            page("x", "<script src='https://geo.captcha-delivery.com/c.js'></script><p>Hi</p>"),
            "DataDome",
        ),
        (page("x", "<p>Reference #18.2d351ab8.1557333295.a4e16ab</p>"), "Akamai"),
        (
            page(
                "x", "<p>Our systems have detected unusual traffic from your computer network</p>"
            ),
            "Google",
        ),
    ],
)
def test_challenge_pages(html, vendor):
    verdict = classify(ok(html))
    assert verdict is not None
    assert verdict.status is FetchStatus.BLOCKED
    assert verdict.kind == "challenge"
    assert vendor in verdict.reason


@pytest.mark.parametrize(
    "title",
    ["Access Denied", "403 Forbidden", "You have been blocked", "Request blocked"],
)
def test_denied_pages(title):
    verdict = classify(ok(page(title, f"<h1>{title}</h1><p>Not allowed.</p>")))
    assert verdict is not None
    assert (verdict.status, verdict.kind) == (FetchStatus.BLOCKED, "denied")


def test_captcha_wall():
    html = page(
        "Hello",
        "<p>Please verify you are not a robot.</p><div class='g-recaptcha'></div>",
    )
    verdict = classify(ok(html))
    assert verdict is not None
    assert verdict.kind == "captcha"


def test_login_wall():
    html = page(
        "Sign in", "<form><input type='password'><button>Log in</button></form><p>Welcome</p>"
    )
    verdict = classify(ok(html))
    assert verdict is not None
    assert (verdict.status, verdict.kind) == (FetchStatus.BLOCKED, "login")


@pytest.mark.parametrize(
    "body",
    [
        "<div id='root'></div><script src='/app.js'></script>",
        '<div id="__next"></div>',
        "<noscript>You need to enable JavaScript to run this app.</noscript>",
    ],
)
def test_javascript_shell(body):
    verdict = classify(ok(page("App", body)))
    assert verdict is not None
    assert (verdict.status, verdict.kind) == (FetchStatus.EMPTY, "javascript")


def test_blank_page():
    verdict = classify(ok(page("x", "")))
    assert verdict is not None
    assert (verdict.status, verdict.kind) == (FetchStatus.EMPTY, "empty")


# ---- things that must NOT be flagged ----------------------------------------------


def test_example_com_style_page_is_content():
    html = (
        "<html><head><title>Example Domain</title><script src='/x.js'></script></head><body>"
        "<div><h1>Example Domain</h1><p>This domain is for use in illustrative examples in "
        "documents. You may use this domain in literature without prior coordination or asking "
        "for permission.</p><p><a href='https://iana.org/domains/example'>More information</a>"
        "</p></div></body></html>"
    )
    assert classify(ok(html)) is None


@pytest.mark.parametrize(
    "extra",
    [
        "<div class='g-recaptcha'></div><p>Please verify you are human</p>",
        "<p>Cloudflare Ray ID: abc</p><p>Just a moment, please verify you are human.</p>",
        "<script src='/cdn-cgi/challenge-platform/h/b'></script>",
        "<input type='password'><p>Sign in to comment</p>",
        "<div id='root'></div>",
        "<h1>Access Denied</h1>",
    ],
)
def test_long_articles_mentioning_block_things_are_content(extra):
    html = page("An article about web security", f"<article><p>{LONG}</p></article>{extra}")
    assert classify(ok(html)) is None


def test_short_legit_page_with_login_link_is_content():
    html = page(
        "Docs", "<p>How to log in to the service: use your email.</p><a href='/l'>Login</a>"
    )
    assert classify(ok(html)) is None


@pytest.mark.parametrize(
    "result",
    [
        FetchResult(url="u", status=FetchStatus.BLOCKED, tier="http", body="<html>Just a moment"),
        FetchResult(url="u", status=FetchStatus.ERROR, tier="http"),
        FetchResult(
            url="u", status=FetchStatus.OK, tier="http", content_type="text/plain", body=""
        ),
        FetchResult(
            url="u", status=FetchStatus.OK, tier="http", content_type="application/pdf", body="x"
        ),
        FetchResult(
            url="u",
            status=FetchStatus.OK,
            tier="http",
            content_type="application/json",
            body='{"title": "Just a moment"}',
        ),
    ],
)
def test_non_ok_and_non_html_are_ignored(result):
    assert classify(result) is None


def test_missing_content_type_falls_back_to_sniffing():
    html = page("Just a moment...", "<p>Checking your browser</p>")
    result = ok(html, content_type="")
    verdict = classify(result)
    assert verdict is not None and verdict.kind == "challenge"


def test_plain_text_body_without_content_type_is_ignored():
    assert classify(ok("hello there", content_type="")) is None


def test_two_megabyte_page_is_classified_quickly():
    html = page(
        "Big", "<article>" + ("<p>" + "lorem ipsum dolor " * 30 + "</p>") * 4000 + "</article>"
    )
    assert len(html) > 2_000_000
    started = time.perf_counter()
    assert classify(ok(html)) is None
    assert time.perf_counter() - started < 5

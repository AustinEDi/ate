from __future__ import annotations

import pytest

from ate import Config, FetchStatus, HttpFetcher


@pytest.fixture(autouse=True)
def _no_proxy(monkeypatch):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")


def fetch(server: str, path: str, **config):
    return HttpFetcher(Config(**config)).fetch(server + path)


def test_ok_page(server):
    r = fetch(server, "/ok")
    assert r.status is FetchStatus.OK and r.ok
    assert r.tier == "http"
    assert r.http_status == 200
    assert r.content_type == "text/html"
    assert "hello world" in r.body
    assert r.fetched_at and r.elapsed_ms >= 0
    assert not r.truncated


def test_sends_configured_headers(server):
    r = fetch(server, "/echo-headers", user_agent="TestAgent/9")
    assert "User-Agent: TestAgent/9" in r.body
    assert "Accept-Language: en-US" in r.body
    assert "Accept-Encoding: gzip" in r.body


def test_empty_body(server):
    r = fetch(server, "/empty")
    assert r.status is FetchStatus.EMPTY
    assert r.reason == "empty body"


def test_gzip_decoded(server):
    assert "zipped" in fetch(server, "/gzip").body


def test_unsupported_encoding_is_error(server):
    r = fetch(server, "/br")
    assert r.status is FetchStatus.ERROR
    assert "content encoding" in r.reason


def test_redirect_followed(server):
    r = fetch(server, "/redirect")
    assert r.ok and r.final_url.endswith("/ok")
    assert r.url.endswith("/redirect")


@pytest.mark.parametrize("path,code", [("/forbidden", 403), ("/limited", 429)])
def test_blocked_codes(server, path, code):
    r = fetch(server, path)
    assert r.status is FetchStatus.BLOCKED
    assert r.http_status == code
    assert f"HTTP {code}" in r.reason


def test_retry_after_is_reported(server):
    assert "retry after 30" in fetch(server, "/limited").reason


@pytest.mark.parametrize("path,code", [("/missing", 404), ("/boom", 500)])
def test_other_http_errors(server, path, code):
    r = fetch(server, path)
    assert r.status is FetchStatus.ERROR
    assert r.http_status == code


def test_non_text_content_rejected(server):
    r = fetch(server, "/pdf")
    assert r.status is FetchStatus.ERROR
    assert "application/pdf" in r.reason
    assert r.body == ""


def test_truncates_plain_body(server):
    r = fetch(server, "/big", max_bytes=1000)
    assert r.truncated
    assert len(r.body) == 1000


def test_truncates_gzip_body(server):
    r = fetch(server, "/gzip-big", max_bytes=1000)
    assert r.truncated
    assert len(r.body) == 1000


def test_not_truncated_under_limit(server):
    r = fetch(server, "/big", max_bytes=1_000_000)
    assert not r.truncated
    assert len(r.body) == len("x" * 1000 + "\n") * 50


def test_declared_charset(server):
    assert "café" in fetch(server, "/latin1").body


def test_unknown_charset_falls_back(server):
    assert fetch(server, "/badcharset").body == "plain"


def test_cookies_persist_between_calls(server):
    fetcher = HttpFetcher()
    assert fetcher.fetch(server + "/needs-cookie").status is FetchStatus.BLOCKED
    assert fetcher.fetch(server + "/cookie").ok
    assert fetcher.fetch(server + "/needs-cookie").ok


def test_timeout_reported(server):
    r = fetch(server, "/slow", timeout=0.3)
    assert r.status is FetchStatus.ERROR
    assert "timed out" in r.reason or "timeout" in r.reason.lower()


def test_connection_refused():
    r = HttpFetcher(Config(timeout=2)).fetch("http://127.0.0.1:1/")
    assert r.status is FetchStatus.ERROR
    assert r.reason


@pytest.mark.parametrize(
    "url", ["", "ftp://example.com/x", "file:///etc/passwd", "example.com", "http://"]
)
def test_bad_urls_never_raise(url):
    r = HttpFetcher().fetch(url)
    assert r.status is FetchStatus.ERROR
    assert "URL" in r.reason


def test_result_dict_is_json_friendly(server):
    import json

    data = fetch(server, "/ok").to_dict()
    assert data["status"] == "ok"
    json.dumps(data)

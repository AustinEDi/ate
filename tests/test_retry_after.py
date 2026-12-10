from __future__ import annotations

import time
from email.utils import formatdate

import pytest

from ate import Config, FetchStatus, HttpFetcher
from ate.fetchers.http import _parse_retry_after


@pytest.fixture(autouse=True)
def _no_proxy(monkeypatch):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")


@pytest.mark.parametrize("value", [None, "", "   ", "soon", "12.5", "-4"])
def test_unusable_values_give_none(value):
    assert _parse_retry_after(value) is None


def test_seconds():
    assert _parse_retry_after("30") == 30
    assert _parse_retry_after(" 120 ") == 120
    assert _parse_retry_after("0") == 0


def test_http_date_in_the_future():
    seconds = _parse_retry_after(formatdate(time.time() + 90, usegmt=True))
    assert seconds is not None and 85 <= seconds <= 91


def test_http_date_in_the_past_is_zero():
    assert _parse_retry_after(formatdate(time.time() - 500, usegmt=True)) == 0


def test_a_429_carries_retry_after_as_a_number(server):
    result = HttpFetcher(Config()).fetch(server + "/limited")
    assert result.status is FetchStatus.BLOCKED
    assert result.retry_after == 30
    assert "retry after 30" in result.reason


def test_other_responses_have_no_retry_after(server):
    fetcher = HttpFetcher(Config())
    assert fetcher.fetch(server + "/ok").retry_after is None
    assert fetcher.fetch(server + "/forbidden").retry_after is None
    assert fetcher.fetch(server + "/boom").retry_after is None

"""The private-address guard."""

from __future__ import annotations

import pytest

from ate import Config, FetchStatus, HttpFetcher
from ate.netguard import private_reason


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://localhost:8080/x",
        "http://10.0.0.5/",
        "http://192.168.1.1/",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/",
        "http://[::ffff:127.0.0.1]/",
        "http://100.64.0.1/",
        "http://0.0.0.0/",
    ],
)
def test_non_public_addresses_are_refused(url):
    assert private_reason(url) is not None


@pytest.mark.parametrize("url", ["http://93.184.216.34/", "http://[2606:4700::1111]/", "not a url"])
def test_public_addresses_pass(url):
    assert private_reason(url) is None


def test_unresolvable_name_is_left_to_the_fetcher():
    assert private_reason("http://no-such-host.invalid/") is None


def test_http_fetcher_refuses_and_never_connects(server, ctl):
    result = HttpFetcher(Config(), url_check=private_reason).fetch(server + "/ok")
    assert result.status is FetchStatus.BLOCKED and result.kind == "private"
    assert ctl.hits == []


def test_redirect_to_private_address_is_refused(server, ctl):
    # the first URL passes the check, the redirect target does not
    def check(url: str) -> str | None:
        return "no" if url.endswith("/ok") else None

    result = HttpFetcher(Config(), url_check=check).fetch(server + "/redirect")
    assert result.status is FetchStatus.BLOCKED and result.kind == "private"
    assert "redirect refused" in result.reason
    assert ctl.pages() == ["/redirect"]

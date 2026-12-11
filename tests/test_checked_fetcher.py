"""CheckedFetcher and block detection through the whole stack."""

from __future__ import annotations

import json

from ate.cache import Cache, CachePolicy
from ate.cli import main
from ate.config import Config
from ate.fetchers import CachedFetcher, CheckedFetcher, GovernedFetcher, HttpFetcher
from ate.governor import Governor
from ate.models import FetchStatus


def stack(config: Config):
    return CheckedFetcher(HttpFetcher(config))


def test_challenge_page_comes_back_blocked(server):
    result = stack(Config()).fetch(server + "/challenge")
    assert result.status is FetchStatus.BLOCKED
    assert result.kind == "challenge"
    assert result.http_status == 200
    assert "Just a moment" in result.body  # body is kept for inspection


def test_denied_login_blank_and_shell(server):
    fetch = stack(Config()).fetch
    assert fetch(server + "/denied").kind == "denied"
    login = fetch(server + "/login")
    assert (login.status, login.kind) == (FetchStatus.BLOCKED, "login")
    assert (fetch(server + "/blank").status, fetch(server + "/blank").kind) == (
        FetchStatus.EMPTY,
        "empty",
    )
    shell = fetch(server + "/shell")
    assert (shell.status, shell.kind) == (FetchStatus.EMPTY, "javascript")


def test_real_pages_pass_through(server):
    for path in ("/ok", "/article"):
        result = stack(Config()).fetch(server + path)
        assert result.status is FetchStatus.OK
        assert result.kind == ""


def test_http_errors_carry_kinds(server):
    fetch = HttpFetcher(Config()).fetch
    assert fetch(server + "/forbidden").kind == "forbidden"
    assert fetch(server + "/limited").kind == "rate_limited"


def test_challenge_triggers_governor_backoff_but_login_does_not(server):
    sleeps: list[float] = []
    now = [0.0]

    def make():
        return Governor(
            min_delay=0.0,
            jitter=0.0,
            max_wait=0.0,
            clock=lambda: now[0],
            sleep=lambda s: sleeps.append(s),
        )

    config = Config()
    challenged = GovernedFetcher(CheckedFetcher(HttpFetcher(config)), make())
    challenged.fetch(server + "/challenge")
    second = challenged.fetch(server + "/challenge")
    assert second.tier == "governor" and second.kind == "backoff"

    login = GovernedFetcher(CheckedFetcher(HttpFetcher(config)), make())
    login.fetch(server + "/login")
    again = login.fetch(server + "/login")
    assert again.tier == "http"  # a login wall is not pushback


def test_blocked_result_is_negative_cached_with_kind(server, tmp_path, ctl):
    cache = Cache(tmp_path / "c.db", CachePolicy())
    fetcher = CachedFetcher(CheckedFetcher(HttpFetcher(Config())), cache)
    first = fetcher.fetch(server + "/challenge")
    second = fetcher.fetch(server + "/challenge")
    cache.close()
    assert first.tier == "http" and second.tier == "cache"
    assert second.status is FetchStatus.BLOCKED and second.kind == "challenge"
    assert ctl.pages() == ["/challenge"]


def test_cli_reports_kind_and_exits_1(server, capsys):
    code = main(["fetch", server + "/challenge", "--no-cache"])
    err = capsys.readouterr().err
    assert code == 1
    assert "status=blocked" in err and "kind=challenge" in err


def test_cli_json_has_kind(server, capsys):
    main(["fetch", server + "/denied", "--json", "--no-cache"])
    data = json.loads(capsys.readouterr().out)
    assert data["status"] == "blocked" and data["kind"] == "denied"


def test_cli_no_detect_returns_the_page_as_is(server, capsys):
    code = main(["fetch", server + "/challenge", "--no-cache", "--no-detect"])
    out = capsys.readouterr()
    assert code == 0
    assert "status=ok" in out.err


def test_env_switch_turns_detection_off(server, capsys, monkeypatch):
    monkeypatch.setenv("ATE_DETECT", "off")
    code = main(["fetch", server + "/challenge", "--no-cache"])
    assert code == 0
    assert "status=ok" in capsys.readouterr().err

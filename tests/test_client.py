"""The Python client (in-process and over HTTP) and `ate batch`."""

from __future__ import annotations

import io
import json
import threading
import time

import pytest

from ate import (
    Ate,
    AteClient,
    AteClientError,
    Cache,
    CachePolicy,
    Config,
    Fetched,
    FetchFailedError,
    FetchResult,
    FetchStatus,
)
from ate.api import ApiServer, render
from ate.cli import main, read_url_list
from ate.domains import DomainRules
from ate.stack import build_pair

FAST = Config(min_delay=0.0, respect_robots=False)


@pytest.fixture
def local(tmp_path):
    config = Config(min_delay=0.0, respect_robots=False, cache_path=str(tmp_path / "local.db"))
    with Ate(config, DomainRules()) as ate:
        yield ate


@pytest.fixture
def remote(tmp_path):
    store = Cache(tmp_path / "api.db", CachePolicy())
    fetcher, refreshing = build_pair(FAST, DomainRules(), store)
    srv = ApiServer(("127.0.0.1", 0), fetcher, refreshing=refreshing, cache=store, token="tok")
    threading.Thread(target=srv.serve_forever, args=(0.02,), daemon=True).start()
    yield AteClient(f"http://127.0.0.1:{srv.server_address[1]}", token="tok", timeout=20)
    srv.shutdown()
    srv.server_close()
    store.close()


@pytest.fixture(params=["local", "remote"])
def client(request):
    return request.getfixturevalue(request.param)


def test_fetch_gives_a_page(client, server):
    page = client.fetch(server + "/article")
    assert page.ok and page.status == "ok" and page.kind == ""
    assert page.markdown and page.title and page.page.word_count > 0
    assert page.result.tier == "http"


def test_second_fetch_is_cached_and_refresh_skips_it(client, server, ctl):
    client.fetch(server + "/ok")
    assert client.fetch(server + "/ok").result.tier == "cache"
    assert client.fetch(server + "/ok", refresh=True).result.tier == "http"
    assert ctl.pages() == ["/ok", "/ok"]


def test_raw_and_max_chars(client, server):
    raw = client.fetch(server + "/ok", raw=True)
    assert raw.page is None and raw.markdown == raw.result.body and raw.markdown
    short = client.fetch(server + "/article", max_chars=15)
    assert len(short.markdown) <= 15 and short.markdown_truncated


def test_blocked_page_is_not_ok_and_has_no_markdown(client, server):
    page = client.fetch(server + "/challenge")
    assert not page.ok and page.status == "blocked" and page.kind == "challenge"
    assert page.markdown == ""


def test_require_raises_with_the_reason(client, server):
    assert client.fetch(server + "/ok").require().ok
    with pytest.raises(FetchFailedError) as info:
        client.fetch(server + "/challenge").require()
    assert "blocked (challenge)" in str(info.value) and info.value.fetched.kind == "challenge"


def test_fetch_many_keeps_order_and_reports_each(client, server):
    urls = [server + p for p in ("/ok", "/article", "/missing", "/ok", "/challenge")]
    pages = client.fetch_many(urls, workers=3)
    assert [p.url for p in pages] == urls
    assert [p.status for p in pages] == ["ok", "ok", "error", "ok", "blocked"]


def test_fetch_many_edge_cases(client):
    assert client.fetch_many([]) == []


def test_fetch_many_runs_sites_in_parallel_but_one_site_in_turn(local, server):
    # Atë never sends two requests to one site at once, so only different sites overlap.
    other = server.replace("127.0.0.1", "localhost")
    urls = [server + "/slow?a=1", other + "/slow?b=1", server + "/slow?a=2", other + "/slow?b=2"]
    started = time.monotonic()
    pages = local.fetch_many(urls, workers=4)
    took = time.monotonic() - started
    assert all(p.status in ("ok", "error") for p in pages)
    assert 2.8 < took < 5.0  # two 1.5 s requests in a row per site, the two sites overlapping


def test_fetch_many_never_raises(server):
    dead = AteClient("http://127.0.0.1:1", timeout=2)
    pages = dead.fetch_many(["https://a.com/", "https://b.com/"])
    assert [p.status for p in pages] == ["error", "error"]
    assert all(p.kind == "client" and "cannot reach" in p.result.reason for p in pages)


def test_unreachable_server_raises_a_clear_error():
    with pytest.raises(AteClientError, match="cannot reach"):
        AteClient("http://127.0.0.1:1", timeout=2).health()


def test_wrong_token_and_bad_call_are_client_errors(remote, server):
    wrong = AteClient(remote.base_url, token="nope")
    with pytest.raises(AteClientError) as info:
        wrong.fetch(server + "/ok")
    assert info.value.status == 401
    with pytest.raises(AteClientError) as bad:
        remote.fetch("ftp://example.com/")
    assert bad.value.status == 400 and "http" in str(bad.value)


def test_health_and_stats(remote, server):
    assert remote.health()["status"] == "ok"
    remote.fetch(server + "/ok")
    assert remote.stats()["cache"]["entries"] >= 1


def test_environment_defaults(monkeypatch):
    monkeypatch.setenv("ATE_URL", "http://10.1.2.3:9999/")
    monkeypatch.setenv("ATE_API_TOKEN", "from-env")
    client = AteClient()
    assert client.base_url == "http://10.1.2.3:9999" and client.token == "from-env"
    assert AteClient("http://x:1", token="").token == ""


def test_not_json_reply_is_a_client_error(server):
    # the plain test server answers every path with HTML, not JSON
    with pytest.raises(AteClientError):
        AteClient(server, timeout=5).health()


def test_ate_guard_refuses_private_targets_when_asked(server, tmp_path, ctl):
    config = Config(min_delay=0.0, respect_robots=False, cache_path=str(tmp_path / "g.db"))
    with Ate(config, DomainRules(), guard=True) as ate:
        page = ate.fetch(server + "/ok")
    assert page.kind == "private" and ctl.hits == []


def test_round_trip_through_dicts():
    result = FetchResult(
        url="u", status=FetchStatus.BLOCKED, tier="http", kind="denied", retry_after=5
    )
    again = FetchResult.from_dict({**result.to_dict(), "future_field": 1})
    assert again == result
    fetched = Fetched.from_dict(render(result))
    assert fetched.result.kind == "denied" and fetched.page is None
    assert Fetched.from_dict(fetched.to_dict()).to_dict() == fetched.to_dict()


# ---- ate batch ------------------------------------------------------------------


def test_read_url_list_skips_blanks_and_comments():
    text = "https://a.com/\n\n  # note\n  https://b.com/x  \n"
    assert read_url_list(text) == ["https://a.com/", "https://b.com/x"]


def test_batch_prints_json_lines_in_order(server, tmp_path, capsys):
    path = tmp_path / "urls.txt"
    path.write_text(f"# test\n{server}/ok\n{server}/article\n{server}/challenge\n")
    code = main(["batch", str(path), "--no-cache"])
    out, err = capsys.readouterr()
    rows = [json.loads(line) for line in out.splitlines()]
    assert code == 1  # one URL was blocked
    assert [r["status"] for r in rows] == ["ok", "ok", "blocked"]
    assert rows[2]["kind"] == "challenge" and rows[0]["page"]["markdown"]
    assert "3 URLs: 1 blocked, 2 ok" in err


def test_batch_exit_0_when_all_ok_and_max_chars(server, tmp_path, capsys):
    path = tmp_path / "urls.txt"
    path.write_text(f"{server}/article\n")
    assert main(["batch", str(path), "--no-cache", "--max-chars", "10"]) == 0
    row = json.loads(capsys.readouterr().out)
    assert len(row["page"]["markdown"]) <= 10 and row["markdown_truncated"] is True


def test_batch_reads_stdin(server, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(f"{server}/ok\n"))
    assert main(["batch", "-", "--no-cache"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "ok"


def test_batch_usage_errors(tmp_path, capsys):
    empty = tmp_path / "empty.txt"
    empty.write_text("# nothing\n\n")
    assert main(["batch", str(empty)]) == 2
    assert main(["batch", str(tmp_path / "missing.txt")]) == 2
    assert main(["batch", str(empty), "--workers", "99"]) == 2
    many = tmp_path / "many.txt"
    many.write_text("https://a.com/\n" * 1001)
    assert main(["batch", str(many)]) == 2
    assert "limit" in capsys.readouterr().err

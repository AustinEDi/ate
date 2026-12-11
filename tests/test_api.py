"""The HTTP API, over a real socket."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.parse
import urllib.request

import pytest

from ate import Cache, CachePolicy, Config, __version__
from ate.api import ApiServer, render
from ate.cli import main
from ate.domains import DomainRules
from ate.models import FetchResult, FetchStatus
from ate.stack import build_pair

FAST = Config(min_delay=0.0, respect_robots=False)


class Api:
    def __init__(self, base: str) -> None:
        self.base = base

    def call(self, method, path, body=None, token=None, raw_body=None, headers=None):
        data = (
            raw_body
            if raw_body is not None
            else (json.dumps(body).encode() if body is not None else None)
        )
        request = urllib.request.Request(self.base + path, data=data, method=method)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        for key, value in (headers or {}).items():
            request.add_header(key, value)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, json.loads(response.read()), response.headers
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read()), exc.headers

    def fetch(self, url, **kw):
        return self.call("GET", "/fetch?" + urllib.parse.urlencode({"url": url, **kw}))


def start(tmp_path, config=FAST, *, token="", guard=False, in_flight=32, cache=True):
    store = Cache(tmp_path / "api.db", CachePolicy()) if cache else None
    fetcher, refreshing = build_pair(config, DomainRules(), store, guard=guard)
    server = ApiServer(
        ("127.0.0.1", 0),
        fetcher,
        refreshing=refreshing,
        cache=store,
        token=token,
        max_in_flight=in_flight,
    )
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    return server, store


@pytest.fixture
def api(server, tmp_path):
    srv, store = start(tmp_path)
    yield Api(f"http://127.0.0.1:{srv.server_address[1]}")
    srv.shutdown()
    srv.server_close()
    store.close()


def test_health_and_version(api):
    code, data, _ = api.call("GET", "/health")
    assert code == 200 and data == {"status": "ok", "version": __version__}


def test_fetch_returns_markdown_and_result(api, server):
    code, data, _ = api.fetch(server + "/article")
    assert code == 200
    assert data["status"] == "ok" and data["tier"] == "http" and data["body"] == ""
    assert data["page"]["markdown"] and data["page"]["word_count"] > 0
    assert data["markdown_truncated"] is False


def test_post_fetch_with_raw(api, server):
    code, data, _ = api.call("POST", "/fetch", {"url": server + "/ok", "raw": True})
    assert code == 200 and data["body"] and data["page"] is None


def test_second_fetch_comes_from_cache_and_refresh_skips_it(api, server, ctl):
    api.fetch(server + "/ok")
    _, second, _ = api.fetch(server + "/ok")
    assert second["tier"] == "cache" and ctl.pages() == ["/ok"]
    _, third, _ = api.fetch(server + "/ok", refresh="1")
    assert third["tier"] == "http" and ctl.pages() == ["/ok", "/ok"]


def test_max_chars_truncates_markdown(api, server):
    _, data, _ = api.fetch(server + "/article", max_chars="20")
    assert len(data["page"]["markdown"]) <= 20 and data["markdown_truncated"] is True


def test_blocked_page_is_200_with_status_and_kind(api, server):
    code, data, _ = api.fetch(server + "/challenge")
    assert code == 200 and data["status"] == "blocked" and data["kind"] == "challenge"


def test_rate_limit_reports_retry_after(api, server):
    _, data, _ = api.fetch(server + "/limited")
    assert data["status"] == "blocked" and data["kind"] == "rate_limited"
    assert data["retry_after"] == 30


@pytest.mark.parametrize(
    "query",
    [
        "",
        "url=",
        "url=ftp://example.com/x",
        "url=file:///etc/passwd",
        "url=" + "http://a.com/" + "x" * 3000,
        "url=http://a.com/&raw=maybe",
        "url=http://a.com/&max_chars=-1",
        "url=http://a.com/&max_chars=abc",
    ],
)
def test_bad_fetch_requests_are_400(api, query):
    code, data, _ = api.call("GET", "/fetch?" + query)
    assert code == 400 and "error" in data


@pytest.mark.parametrize("body", [b"not json", b"[1,2]", b"null", b'{"url": 5}'])
def test_bad_json_bodies_are_400(api, body):
    code, data, _ = api.call("POST", "/fetch", raw_body=body)
    assert code == 400


def test_oversized_body_is_413(api):
    code, _, _ = api.call("POST", "/fetch", raw_body=b'{"url": "' + b"x" * 20000 + b'"}')
    assert code == 413


def test_unknown_path_and_wrong_method(api):
    assert api.call("GET", "/nope")[0] == 404
    assert api.call("POST", "/stats", {})[0] == 405
    assert api.call("DELETE", "/fetch")[0] == 405


def test_stats(api, server):
    api.fetch(server + "/ok")
    code, data, _ = api.call("GET", "/stats")
    assert code == 200 and data["cache"]["entries"] >= 1 and data["version"] == __version__


def test_stats_without_a_cache(server, tmp_path):
    srv, _ = start(tmp_path, cache=False)
    try:
        port = srv.server_address[1]
        code, data, _ = Api(f"http://127.0.0.1:{port}").call("GET", "/stats")
        assert code == 200 and data["cache"] is None
    finally:
        srv.shutdown()
        srv.server_close()


def test_token_is_required_when_set(server, tmp_path):
    srv, store = start(tmp_path, token="s3cret")
    api = Api(f"http://127.0.0.1:{srv.server_address[1]}")
    try:
        url = "/fetch?url=" + urllib.parse.quote(server + "/ok")
        assert api.call("GET", "/health")[0] == 200  # liveness stays open
        assert api.call("GET", url)[0] == 401
        assert api.call("GET", url, token="wrong")[0] == 401
        assert api.call("GET", "/stats")[0] == 401
        assert api.call("GET", url, headers={"Authorization": "Basic s3cret"})[0] == 401
        assert api.call("GET", url, token="s3cret")[0] == 200
    finally:
        srv.shutdown()
        srv.server_close()
        store.close()


def test_private_targets_are_refused_when_guarded(server, tmp_path, ctl):
    srv, store = start(tmp_path, guard=True)
    api = Api(f"http://127.0.0.1:{srv.server_address[1]}")
    try:
        code, data, _ = api.fetch(server + "/ok")  # the test server is on 127.0.0.1
        assert code == 200 and data["status"] == "blocked" and data["kind"] == "private"
        assert ctl.hits == []
    finally:
        srv.shutdown()
        srv.server_close()
        store.close()


def test_allow_private_switches_the_guard_off(server, tmp_path):
    config = Config(min_delay=0.0, respect_robots=False, allow_private=True)
    srv, store = start(tmp_path, config, guard=True)
    api = Api(f"http://127.0.0.1:{srv.server_address[1]}")
    try:
        assert api.fetch(server + "/ok")[1]["status"] == "ok"
    finally:
        srv.shutdown()
        srv.server_close()
        store.close()


def test_too_many_in_flight_is_503(server, tmp_path):
    srv, store = start(tmp_path, in_flight=1)
    api = Api(f"http://127.0.0.1:{srv.server_address[1]}")
    results: list[int] = []
    try:
        slow = threading.Thread(target=lambda: results.append(api.fetch(server + "/slow")[0]))
        slow.start()
        for _ in range(100):
            if not srv.slots.acquire(blocking=False):
                break
            srv.slots.release()
            threading.Event().wait(0.02)
        code, data, headers = api.fetch(server + "/ok")
        assert code == 503 and headers["Retry-After"] == "1"
        slow.join()
        assert results == [200]
    finally:
        srv.shutdown()
        srv.server_close()
        store.close()


def test_a_crashing_fetcher_gives_500_and_the_server_lives(tmp_path):
    class Boom:
        def fetch(self, url):
            raise RuntimeError("bug")

    srv = ApiServer(("127.0.0.1", 0), Boom())  # type: ignore[arg-type]
    threading.Thread(target=srv.serve_forever, args=(0.02,), daemon=True).start()
    api = Api(f"http://127.0.0.1:{srv.server_address[1]}")
    try:
        assert api.fetch("http://example.com/")[0] == 500
        assert api.call("GET", "/health")[0] == 200
    finally:
        srv.shutdown()
        srv.server_close()


def test_render_keeps_body_only_when_raw():
    result = FetchResult(
        url="u", status=FetchStatus.OK, tier="http", content_type="text/plain", body="hello world"
    )
    assert render(result)["body"] == "" and render(result)["page"]["markdown"] == "hello world"
    assert render(result, raw=True)["body"] == "hello world"


# ---- the serve command's guard rails ------------------------------------------------


def test_serve_refuses_a_public_bind_without_a_token(capsys):
    assert main(["serve", "--host", "0.0.0.0", "--port", "0"]) == 2
    assert "token" in capsys.readouterr().err


def test_serve_rejects_a_bad_port(capsys):
    assert main(["serve", "--port", "70000"]) == 2


def test_serve_reports_a_port_that_is_taken(tmp_path, capsys):
    import socket

    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        assert main(["serve", "--port", str(port)]) == 1
    assert "cannot listen" in capsys.readouterr().err


def test_guard_also_covers_pages_already_in_the_shared_cache(server, tmp_path, ctl):
    # a CLI run (no guard) caches a private page; a guarded API must still refuse it
    store = Cache(tmp_path / "api.db", CachePolicy())
    open_fetcher, _ = build_pair(FAST, DomainRules(), store, guard=False)
    assert open_fetcher.fetch(server + "/ok").status is FetchStatus.OK
    guarded, _ = build_pair(FAST, DomainRules(), store, guard=True)
    result = guarded.fetch(server + "/ok")
    store.close()
    assert result.status is FetchStatus.BLOCKED and result.kind == "private"

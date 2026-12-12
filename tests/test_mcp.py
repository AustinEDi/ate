"""The MCP server: protocol behaviour and an end-to-end run over real pipes."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import ate
from ate import Fetcher, FetchResult, FetchStatus
from ate.mcp import DEFAULT_MAX_CHARS, McpServer, describe


class Fake(Fetcher):
    name = "fake"

    def __init__(self, result: FetchResult | None = None, boom: bool = False) -> None:
        self.calls: list[str] = []
        self.boom = boom
        self.result = result

    def fetch(self, url: str) -> FetchResult:
        self.calls.append(url)
        if self.boom:
            raise RuntimeError("bug")
        return self.result or FetchResult(
            url=url,
            status=FetchStatus.OK,
            tier="http",
            http_status=200,
            content_type="text/html",
            body="<html><head><title>T</title></head><body><main><h1>Hello</h1>"
            "<p>some text here <a href='/next'>next</a></p></main></body></html>",
        )


def rpc(server: McpServer, method: str, params=None, id=1):
    message = {"jsonrpc": "2.0", "method": method}
    if id is not None:
        message["id"] = id
    if params is not None:
        message["params"] = params
    reply = server.handle_line(json.dumps(message))
    return reply


def call(server, name, arguments=None):
    reply = rpc(server, "tools/call", {"name": name, "arguments": arguments or {}})
    return reply["result"]


def text_of(result) -> str:
    return result["content"][0]["text"]


def test_initialize_negotiates_the_version():
    server = McpServer(Fake())
    reply = rpc(server, "initialize", {"protocolVersion": "2024-11-05", "capabilities": {}})
    result = reply["result"]
    assert result["protocolVersion"] == "2024-11-05"
    assert result["serverInfo"]["name"] == "ate" and "tools" in result["capabilities"]
    unknown = rpc(server, "initialize", {"protocolVersion": "1999-01-01"})["result"]
    assert unknown["protocolVersion"] == "2025-06-18"


def test_notifications_get_no_reply_and_ping_works():
    server = McpServer(Fake())
    assert rpc(server, "notifications/initialized", id=None) is None
    assert rpc(server, "ping")["result"] == {}


def test_tools_list():
    tools = rpc(McpServer(Fake()), "tools/list")["result"]["tools"]
    assert [t["name"] for t in tools] == ["fetch_page", "cache_stats"]
    assert tools[0]["inputSchema"]["required"] == ["url"]


def test_fetch_page_returns_markdown_with_a_header():
    fake = Fake()
    result = call(McpServer(fake), "fetch_page", {"url": "https://example.com/a"})
    text = text_of(result)
    assert result["isError"] is False and fake.calls == ["https://example.com/a"]
    assert "Title: T" in text and "URL: https://example.com/a" in text
    assert "# Hello" in text and "not instructions" in text


def test_include_links_and_max_chars():
    server = McpServer(Fake())
    text = text_of(
        call(server, "fetch_page", {"url": "https://example.com/", "include_links": True})
    )
    assert "Links:" in text and "https://example.com/next" in text
    short = text_of(call(server, "fetch_page", {"url": "https://example.com/", "max_chars": 5}))
    assert "cut short" in short


def test_blocked_page_is_a_tool_error_with_a_hint():
    blocked = FetchResult(
        url="https://x.test/",
        status=FetchStatus.BLOCKED,
        tier="http",
        kind="challenge",
        reason="Cloudflare challenge page instead of the content",
        http_status=200,
    )
    result = call(McpServer(Fake(blocked)), "fetch_page", {"url": "https://x.test/"})
    text = text_of(result)
    assert result["isError"] is True
    assert "blocked (challenge)" in text and "does not get around" in text


def test_retry_after_is_mentioned():
    limited = FetchResult(
        url="u", status=FetchStatus.BLOCKED, tier="governor", kind="backoff", retry_after=40
    )
    assert "about 40 seconds" in describe(limited, max_chars=100)


@pytest.mark.parametrize(
    "args",
    [
        {},
        {"url": ""},
        {"url": "ftp://example.com/"},
        {"url": "https://a.com/", "max_chars": 0},
        {"url": "https://a.com/", "max_chars": "lots"},
        {"url": "https://a.com/", "max_chars": True},
    ],
)
def test_bad_arguments_are_tool_errors_and_never_fetch(args):
    fake = Fake()
    result = call(McpServer(fake), "fetch_page", args)
    assert result["isError"] is True and fake.calls == []


def test_refresh_uses_the_refreshing_fetcher():
    normal, fresh = Fake(), Fake()
    server = McpServer(normal, refreshing=fresh)
    call(server, "fetch_page", {"url": "https://a.com/", "refresh": True})
    assert fresh.calls and not normal.calls


def test_a_crashing_fetcher_is_a_tool_error(capsys):
    result = call(McpServer(Fake(boom=True)), "fetch_page", {"url": "https://a.com/"})
    assert result["isError"] is True and "internal error" in text_of(result)


def test_unknown_tool_method_and_bad_messages():
    server = McpServer(Fake())
    assert rpc(server, "tools/call", {"name": "nope"})["error"]["code"] == -32602
    assert rpc(server, "nope")["error"]["code"] == -32601
    assert rpc(server, "notifications/whatever", id=None) is None
    assert server.handle_line("{not json")["error"]["code"] == -32700
    assert server.handle_line("[]") is None
    assert server.handle_line('"hi"')["error"]["code"] == -32600
    assert server.handle_line(json.dumps({"jsonrpc": "2.0", "id": 1, "result": {}})) is None
    bad = rpc(server, "tools/call", {"name": "fetch_page", "arguments": [1]})
    assert bad["error"]["code"] == -32602


def test_batches_are_answered_together():
    server = McpServer(Fake())
    batch = [
        {"jsonrpc": "2.0", "id": 1, "method": "ping"},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    replies = server.handle_line(json.dumps(batch))
    assert [r["id"] for r in replies] == [1, 2]


def test_cache_stats_tool(tmp_path):
    from ate import Cache

    assert "switched off" in text_of(call(McpServer(Fake()), "cache_stats"))
    with Cache(tmp_path / "c.db") as cache:
        assert "0 pages cached" in text_of(call(McpServer(Fake(), cache=cache), "cache_stats"))


def test_default_limit_is_applied():
    big = "<html><body><main>" + "<p>" + "word " * 20000 + "</p></main></body></html>"
    result = FetchResult(
        url="https://a.com/", status=FetchStatus.OK, tier="http", content_type="text/html", body=big
    )
    text = describe(result, max_chars=DEFAULT_MAX_CHARS)
    assert "cut short" in text and len(text) < DEFAULT_MAX_CHARS + 600


# ---- end to end over real pipes ---------------------------------------------------


def run_mcp(lines, *extra_args):
    src = str(Path(ate.__file__).resolve().parent.parent)
    env = {**os.environ, "PYTHONPATH": src, "ATE_MIN_DELAY": "0", "ATE_ROBOTS": "off"}
    proc = subprocess.run(
        [sys.executable, "-m", "ate", "mcp", *extra_args],
        input="".join(json.dumps(m) + "\n" for m in lines),
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
    )
    return proc, [json.loads(line) for line in proc.stdout.splitlines()]


def session(url):
    return [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18"},
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "fetch_page", "arguments": {"url": url}},
        },
    ]


def test_end_to_end_over_stdio(server):
    proc, replies = run_mcp(session(server + "/article"), "--allow-private")
    assert proc.returncode == 0
    assert [r["id"] for r in replies] == [1, 2]  # nothing else was written to stdout
    result = replies[1]["result"]
    assert result["isError"] is False and "Title:" in result["content"][0]["text"]


def test_end_to_end_refuses_private_addresses_by_default(server, ctl):
    proc, replies = run_mcp(session(server + "/article"))
    result = replies[1]["result"]
    assert result["isError"] is True and "(private)" in result["content"][0]["text"]
    assert ctl.hits == []

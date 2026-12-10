from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from ate import Config
from ate.cli import main
from ate.config import default_cache_path


@pytest.fixture(autouse=True)
def _no_proxy(monkeypatch):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")


def run(*argv: str, capsys) -> tuple[int, str, str]:
    code = main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


# -- configuration ---------------------------------------------------------------------


def test_cache_config_defaults():
    c = Config()
    assert c.cache_enabled and c.cache_ttl == 3600.0 and c.negative_ttl == 300.0
    assert c.cache_max_bytes == 50_000_000


def test_cache_config_from_env():
    c = Config.from_env(
        {
            "ATE_CACHE": "off",
            "ATE_CACHE_PATH": "/tmp/x.db",
            "ATE_CACHE_TTL": "60",
            "ATE_NEGATIVE_TTL": "5",
            "ATE_CACHE_MAX_MB": "2.5",
        }
    )
    assert c.cache_enabled is False
    assert c.cache_path == "/tmp/x.db" and str(c.cache_file) == "/tmp/x.db"
    assert (c.cache_ttl, c.negative_ttl, c.cache_max_bytes) == (60.0, 5.0, 2_500_000)


@pytest.mark.parametrize(
    "value,expected", [("on", True), ("TRUE", True), ("0", False), ("no", False)]
)
def test_cache_switch_values(value, expected):
    assert Config.from_env({"ATE_CACHE": value}).cache_enabled is expected


@pytest.mark.parametrize(
    "env",
    [
        {"ATE_CACHE": "maybe"},
        {"ATE_CACHE_TTL": "0"},
        {"ATE_CACHE_MAX_MB": "x"},
        {"ATE_NEGATIVE_TTL": "-1"},
    ],
)
def test_cache_config_rejects_bad_values(env):
    with pytest.raises(ValueError):
        Config.from_env(env)


def test_default_cache_path_follows_xdg(tmp_path):
    if os.name == "nt":
        pytest.skip("XDG_CACHE_HOME is not used on Windows")
    assert default_cache_path({"XDG_CACHE_HOME": str(tmp_path)}) == tmp_path / "ate" / "cache.db"


def test_default_cache_path_falls_back_to_home():
    path = default_cache_path({})
    assert path.name == "cache.db" and path.parent.name == "ate"


# -- fetch with the cache -----------------------------------------------------------------


def test_second_fetch_is_served_from_cache(server, capsys):
    _, _, err1 = run("fetch", server + "/article", capsys=capsys)
    code, out2, err2 = run("fetch", server + "/article", capsys=capsys)
    assert "tier=http" in err1
    assert code == 0 and "tier=cache" in err2
    assert out2.startswith("# Big Heading")


def test_cached_result_reports_origin_in_json(server, capsys):
    run("fetch", server + "/article", capsys=capsys)
    _, out, _ = run("fetch", server + "/article", "--json", capsys=capsys)
    data = json.loads(out)
    assert data["tier"] == "cache" and data["origin_tier"] == "http"
    assert data["page"]["title"] == "Story title"


def test_no_cache_neither_reads_nor_writes(server, capsys):
    run("fetch", server + "/article", "--no-cache", capsys=capsys)
    _, out, _ = run("cache", "stats", capsys=capsys)
    assert "entries: 0" in out
    _, _, err = run("fetch", server + "/article", "--no-cache", capsys=capsys)
    assert "tier=http" in err


def test_no_cache_ignores_an_existing_entry(server, capsys):
    run("fetch", server + "/article", capsys=capsys)
    _, _, err = run("fetch", server + "/article", "--no-cache", capsys=capsys)
    assert "tier=http" in err


def test_refresh_refetches_and_keeps_the_entry(server, capsys):
    run("fetch", server + "/article", capsys=capsys)
    _, _, err = run("fetch", server + "/article", "--refresh", capsys=capsys)
    assert "tier=http" in err
    _, _, err = run("fetch", server + "/article", capsys=capsys)
    assert "tier=cache" in err


def test_no_cache_and_refresh_conflict(server):
    with pytest.raises(SystemExit):
        main(["fetch", server + "/ok", "--no-cache", "--refresh"])


def test_env_switch_turns_the_cache_off(server, monkeypatch, capsys):
    monkeypatch.setenv("ATE_CACHE", "off")
    run("fetch", server + "/article", capsys=capsys)
    _, _, err = run("fetch", server + "/article", capsys=capsys)
    assert "tier=http" in err


def test_ttl_flag_expires_entries(server, monkeypatch, capsys):
    import time

    run("fetch", server + "/article", "--ttl", "0.05", capsys=capsys)
    time.sleep(0.2)
    _, _, err = run("fetch", server + "/article", capsys=capsys)
    assert "tier=http" in err


def test_errors_are_not_cached_through_the_cli(server, capsys):
    run("fetch", server + "/boom", capsys=capsys)
    _, _, err = run("fetch", server + "/boom", capsys=capsys)
    assert "tier=http" in err


def test_blocked_pages_are_remembered(server, capsys):
    run("fetch", server + "/forbidden", capsys=capsys)
    code, _, err = run("fetch", server + "/forbidden", capsys=capsys)
    assert code == 1 and "status=blocked tier=cache" in err


def test_unusable_cache_location_warns_and_still_fetches(server, tmp_path, monkeypatch, capsys):
    blocker = tmp_path / "afile"
    blocker.write_text("x")
    monkeypatch.setenv("ATE_CACHE_PATH", str(blocker / "sub" / "c.db"))
    code, out, err = run("fetch", server + "/article", capsys=capsys)
    assert code == 0 and out.startswith("# Big Heading")
    assert "cache disabled" in err and "tier=http" in err


def test_bad_cache_env_is_a_clean_error(server, monkeypatch, capsys):
    monkeypatch.setenv("ATE_CACHE_TTL", "soon")
    code, _, err = run("fetch", server + "/article", capsys=capsys)
    assert code == 2 and "ATE_CACHE_TTL" in err


# -- ate cache ---------------------------------------------------------------------------


def test_cache_stats_clear_and_purge(server, tmp_path, capsys):
    run("fetch", server + "/article", capsys=capsys)
    run("fetch", server + "/ok", capsys=capsys)
    code, out, _ = run("cache", "stats", capsys=capsys)
    assert code == 0
    # two pages, plus the site's robots.txt (a missing one is remembered briefly too)
    assert "entries: 3 (0 expired)" in out and "cache.db" in out and "MB" in out

    code, out, _ = run("cache", "purge", capsys=capsys)
    assert code == 0 and "removed 0 expired" in out

    code, out, _ = run("cache", "clear", capsys=capsys)
    assert code == 0 and "removed 3 entries" in out
    _, out, _ = run("cache", "stats", capsys=capsys)
    assert "entries: 0" in out


def test_cache_command_with_unusable_location_fails_cleanly(tmp_path, monkeypatch, capsys):
    blocker: Path = tmp_path / "afile"
    blocker.write_text("x")
    monkeypatch.setenv("ATE_CACHE_PATH", str(blocker / "sub" / "c.db"))
    code, _, err = run("cache", "stats", capsys=capsys)
    assert code == 1 and "cache disabled" in err


def test_cache_command_requires_a_known_action():
    with pytest.raises(SystemExit):
        main(["cache", "explode"])

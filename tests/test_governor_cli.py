from __future__ import annotations

import json

import pytest

from ate import Config
from ate.cli import main
from ate.config import default_domains_path


@pytest.fixture(autouse=True)
def _no_proxy(monkeypatch):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")


def run(*argv: str, capsys) -> tuple[int, str, str]:
    code = main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def write_rules(tmp_path, data) -> None:
    (tmp_path / "domains.json").write_text(json.dumps(data))


# -- configuration ---------------------------------------------------------------------


def test_governor_config_defaults():
    c = Config()
    assert c.min_delay == 1.0 and c.max_wait == 30.0 and c.max_concurrency == 4
    assert c.respect_robots is True and c.robots_agent == "Ate"


def test_governor_config_from_env():
    c = Config.from_env(
        {
            "ATE_MIN_DELAY": "2.5",
            "ATE_MAX_WAIT": "10",
            "ATE_MAX_CONCURRENCY": "2",
            "ATE_ROBOTS": "off",
            "ATE_DOMAINS_FILE": "/tmp/rules.json",
        }
    )
    assert (c.min_delay, c.max_wait, c.max_concurrency) == (2.5, 10.0, 2)
    assert c.respect_robots is False
    assert str(c.domains_path) == "/tmp/rules.json"


def test_a_zero_delay_is_allowed():
    assert Config.from_env({"ATE_MIN_DELAY": "0"}).min_delay == 0.0


@pytest.mark.parametrize(
    "env",
    [
        {"ATE_MIN_DELAY": "-1"},
        {"ATE_MIN_DELAY": "slow"},
        {"ATE_MAX_WAIT": "0"},
        {"ATE_MAX_CONCURRENCY": "0"},
        {"ATE_MAX_CONCURRENCY": "1.5"},
        {"ATE_ROBOTS": "sometimes"},
    ],
)
def test_governor_config_rejects_bad_values(env):
    with pytest.raises(ValueError):
        Config.from_env(env)


def test_default_domains_path_follows_xdg(tmp_path):
    path = default_domains_path({"XDG_CONFIG_HOME": str(tmp_path), "APPDATA": str(tmp_path)})
    assert path.name == "domains.json" and path.parent.name == "ate"


# -- fetching ---------------------------------------------------------------------------


def test_robots_txt_stops_a_fetch(server, ctl, capsys):
    ctl.set_robots("User-agent: *\nDisallow: /article\n")
    code, out, err = run("fetch", server + "/article", capsys=capsys)
    assert code == 1 and out == ""
    assert "status=blocked tier=governor" in err and "disallowed by robots.txt" in err
    assert ctl.pages() == []


def test_robots_can_be_switched_off(server, ctl, monkeypatch, capsys):
    ctl.set_robots("User-agent: *\nDisallow: /\n")
    monkeypatch.setenv("ATE_ROBOTS", "off")
    code, out, _ = run("fetch", server + "/article", capsys=capsys)
    assert code == 0 and out.startswith("# Big Heading")
    assert "/robots.txt" not in ctl.hits


def test_a_domain_rule_can_skip_robots_for_one_site(server, ctl, tmp_path, capsys):
    ctl.set_robots("User-agent: *\nDisallow: /\n")
    write_rules(tmp_path, {"127.0.0.1": {"robots": False}})
    code, out, _ = run("fetch", server + "/article", capsys=capsys)
    assert code == 0 and out.startswith("# Big Heading")


def test_a_blocked_domain_rule_refuses(server, ctl, tmp_path, capsys):
    write_rules(tmp_path, {"127.0.0.1": {"blocked": True}})
    code, _, err = run("fetch", server + "/article", capsys=capsys)
    assert code == 1 and "blocked by your domain rules" in err
    assert ctl.hits == []


def test_a_domain_cache_ttl_rule_applies(server, ctl, tmp_path, capsys):
    write_rules(tmp_path, {"127.0.0.1": {"cache_ttl": 0}})  # never cache this site
    run("fetch", server + "/article", capsys=capsys)
    _, _, err = run("fetch", server + "/article", capsys=capsys)
    assert "tier=http" in err
    assert ctl.pages() == ["/article", "/article"]


def test_robots_txt_is_remembered_between_runs(server, ctl, capsys):
    run("fetch", server + "/article", capsys=capsys)
    run("fetch", server + "/ok", capsys=capsys)
    assert ctl.hits.count("/robots.txt") == 1


def test_a_failing_robots_txt_refuses_for_now(server, ctl, capsys):
    ctl.set_robots("oops", status=500)
    code, _, err = run("fetch", server + "/article", capsys=capsys)
    assert code == 1 and "robots.txt unavailable (HTTP 500)" in err
    assert ctl.pages() == []


def test_refresh_still_respects_robots(server, ctl, capsys):
    run("fetch", server + "/article", capsys=capsys)
    ctl.set_robots("User-agent: *\nDisallow: /article\n")
    run("cache", "clear", capsys=capsys)
    code, _, err = run("fetch", server + "/article", "--refresh", capsys=capsys)
    assert code == 1 and "disallowed by robots.txt" in err


def test_a_broken_rules_file_is_a_clean_error(server, tmp_path, capsys):
    (tmp_path / "domains.json").write_text("{nope")
    code, _, err = run("fetch", server + "/article", capsys=capsys)
    assert code == 2 and "domains.json" in err and "not valid JSON" in err


def test_unknown_rule_settings_are_reported(server, tmp_path, capsys):
    write_rules(tmp_path, {"a.com": {"speed": 3}})
    code, _, err = run("fetch", server + "/article", capsys=capsys)
    assert code == 2 and "unknown setting 'speed'" in err


def test_json_output_shows_a_governor_refusal(server, ctl, capsys):
    ctl.set_robots("User-agent: *\nDisallow: /\n")
    code, out, _ = run("fetch", server + "/article", "--json", capsys=capsys)
    data = json.loads(out)
    assert code == 1
    assert data["status"] == "blocked" and data["tier"] == "governor" and data["page"] is None


# -- ate domains ---------------------------------------------------------------------------


def test_domains_command_without_a_file(capsys):
    code, out, _ = run("domains", capsys=capsys)
    assert code == 0 and "rules:   none" in out and "min_delay=1" in out


def test_domains_command_lists_rules_and_explains_a_url(tmp_path, capsys):
    write_rules(
        tmp_path,
        {"example.com": {"min_delay": 5, "cache_ttl": 600}, "bad.org": {"blocked": True}},
    )
    code, out, _ = run("domains", "https://news.example.com/x", capsys=capsys)
    assert code == 0
    assert "example.com: min_delay=5 cache_ttl=600" in out
    assert "bad.org: blocked=yes" in out
    assert "for https://news.example.com/x: min_delay=5 cache_ttl=600" in out


def test_domains_command_says_defaults_when_nothing_matches(tmp_path, capsys):
    write_rules(tmp_path, {"example.com": {"min_delay": 5}})
    _, out, _ = run("domains", "https://other.org/", capsys=capsys)
    assert "for https://other.org/: defaults" in out


def test_domains_command_reports_a_bad_file(tmp_path, capsys):
    (tmp_path / "domains.json").write_text("[]")
    code, _, err = run("domains", capsys=capsys)
    assert code == 2 and "expected an object" in err

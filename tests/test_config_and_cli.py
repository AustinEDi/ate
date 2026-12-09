from __future__ import annotations

import json

import pytest

from ate import Config
from ate.cli import main


@pytest.fixture(autouse=True)
def _no_proxy(monkeypatch):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")


def test_config_defaults():
    c = Config()
    assert c.timeout == 15.0 and c.max_bytes == 2_000_000


def test_config_from_env():
    c = Config.from_env({"ATE_TIMEOUT": "5", "ATE_MAX_BYTES": "1234", "ATE_USER_AGENT": " X/1 "})
    assert (c.timeout, c.max_bytes, c.user_agent) == (5.0, 1234, "X/1")


def test_config_from_empty_env_uses_defaults():
    assert Config.from_env({}) == Config()


@pytest.mark.parametrize(
    "env", [{"ATE_TIMEOUT": "abc"}, {"ATE_MAX_BYTES": "-1"}, {"ATE_TIMEOUT": "0"}]
)
def test_config_rejects_bad_values(env):
    with pytest.raises(ValueError):
        Config.from_env(env)


def test_cli_fetch_prints_body(server, capsys):
    code = main(["fetch", server + "/ok"])
    out = capsys.readouterr()
    assert code == 0
    assert "hello world" in out.out
    assert "status=ok" in out.err


def test_cli_fetch_json(server, capsys):
    code = main(["fetch", server + "/ok", "--json"])
    data = json.loads(capsys.readouterr().out)
    assert code == 0
    assert data["status"] == "ok" and data["tier"] == "http"


def test_cli_blocked_exit_code(server, capsys):
    code = main(["fetch", server + "/forbidden"])
    assert code == 1
    assert "status=blocked" in capsys.readouterr().err


def test_cli_options_override(server, capsys):
    code = main(["fetch", server + "/big", "--max-bytes", "100", "--json"])
    data = json.loads(capsys.readouterr().out)
    assert code == 0
    assert data["truncated"] is True and len(data["body"]) == 100


def test_cli_bad_env_is_clean_error(server, monkeypatch, capsys):
    monkeypatch.setenv("ATE_TIMEOUT", "nope")
    assert main(["fetch", server + "/ok"]) == 2
    assert "ATE_TIMEOUT" in capsys.readouterr().err


def test_cli_requires_command():
    with pytest.raises(SystemExit):
        main([])

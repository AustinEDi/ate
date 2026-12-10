from __future__ import annotations

import json

import pytest

from ate import DomainRule, DomainRules, load_rules, parse_rules


def rules(data: dict) -> DomainRules:
    return parse_rules(data)


def test_parse_valid_rules():
    r = rules(
        {
            "*": {"min_delay": 2},
            "example.com": {"min_delay": 5, "cache_ttl": 600, "robots": False},
            "private.org": {"blocked": True},
        }
    )
    assert len(r) == 3
    assert r.rules["example.com"] == DomainRule(min_delay=5.0, cache_ttl=600.0, robots=False)
    assert r.rules["private.org"].blocked is True


def test_rule_covers_subdomains():
    r = rules({"example.com": {"min_delay": 5}})
    assert r.for_url("https://example.com/a").min_delay == 5
    assert r.for_url("https://news.example.com/a").min_delay == 5
    assert r.for_url("https://deep.news.example.com/a").min_delay == 5
    assert r.for_url("https://notexample.com/a").min_delay is None


def test_nearest_domain_wins():
    r = rules({"example.com": {"min_delay": 5}, "news.example.com": {"min_delay": 1}})
    assert r.for_url("https://news.example.com/").min_delay == 1
    assert r.for_url("https://shop.example.com/").min_delay == 5


def test_rules_merge_field_by_field_with_star_last():
    r = rules({"*": {"min_delay": 2, "robots": True}, "example.com": {"cache_ttl": 60}})
    merged = r.for_url("https://example.com/")
    assert merged.min_delay == 2 and merged.cache_ttl == 60 and merged.robots is True
    assert merged.blocked is None


def test_explicit_false_overrides_a_parent_true():
    r = rules({"example.com": {"blocked": True}, "ok.example.com": {"blocked": False}})
    assert r.for_url("https://ok.example.com/").blocked is False
    assert r.for_url("https://other.example.com/").blocked is True


def test_no_match_gives_an_empty_rule():
    assert DomainRules().for_url("https://example.com/") == DomainRule()


def test_invalid_url_uses_only_the_star_rule():
    r = rules({"*": {"min_delay": 3}, "example.com": {"min_delay": 9}})
    assert r.for_url("not a url").min_delay == 3


def test_ip_addresses_have_no_parent_domains():
    r = rules({"0.1": {"blocked": True}, "127.0.0.1": {"min_delay": 4}})
    rule = r.for_url("http://127.0.0.1:8000/x")
    assert rule.min_delay == 4 and rule.blocked is None


def test_cache_ttls_skip_star_and_unset():
    r = rules({"*": {"cache_ttl": 10}, "a.com": {"cache_ttl": 0}, "b.com": {"min_delay": 1}})
    assert r.cache_ttls() == {"a.com": 0.0}


def test_names_are_normalised():
    r = rules({" Example.COM. ": {"min_delay": 1}})
    assert "example.com" in r.rules


@pytest.mark.parametrize(
    "data,fragment",
    [
        ([], "expected an object"),
        ("text", "expected an object"),
        ({"a.com": 5}, "must be an object"),
        ({"a.com": {"speed": 1}}, "unknown setting 'speed'"),
        ({"a.com": {"min_delay": "fast"}}, "min_delay"),
        ({"a.com": {"min_delay": -1}}, "min_delay"),
        ({"a.com": {"min_delay": True}}, "min_delay"),
        ({"a.com": {"cache_ttl": None}}, "cache_ttl"),
        ({"a.com": {"blocked": "yes"}}, "blocked"),
        ({"a.com": {"robots": 1}}, "robots"),
        ({"https://a.com": {}}, "not a domain name"),
        ({"a.com/x": {}}, "not a domain name"),
        ({"a b": {}}, "not a domain name"),
        ({"": {}}, "not a domain name"),
    ],
)
def test_invalid_rules_raise_with_a_clear_message(data, fragment):
    with pytest.raises(ValueError, match=fragment):
        parse_rules(data)


def test_load_rules_from_file(tmp_path):
    path = tmp_path / "domains.json"
    path.write_text(json.dumps({"example.com": {"min_delay": 7}}))
    assert load_rules(path).for_url("https://example.com/").min_delay == 7


def test_missing_file_means_no_rules(tmp_path):
    assert len(load_rules(tmp_path / "nope.json")) == 0


def test_invalid_json_names_the_file(tmp_path):
    path = tmp_path / "domains.json"
    path.write_text("{not json")
    with pytest.raises(ValueError, match=r"domains\.json: not valid JSON"):
        load_rules(path)


def test_error_messages_name_the_file(tmp_path):
    path = tmp_path / "domains.json"
    path.write_text(json.dumps({"a.com": {"speed": 1}}))
    with pytest.raises(ValueError, match=r"domains\.json: unknown setting"):
        load_rules(path)


def test_unreadable_path_raises_value_error(tmp_path):
    with pytest.raises(ValueError, match="cannot read"):
        load_rules(tmp_path)  # a directory

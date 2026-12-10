"""Per-domain rules, read from a small JSON file.

    {
      "*":           {"min_delay": 2},
      "example.com": {"min_delay": 5, "cache_ttl": 600},
      "private.org": {"blocked": true},
      "friendly.io": {"robots": false}
    }

A rule for a domain also covers its subdomains, the most specific rule wins field by
field, and "*" applies to everything else.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ate.urls import domain_chain, domain_of

ALLOWED_KEYS = ("min_delay", "cache_ttl", "blocked", "robots")


@dataclass(frozen=True)
class DomainRule:
    """What one domain asked for. None means "not set, use the default"."""

    #: Seconds between requests to this domain.
    min_delay: float | None = None
    #: Seconds a page from this domain stays cached; 0 means never cache.
    cache_ttl: float | None = None
    #: Refuse every request to this domain.
    blocked: bool | None = None
    #: False skips the robots.txt check for this domain.
    robots: bool | None = None


class DomainRules:
    def __init__(self, rules: Mapping[str, DomainRule] | None = None) -> None:
        self.rules: dict[str, DomainRule] = dict(rules or {})

    def __len__(self) -> int:
        return len(self.rules)

    def for_url(self, url: str) -> DomainRule:
        """The merged rule for a URL: nearest domain first, then "*"."""
        host = domain_of(url)
        chain = [*domain_chain(host), "*"] if host else ["*"]
        merged: dict[str, Any] = {}
        for name in chain:
            rule = self.rules.get(name)
            if rule is None:
                continue
            for key in ALLOWED_KEYS:
                value = getattr(rule, key)
                if value is not None and key not in merged:
                    merged[key] = value
        return DomainRule(**merged)

    def cache_ttls(self) -> dict[str, float]:
        """Domain to cache lifetime, for CachePolicy. "*" is left out (it is the default)."""
        return {
            name: rule.cache_ttl
            for name, rule in self.rules.items()
            if rule.cache_ttl is not None and name != "*"
        }


def load_rules(path: str | Path) -> DomainRules:
    """Rules from a JSON file. A missing file means no rules; a bad one raises ValueError."""
    file = Path(path)
    try:
        text = file.read_text(encoding="utf-8")
    except FileNotFoundError:
        return DomainRules()
    except OSError as exc:
        raise ValueError(f"cannot read {file}: {exc}") from exc
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{file}: not valid JSON ({exc})") from exc
    return parse_rules(data, source=str(file))


def parse_rules(data: object, source: str = "domain rules") -> DomainRules:
    if not isinstance(data, dict):
        raise ValueError(f"{source}: expected an object of domain -> rule")
    rules: dict[str, DomainRule] = {}
    for raw_name, raw_rule in data.items():
        name = _clean_name(raw_name, source)
        if not isinstance(raw_rule, dict):
            raise ValueError(f"{source}: the rule for {name!r} must be an object")
        unknown = sorted(set(raw_rule) - set(ALLOWED_KEYS))
        if unknown:
            allowed = ", ".join(ALLOWED_KEYS)
            raise ValueError(f"{source}: unknown setting {unknown[0]!r} for {name!r} ({allowed})")
        rules[name] = DomainRule(
            min_delay=_number(raw_rule, "min_delay", name, source),
            cache_ttl=_number(raw_rule, "cache_ttl", name, source),
            blocked=_flag(raw_rule, "blocked", name, source),
            robots=_flag(raw_rule, "robots", name, source),
        )
    return DomainRules(rules)


def _clean_name(raw: str, source: str) -> str:
    name = str(raw).strip().lower().strip(".")
    if not name or "/" in name or ":" in name or " " in name:
        raise ValueError(f"{source}: {raw!r} is not a domain name (use something like example.com)")
    return name


def _number(rule: dict[str, Any], key: str, name: str, source: str) -> float | None:
    if key not in rule:
        return None
    value = rule[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ValueError(f"{source}: {key} for {name!r} must be a number, 0 or more")
    return float(value)


def _flag(rule: dict[str, Any], key: str, name: str, source: str) -> bool | None:
    if key not in rule:
        return None
    if not isinstance(rule[key], bool):
        raise ValueError(f"{source}: {key} for {name!r} must be true or false")
    return rule[key]

"""Runtime configuration, with optional environment overrides."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_USER_AGENT = "Mozilla/5.0 (compatible; Ate/0.1)"

_TRUE = frozenset({"1", "on", "true", "yes", "enabled"})
_FALSE = frozenset({"0", "off", "false", "no", "disabled"})


def default_cache_path(environ: Mapping[str, str] | None = None) -> Path:
    """Where the cache database lives unless ATE_CACHE_PATH says otherwise."""
    env = os.environ if environ is None else environ
    if os.name == "nt":
        base = Path(env.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(env.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "ate" / "cache.db"


def default_domains_path(environ: Mapping[str, str] | None = None) -> Path:
    """Where the per-domain rules file lives unless ATE_DOMAINS_FILE says otherwise."""
    env = os.environ if environ is None else environ
    if os.name == "nt":
        base = Path(env.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    else:
        base = Path(env.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "ate" / "domains.json"


@dataclass(frozen=True)
class Config:
    user_agent: str = DEFAULT_USER_AGENT
    timeout: float = 15.0
    max_bytes: int = 2_000_000
    accept_language: str = "en-US,en;q=0.9"
    cache_enabled: bool = True
    #: Empty means the default location (see default_cache_path).
    cache_path: str = ""
    #: Seconds a successful page stays fresh.
    cache_ttl: float = 3600.0
    #: Seconds a blocked, empty or missing result is remembered, so we do not hammer a site.
    negative_ttl: float = 300.0
    #: Upper limit for the cache file; least recently used pages are evicted beyond it.
    cache_max_bytes: int = 50_000_000
    #: Seconds between two requests to the same site (a little random jitter is added).
    min_delay: float = 1.0
    #: Longest Atë will wait or queue for one site before answering "blocked, retry later".
    max_wait: float = 30.0
    #: Requests in flight at once across all sites.
    max_concurrency: int = 4
    respect_robots: bool = True
    #: Look inside "ok" pages for challenge, captcha, login and empty-shell pages.
    detect_blocks: bool = True
    #: `ate serve` refuses loopback, private and link-local targets unless this is on.
    allow_private: bool = False
    #: Bearer token the API requires. Empty means no authentication (loopback only).
    api_token: str = field(default="", repr=False)
    #: The name Atë uses to find its rules in robots.txt.
    robots_agent: str = "Ate"
    #: Empty means the default location (see default_domains_path).
    domains_file: str = ""

    @property
    def cache_file(self) -> Path:
        return Path(self.cache_path).expanduser() if self.cache_path else default_cache_path()

    @property
    def domains_path(self) -> Path:
        path = self.domains_file
        return Path(path).expanduser() if path else default_domains_path()

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Config:
        """Build a Config from ATE_* environment variables.

        ATE_USER_AGENT, ATE_TIMEOUT, ATE_MAX_BYTES, ATE_CACHE (on/off), ATE_CACHE_PATH,
        ATE_CACHE_TTL, ATE_NEGATIVE_TTL (seconds), ATE_CACHE_MAX_MB, ATE_MIN_DELAY,
        ATE_MAX_WAIT (seconds), ATE_MAX_CONCURRENCY, ATE_ROBOTS (on/off), ATE_DETECT (on/off),
        ATE_ALLOW_PRIVATE (on/off), ATE_API_TOKEN, ATE_DOMAINS_FILE.
        """
        env = os.environ if environ is None else environ
        values: dict[str, object] = {}

        user_agent = env.get("ATE_USER_AGENT", "").strip()
        if user_agent:
            values["user_agent"] = user_agent

        timeout = env.get("ATE_TIMEOUT", "").strip()
        if timeout:
            values["timeout"] = _positive(float, "ATE_TIMEOUT", timeout)

        max_bytes = env.get("ATE_MAX_BYTES", "").strip()
        if max_bytes:
            values["max_bytes"] = _positive(int, "ATE_MAX_BYTES", max_bytes)

        cache_on = _switch(env, "ATE_CACHE")
        if cache_on is not None:
            values["cache_enabled"] = cache_on

        cache_path = env.get("ATE_CACHE_PATH", "").strip()
        if cache_path:
            values["cache_path"] = cache_path

        ttl = env.get("ATE_CACHE_TTL", "").strip()
        if ttl:
            values["cache_ttl"] = _positive(float, "ATE_CACHE_TTL", ttl)

        negative = env.get("ATE_NEGATIVE_TTL", "").strip()
        if negative:
            values["negative_ttl"] = _positive(float, "ATE_NEGATIVE_TTL", negative)

        max_mb = env.get("ATE_CACHE_MAX_MB", "").strip()
        if max_mb:
            values["cache_max_bytes"] = int(_positive(float, "ATE_CACHE_MAX_MB", max_mb) * 1e6)

        delay = env.get("ATE_MIN_DELAY", "").strip()
        if delay:
            values["min_delay"] = _non_negative(float, "ATE_MIN_DELAY", delay)

        max_wait = env.get("ATE_MAX_WAIT", "").strip()
        if max_wait:
            values["max_wait"] = _positive(float, "ATE_MAX_WAIT", max_wait)

        concurrency = env.get("ATE_MAX_CONCURRENCY", "").strip()
        if concurrency:
            values["max_concurrency"] = _positive(int, "ATE_MAX_CONCURRENCY", concurrency)

        robots_on = _switch(env, "ATE_ROBOTS")
        if robots_on is not None:
            values["respect_robots"] = robots_on

        detect_on = _switch(env, "ATE_DETECT")
        if detect_on is not None:
            values["detect_blocks"] = detect_on

        private_ok = _switch(env, "ATE_ALLOW_PRIVATE")
        if private_ok is not None:
            values["allow_private"] = private_ok

        token = env.get("ATE_API_TOKEN", "").strip()
        if token:
            values["api_token"] = token

        domains_file = env.get("ATE_DOMAINS_FILE", "").strip()
        if domains_file:
            values["domains_file"] = domains_file

        return cls(**values)  # type: ignore[arg-type]


def _switch(env: Mapping[str, str], name: str) -> bool | None:
    raw = env.get(name, "").strip().lower()
    if not raw:
        return None
    if raw in _TRUE:
        return True
    if raw in _FALSE:
        return False
    raise ValueError(f"{name} must be on or off, got {raw!r}")


def _number(cast: type, name: str, raw: str):
    try:
        return cast(raw)
    except ValueError:
        raise ValueError(f"{name} must be a number, got {raw!r}") from None


def _positive(cast: type, name: str, raw: str):
    value = _number(cast, name, raw)
    if value <= 0:
        raise ValueError(f"{name} must be greater than zero, got {raw!r}")
    return value


def _non_negative(cast: type, name: str, raw: str):
    value = _number(cast, name, raw)
    if value < 0:
        raise ValueError(f"{name} must not be negative, got {raw!r}")
    return value

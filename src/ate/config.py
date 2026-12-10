"""Runtime configuration, with optional environment overrides."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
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
    #: Seconds a blocked or empty result is remembered, so we do not hammer a site.
    negative_ttl: float = 300.0
    #: Upper limit for the cache file; least recently used pages are evicted beyond it.
    cache_max_bytes: int = 50_000_000

    @property
    def cache_file(self) -> Path:
        return Path(self.cache_path).expanduser() if self.cache_path else default_cache_path()

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Config:
        """Build a Config from ATE_* environment variables.

        ATE_USER_AGENT, ATE_TIMEOUT, ATE_MAX_BYTES, ATE_CACHE (on/off), ATE_CACHE_PATH,
        ATE_CACHE_TTL, ATE_NEGATIVE_TTL (seconds) and ATE_CACHE_MAX_MB.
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

        switch = env.get("ATE_CACHE", "").strip().lower()
        if switch in _TRUE:
            values["cache_enabled"] = True
        elif switch in _FALSE:
            values["cache_enabled"] = False
        elif switch:
            raise ValueError(f"ATE_CACHE must be on or off, got {switch!r}")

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

        return cls(**values)  # type: ignore[arg-type]


def _positive(cast: type, name: str, raw: str):
    try:
        value = cast(raw)
    except ValueError:
        raise ValueError(f"{name} must be a number, got {raw!r}") from None
    if value <= 0:
        raise ValueError(f"{name} must be greater than zero, got {raw!r}")
    return value

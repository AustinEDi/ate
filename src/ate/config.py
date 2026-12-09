"""Runtime configuration, with optional environment overrides."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass

DEFAULT_USER_AGENT = "Mozilla/5.0 (compatible; Ate/0.1)"


@dataclass(frozen=True)
class Config:
    user_agent: str = DEFAULT_USER_AGENT
    timeout: float = 15.0
    max_bytes: int = 2_000_000
    accept_language: str = "en-US,en;q=0.9"

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Config:
        """Build a Config from ATE_USER_AGENT, ATE_TIMEOUT and ATE_MAX_BYTES."""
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

        return cls(**values)  # type: ignore[arg-type]


def _positive(cast: type, name: str, raw: str):
    try:
        value = cast(raw)
    except ValueError:
        raise ValueError(f"{name} must be a number, got {raw!r}") from None
    if value <= 0:
        raise ValueError(f"{name} must be greater than zero, got {raw!r}")
    return value

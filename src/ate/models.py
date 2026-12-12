"""Result model shared by every fetcher and, later, the API layer."""

from __future__ import annotations

import enum
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime, timezone
from typing import Any


class FetchStatus(str, enum.Enum):
    """Outcome of a fetch, as seen by the caller."""

    OK = "ok"
    BLOCKED = "blocked"
    EMPTY = "empty"
    ERROR = "error"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@dataclass
class FetchResult:
    """What a fetcher hands back. Fetchers never raise for network or HTTP problems."""

    url: str
    status: FetchStatus
    tier: str
    reason: str = ""
    final_url: str = ""
    http_status: int | None = None
    content_type: str = ""
    body: str = ""
    truncated: bool = False
    fetched_at: str = field(default_factory=utc_now_iso)
    elapsed_ms: int = 0
    #: When tier is "cache", the tier that originally fetched the page (e.g. "http").
    origin_tier: str = ""
    #: Seconds the site asked us to wait (Retry-After), or how long we are backing off.
    retry_after: int | None = None
    #: A short machine-readable reason for a status other than ok, for example
    #: "challenge", "captcha", "denied", "login", "javascript", "empty", "rate_limited",
    #: "forbidden", "robots", "rules" or "backoff". Empty when there is nothing to add.
    kind: str = ""

    @property
    def ok(self) -> bool:
        return self.status is FetchStatus.OK

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["status"] = self.status.value
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FetchResult:
        """The inverse of to_dict. Unknown keys are ignored, so newer servers still work."""
        known = {f.name for f in fields(cls)}
        values = {k: v for k, v in data.items() if k in known}
        values["status"] = FetchStatus(values.get("status", "error"))
        values.setdefault("url", "")
        values.setdefault("tier", "")
        return cls(**values)

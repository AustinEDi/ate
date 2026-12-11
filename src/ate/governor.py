"""Per-domain pacing: what keeps Atë polite when many requests arrive at once.

For each site: one request at a time, a pause between requests (with a little random
jitter), and a growing back-off when the site pushes back (blocked, 429, 503). Across all
sites at most `max_concurrency` requests run together. Nothing here waits longer than
`max_wait`: past that the caller gets a "blocked, retry in N s" answer instead of a hang.
"""

from __future__ import annotations

import math
import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from ate.config import Config
from ate.models import FetchResult, FetchStatus

THROTTLE_STATUSES = frozenset({429, 503})
#: A login wall is not the site pushing back, so it does not slow us down.
NO_BACKOFF_KINDS = frozenset({"login"})
#: A site may ask for a long pause with Retry-After; we honour it up to this many seconds.
RETRY_AFTER_CAP = 3600.0
TIER = "governor"


@dataclass(frozen=True)
class DomainStatus:
    """A snapshot, for tests and diagnostics."""

    wait_seconds: float
    failures: int


class _Domain:
    __slots__ = ("failures", "lock", "next_allowed")

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.next_allowed = 0.0
        self.failures = 0


class Governor:
    def __init__(
        self,
        *,
        min_delay: float = 1.0,
        jitter: float = 0.5,
        max_wait: float = 30.0,
        max_concurrency: int = 4,
        backoff_base: float = 5.0,
        backoff_cap: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        rand: Callable[[], float] = random.random,
    ) -> None:
        self.min_delay = min_delay
        self.jitter = jitter
        self.max_wait = max_wait
        self.backoff_base = backoff_base
        self.backoff_cap = backoff_cap
        self._clock = clock
        self._sleep = sleep
        self._rand = rand
        self._slots = threading.BoundedSemaphore(max(1, max_concurrency))
        self._domains: dict[str, _Domain] = {}
        self._guard = threading.Lock()

    @classmethod
    def from_config(cls, config: Config) -> Governor:
        return cls(
            min_delay=config.min_delay,
            max_wait=config.max_wait,
            max_concurrency=config.max_concurrency,
        )

    def run(
        self,
        url: str,
        domain: str,
        call: Callable[[], FetchResult],
        *,
        min_delay: float | None = None,
    ) -> FetchResult:
        """Run call() when this domain is due; otherwise wait, or refuse if that is too long."""
        state = self._domain(domain)
        if not state.lock.acquire(timeout=self.max_wait):
            reason = f"too many requests queued for {domain}, try again later"
            return self._refusal(url, reason, "busy")
        try:
            wait = state.next_allowed - self._clock()
            if wait > self.max_wait:
                seconds = math.ceil(wait)
                reason = f"backing off {domain}, retry in {seconds}s"
                return self._refusal(url, reason, "backoff", seconds)
            if wait > 0:
                self._sleep(wait)
            with self._slots:
                result = call()
            state.next_allowed = self._clock() + self._delay_after(state, result, min_delay)
            return result
        finally:
            state.lock.release()

    def status(self, domain: str) -> DomainStatus:
        state = self._domain(domain)
        return DomainStatus(max(0.0, state.next_allowed - self._clock()), state.failures)

    def _domain(self, name: str) -> _Domain:
        with self._guard:
            return self._domains.setdefault(name, _Domain())

    def _delay_after(self, state: _Domain, result: FetchResult, min_delay: float | None) -> float:
        base = self.min_delay if min_delay is None else min_delay
        normal = base * (1 + self.jitter * self._rand())
        refused = result.status is FetchStatus.BLOCKED and result.kind not in NO_BACKOFF_KINDS
        pushed_back = refused or result.http_status in THROTTLE_STATUSES
        if not pushed_back:
            state.failures = 0
            return normal
        state.failures += 1
        if result.retry_after is not None:
            backoff = min(float(result.retry_after), RETRY_AFTER_CAP)
        else:
            backoff = min(self.backoff_cap, self.backoff_base * 2 ** (state.failures - 1))
        return max(normal, backoff)

    @staticmethod
    def _refusal(url: str, reason: str, kind: str, retry_after: int | None = None) -> FetchResult:
        return FetchResult(
            url=url,
            status=FetchStatus.BLOCKED,
            tier=TIER,
            reason=reason,
            kind=kind,
            retry_after=retry_after,
        )

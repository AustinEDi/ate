"""Looks inside successful pages and downgrades block pages and empty shells."""

from __future__ import annotations

import dataclasses

from ate.detect import classify
from ate.fetchers.base import Fetcher
from ate.models import FetchResult


class CheckedFetcher(Fetcher):
    """Runs `classify` on what the inner fetcher returns.

    A page that is really a challenge, captcha, access-denied or login page comes back as
    "blocked", an empty or JavaScript-only page as "empty". The body is kept so callers can look.
    """

    name = "checked"

    def __init__(self, inner: Fetcher) -> None:
        self._inner = inner

    def fetch(self, url: str) -> FetchResult:
        result = self._inner.fetch(url)
        verdict = classify(result)
        if verdict is None:
            return result
        return dataclasses.replace(
            result, status=verdict.status, kind=verdict.kind, reason=verdict.reason
        )

"""The shared fetcher interface."""

from __future__ import annotations

from abc import ABC, abstractmethod

from ate.models import FetchResult


class Fetcher(ABC):
    """Give it a URL, get back a FetchResult.

    Contract: network and HTTP problems are reported through the result's
    status and reason, never raised. The rest of Atë (cache, governor, API)
    treats every fetcher the same, so a browser fetcher can be added later
    without touching them.
    """

    #: Short tier name reported in results, e.g. "http" or "browser".
    name: str = "base"

    @abstractmethod
    def fetch(self, url: str) -> FetchResult:
        """Fetch one URL."""

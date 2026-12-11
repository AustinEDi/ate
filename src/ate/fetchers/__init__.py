"""Fetchers: every way Atë can retrieve a page, behind one interface."""

from ate.fetchers.base import Fetcher
from ate.fetchers.cached import CachedFetcher
from ate.fetchers.checked import CheckedFetcher
from ate.fetchers.governed import GovernedFetcher
from ate.fetchers.http import HttpFetcher

__all__ = ["CachedFetcher", "CheckedFetcher", "Fetcher", "GovernedFetcher", "HttpFetcher"]

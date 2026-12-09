"""Fetchers: every way Atë can retrieve a page, behind one interface."""

from ate.fetchers.base import Fetcher
from ate.fetchers.http import HttpFetcher

__all__ = ["Fetcher", "HttpFetcher"]

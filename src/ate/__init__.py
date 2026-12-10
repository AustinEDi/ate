"""Atë: a polite page-fetching service for AI and local LLMs."""

from ate.cache import Cache, CacheError, CachePolicy, CacheStats
from ate.config import Config
from ate.extract import Link, Page, extract, extract_result
from ate.fetchers import CachedFetcher, Fetcher, HttpFetcher
from ate.models import FetchResult, FetchStatus
from ate.urls import domain_of, normalize_url

__version__ = "0.3.0"

__all__ = [
    "Cache",
    "CacheError",
    "CachePolicy",
    "CacheStats",
    "CachedFetcher",
    "Config",
    "FetchResult",
    "FetchStatus",
    "Fetcher",
    "HttpFetcher",
    "Link",
    "Page",
    "__version__",
    "domain_of",
    "extract",
    "extract_result",
    "normalize_url",
]

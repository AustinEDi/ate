"""Atë: a polite page-fetching service for AI and local LLMs."""

from ate.config import Config
from ate.extract import Link, Page, extract, extract_result
from ate.fetchers import Fetcher, HttpFetcher
from ate.models import FetchResult, FetchStatus

__version__ = "0.2.0"

__all__ = [
    "Config",
    "FetchResult",
    "FetchStatus",
    "Fetcher",
    "HttpFetcher",
    "Link",
    "Page",
    "__version__",
    "extract",
    "extract_result",
]

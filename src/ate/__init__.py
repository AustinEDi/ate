"""Atë: a polite page-fetching service for AI and local LLMs."""

from ate.config import Config
from ate.fetchers import Fetcher, HttpFetcher
from ate.models import FetchResult, FetchStatus

__version__ = "0.1.0"

__all__ = [
    "Config",
    "FetchResult",
    "FetchStatus",
    "Fetcher",
    "HttpFetcher",
    "__version__",
]

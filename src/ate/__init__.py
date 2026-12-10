"""Atë: a polite page-fetching service for AI and local LLMs."""

from ate.cache import Cache, CacheError, CachePolicy, CacheStats
from ate.config import Config
from ate.domains import DomainRule, DomainRules, load_rules, parse_rules
from ate.extract import Link, Page, extract, extract_result
from ate.fetchers import CachedFetcher, Fetcher, GovernedFetcher, HttpFetcher
from ate.governor import Governor
from ate.models import FetchResult, FetchStatus
from ate.robots import RobotsChecker, RobotsDecision
from ate.urls import domain_of, normalize_url

__version__ = "0.4.0"

__all__ = [
    "Cache",
    "CacheError",
    "CachePolicy",
    "CacheStats",
    "CachedFetcher",
    "Config",
    "DomainRule",
    "DomainRules",
    "FetchResult",
    "FetchStatus",
    "Fetcher",
    "GovernedFetcher",
    "Governor",
    "HttpFetcher",
    "Link",
    "Page",
    "RobotsChecker",
    "RobotsDecision",
    "__version__",
    "domain_of",
    "extract",
    "extract_result",
    "load_rules",
    "normalize_url",
    "parse_rules",
]

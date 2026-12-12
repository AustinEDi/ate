"""Atë: a polite page-fetching service for AI and local LLMs."""

from ate._version import __version__
from ate.cache import Cache, CacheError, CachePolicy, CacheStats
from ate.client import Ate, AteClient, AteClientError, Fetched, FetchFailedError
from ate.config import Config
from ate.detect import Verdict, classify
from ate.domains import DomainRule, DomainRules, load_rules, parse_rules
from ate.extract import Link, Page, extract, extract_result
from ate.fetchers import CachedFetcher, CheckedFetcher, Fetcher, GovernedFetcher, HttpFetcher
from ate.governor import Governor
from ate.models import FetchResult, FetchStatus
from ate.robots import RobotsChecker, RobotsDecision
from ate.urls import domain_of, normalize_url

__all__ = [
    "Ate",
    "AteClient",
    "AteClientError",
    "FetchFailedError",
    "Fetched",
    "Cache",
    "CacheError",
    "CachePolicy",
    "CacheStats",
    "CachedFetcher",
    "CheckedFetcher",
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
    "Verdict",
    "RobotsChecker",
    "RobotsDecision",
    "__version__",
    "classify",
    "domain_of",
    "extract",
    "extract_result",
    "load_rules",
    "normalize_url",
    "parse_rules",
]

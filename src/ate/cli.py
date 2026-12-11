"""Command line interface: `ate fetch`, `ate cache stats|clear|purge`, `ate domains`."""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import json
import sys
from collections.abc import Sequence

from ate import __version__
from ate.cache import Cache, CacheError, CachePolicy
from ate.config import Config
from ate.domains import DomainRule, DomainRules, load_rules
from ate.extract import extract_result
from ate.fetchers import CachedFetcher, CheckedFetcher, Fetcher, GovernedFetcher, HttpFetcher
from ate.governor import Governor
from ate.robots import RobotsChecker


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ate", description="Atë page fetcher.")
    parser.add_argument("--version", action="version", version=f"ate {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    fetch = commands.add_parser("fetch", help="fetch one page and print it as markdown")
    fetch.add_argument("url")
    fetch.add_argument("--raw", action="store_true", help="print the raw body, skip extraction")
    fetch.add_argument("--json", action="store_true", help="print the full result as JSON")
    fetch.add_argument("--timeout", type=float, help="seconds before giving up")
    fetch.add_argument("--max-bytes", type=int, help="largest body to keep")
    fetch.add_argument("--user-agent", help="override the User-Agent header")
    fresh = fetch.add_mutually_exclusive_group()
    fresh.add_argument("--no-cache", action="store_true", help="do not read or write the cache")
    fresh.add_argument(
        "--refresh", action="store_true", help="skip the cached copy and store the new one"
    )
    fetch.add_argument(
        "--no-detect", action="store_true", help="do not look for block pages and empty shells"
    )
    fetch.add_argument("--ttl", type=float, help="seconds a fresh page stays cached")

    cache = commands.add_parser("cache", help="inspect or empty the cache")
    cache.add_argument("action", choices=["stats", "clear", "purge"])

    domains = commands.add_parser("domains", help="show the per-domain rules in effect")
    domains.add_argument("url", nargs="?", help="show the rule that applies to this URL")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    _utf8_streams()
    args = build_parser().parse_args(argv)
    if args.command == "fetch":
        return _cmd_fetch(args)
    if args.command == "cache":
        return _cmd_cache(args)
    if args.command == "domains":
        return _cmd_domains(args)
    return 2  # pragma: no cover - argparse enforces a known command


def _load_config(overrides: dict[str, object]) -> Config | None:
    try:
        config = Config.from_env()
        return dataclasses.replace(config, **{k: v for k, v in overrides.items() if v})
    except ValueError as exc:
        print(f"ate: {exc}", file=sys.stderr)
        return None


def _load_rules(config: Config) -> DomainRules | None:
    try:
        return load_rules(config.domains_path)
    except ValueError as exc:
        print(f"ate: {exc}", file=sys.stderr)
        return None


def _open_cache(config: Config, rules: DomainRules | None = None) -> Cache | None:
    ttls = rules.cache_ttls() if rules is not None else None
    try:
        return Cache(config.cache_file, CachePolicy.from_config(config, ttls))
    except CacheError as exc:
        print(f"ate: cache disabled ({exc})", file=sys.stderr)
        return None


def _build_fetcher(
    config: Config, rules: DomainRules, cache: Cache | None, *, refresh: bool
) -> Fetcher:
    """cache -> governor (rules, robots.txt, pacing) -> block detection -> HTTP."""
    http = HttpFetcher(config)
    robots = None
    if config.respect_robots:
        # robots.txt goes through the cache too, so it is not re-downloaded on every run
        source: Fetcher = CachedFetcher(http, cache) if cache is not None else http
        robots = RobotsChecker(source, agent=config.robots_agent)
    inner: Fetcher = CheckedFetcher(http) if config.detect_blocks else http
    fetcher: Fetcher = GovernedFetcher(inner, Governor.from_config(config), rules, robots)
    if cache is not None:
        fetcher = CachedFetcher(fetcher, cache, refresh=refresh)
    return fetcher


def _cmd_fetch(args: argparse.Namespace) -> int:
    config = _load_config(
        {
            "timeout": args.timeout,
            "max_bytes": args.max_bytes,
            "user_agent": args.user_agent,
            "cache_ttl": args.ttl,
        }
    )
    if config is None:
        return 2
    if args.no_detect:
        config = dataclasses.replace(config, detect_blocks=False)
    rules = _load_rules(config)
    if rules is None:
        return 2

    cache = None if args.no_cache or not config.cache_enabled else _open_cache(config, rules)
    fetcher = _build_fetcher(config, rules, cache, refresh=args.refresh)
    try:
        result = fetcher.fetch(args.url)
    finally:
        if cache is not None:
            cache.close()

    page = None if args.raw else extract_result(result)
    empty_page = page is not None and not page.markdown

    if args.json:
        data = result.to_dict()
        if not args.raw:
            data["body"] = ""  # the page's markdown replaces the raw body
        data["page"] = page.to_dict() if page else None
        print(json.dumps(data, indent=2, ensure_ascii=False))
    else:
        summary = f"status={result.status.value} tier={result.tier} http={result.http_status}"
        if result.kind:
            summary += f" kind={result.kind}"
        if result.reason:
            summary += f" reason={result.reason}"
        if page is not None:
            summary += f" words={page.word_count}"
            if page.title:
                summary += f" title={page.title!r}"
        if result.truncated:
            summary += " truncated=yes"
        print(summary, file=sys.stderr)
        if empty_page:
            print("ate: no readable text (the page may need a browser to render)", file=sys.stderr)
        output = result.body if args.raw else (page.markdown if page else "")
        if output:
            print(output)
    return 0 if result.ok and not empty_page else 1


def _cmd_cache(args: argparse.Namespace) -> int:
    config = _load_config({})
    if config is None:
        return 2
    cache = _open_cache(config)
    if cache is None:
        return 1
    try:
        if args.action == "stats":
            stats = cache.stats()
            print(f"path:    {stats.path}")
            print(f"entries: {stats.entries} ({stats.expired} expired)")
            print(f"size:    {stats.bytes / 1e6:.2f} MB of {stats.max_bytes / 1e6:.0f} MB")
        elif args.action == "clear":
            print(f"removed {cache.clear()} entries")
        else:
            print(f"removed {cache.purge_expired()} expired entries")
    except CacheError as exc:
        print(f"ate: {exc}", file=sys.stderr)
        return 1
    finally:
        cache.close()
    return 0


def _cmd_domains(args: argparse.Namespace) -> int:
    config = _load_config({})
    if config is None:
        return 2
    rules = _load_rules(config)
    if rules is None:
        return 2
    print(f"file:    {config.domains_path}")
    print(
        f"default: min_delay={config.min_delay:g} robots={'on' if config.respect_robots else 'off'}"
    )
    if not len(rules):
        print("rules:   none (the file is missing or empty)")
    for name, rule in sorted(rules.rules.items()):
        print(f"  {name}: {_describe(rule)}")
    if args.url:
        print(f"for {args.url}: {_describe(rules.for_url(args.url)) or 'defaults'}")
    return 0


def _describe(rule: DomainRule) -> str:
    parts = []
    if rule.min_delay is not None:
        parts.append(f"min_delay={rule.min_delay:g}")
    if rule.cache_ttl is not None:
        parts.append(f"cache_ttl={rule.cache_ttl:g}")
    if rule.blocked is not None:
        parts.append(f"blocked={'yes' if rule.blocked else 'no'}")
    if rule.robots is not None:
        parts.append(f"robots={'on' if rule.robots else 'off'}")
    return " ".join(parts)


def _utf8_streams() -> None:
    """Keep page text printable on terminals with a narrow default encoding."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            with contextlib.suppress(ValueError, OSError):
                reconfigure(encoding="utf-8", errors="replace")


if __name__ == "__main__":
    sys.exit(main())

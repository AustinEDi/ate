"""Command line interface: fetch, serve, cache and domains commands."""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import json
import sys
from collections.abc import Sequence

from ate._version import __version__
from ate.cache import Cache, CacheError, CachePolicy
from ate.config import Config
from ate.domains import DomainRule, DomainRules, load_rules
from ate.extract import extract_result
from ate.stack import build_fetcher, build_pair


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

    serve = commands.add_parser("serve", help="run the HTTP API")
    serve.add_argument("--host", default="127.0.0.1", help="address to listen on")
    serve.add_argument("--port", type=int, default=8787, help="port to listen on")
    serve.add_argument("--token", help="bearer token (better: set ATE_API_TOKEN)")
    serve.add_argument(
        "--allow-private", action="store_true", help="allow fetching loopback/private addresses"
    )
    serve.add_argument("--verbose", action="store_true", help="log every request to stderr")

    batch = commands.add_parser("batch", help="fetch many URLs (one per line) as JSON lines")
    batch.add_argument("source", help="a text file of URLs, or - to read them from stdin")
    batch.add_argument("--workers", type=int, default=4, help="URLs fetched at once (max 16)")
    batch.add_argument("--max-chars", type=int, default=0, help="cut each page's markdown")
    batch.add_argument("--raw", action="store_true", help="keep raw bodies, skip extraction")
    batch.add_argument("--refresh", action="store_true", help="skip cached copies")
    batch.add_argument("--no-cache", action="store_true", help="do not read or write the cache")
    batch.add_argument("--no-detect", action="store_true", help="skip block-page detection")

    mcp = commands.add_parser("mcp", help="run as an MCP server over stdio (for Claude etc.)")
    mcp.add_argument(
        "--allow-private", action="store_true", help="allow fetching loopback/private addresses"
    )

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
    if args.command == "serve":
        return _cmd_serve(args)
    if args.command == "mcp":
        return _cmd_mcp(args)
    if args.command == "batch":
        return _cmd_batch(args)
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
    fetcher = build_fetcher(config, rules, cache, refresh=args.refresh)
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


def _cmd_serve(args: argparse.Namespace) -> int:
    from ate.api import ApiServer, is_loopback

    config = _load_config({"api_token": args.token})
    if config is None:
        return 2
    if args.allow_private:
        config = dataclasses.replace(config, allow_private=True)
    if not 0 <= args.port <= 65535:
        print("ate: --port must be between 0 and 65535", file=sys.stderr)
        return 2
    if not is_loopback(args.host) and not config.api_token:
        print(
            "ate: listening beyond this machine needs a token; set ATE_API_TOKEN or use --token",
            file=sys.stderr,
        )
        return 2
    rules = _load_rules(config)
    if rules is None:
        return 2
    cache = _open_cache(config, rules) if config.cache_enabled else None
    fetcher, refreshing = build_pair(config, rules, cache, guard=True)
    try:
        server = ApiServer(
            (args.host, args.port),
            fetcher,
            refreshing=refreshing,
            cache=cache,
            token=config.api_token,
            verbose=args.verbose,
        )
    except OSError as exc:
        print(f"ate: cannot listen on {args.host}:{args.port}: {exc}", file=sys.stderr)
        if cache is not None:
            cache.close()
        return 1
    host, port = server.server_address[:2]
    auth = "token required" if config.api_token else "no token"
    private = "private addresses allowed" if config.allow_private else "private addresses refused"
    print(f"ate: listening on http://{host}:{port} ({auth}; {private})", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("ate: stopped", file=sys.stderr)
    finally:
        server.server_close()
        if cache is not None:
            cache.close()
    return 0


MAX_BATCH = 1000


def read_url_list(text: str) -> list[str]:
    """One URL per line; blank lines and lines starting with # are skipped."""
    urls = []
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            urls.append(line)
    return urls


def _cmd_batch(args: argparse.Namespace) -> int:
    from ate.client import Ate

    if not 1 <= args.workers <= 16 or args.max_chars < 0:
        print("ate: --workers must be 1-16 and --max-chars 0 or more", file=sys.stderr)
        return 2
    try:
        if args.source == "-":
            text = sys.stdin.read()
        else:
            with open(args.source, encoding="utf-8") as handle:
                text = handle.read()
    except (OSError, UnicodeDecodeError) as exc:
        print(f"ate: cannot read {args.source}: {exc}", file=sys.stderr)
        return 2
    urls = read_url_list(text)
    if not urls:
        print("ate: no URLs found (one per line; # starts a comment)", file=sys.stderr)
        return 2
    if len(urls) > MAX_BATCH:
        print(f"ate: {len(urls)} URLs is more than the limit of {MAX_BATCH}", file=sys.stderr)
        return 2

    config = _load_config({})
    if config is None:
        return 2
    if args.no_detect:
        config = dataclasses.replace(config, detect_blocks=False)
    if args.no_cache:
        config = dataclasses.replace(config, cache_enabled=False)
    rules = _load_rules(config)
    if rules is None:
        return 2

    counts: dict[str, int] = {}
    with Ate(config, rules) as ate:
        pages = ate.fetch_many(
            urls,
            workers=args.workers,
            max_chars=args.max_chars,
            raw=args.raw,
            refresh=args.refresh,
        )
    for fetched in pages:
        print(json.dumps(fetched.to_dict(), ensure_ascii=False))
        counts[fetched.status] = counts.get(fetched.status, 0) + 1
    summary = ", ".join(f"{n} {name}" for name, n in sorted(counts.items()))
    print(f"ate: {len(urls)} URLs: {summary}", file=sys.stderr)
    return 0 if counts.get("ok") == len(urls) else 1


def _cmd_mcp(args: argparse.Namespace) -> int:
    from ate.mcp import McpServer

    config = _load_config({})
    if config is None:
        return 2
    if args.allow_private:
        config = dataclasses.replace(config, allow_private=True)
    rules = _load_rules(config)
    if rules is None:
        return 2
    cache = _open_cache(config, rules) if config.cache_enabled else None
    fetcher, refreshing = build_pair(config, rules, cache, guard=True)
    try:
        McpServer(fetcher, refreshing=refreshing, cache=cache).serve(sys.stdin, sys.stdout)
    except KeyboardInterrupt:
        pass
    finally:
        if cache is not None:
            cache.close()
    return 0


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

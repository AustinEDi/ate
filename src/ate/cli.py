"""Command line interface: `ate fetch <url>`."""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import json
import sys
from collections.abc import Sequence

from ate import __version__
from ate.config import Config
from ate.fetchers import HttpFetcher


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ate", description="Atë page fetcher.")
    parser.add_argument("--version", action="version", version=f"ate {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    fetch = commands.add_parser("fetch", help="fetch one page")
    fetch.add_argument("url")
    fetch.add_argument("--json", action="store_true", help="print the full result as JSON")
    fetch.add_argument("--timeout", type=float, help="seconds before giving up")
    fetch.add_argument("--max-bytes", type=int, help="largest body to keep")
    fetch.add_argument("--user-agent", help="override the User-Agent header")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    _utf8_streams()
    args = build_parser().parse_args(argv)
    if args.command == "fetch":
        return _cmd_fetch(args)
    return 2  # pragma: no cover - argparse enforces a known command


def _cmd_fetch(args: argparse.Namespace) -> int:
    try:
        config = Config.from_env()
        overrides = {
            "timeout": args.timeout,
            "max_bytes": args.max_bytes,
            "user_agent": args.user_agent,
        }
        config = dataclasses.replace(config, **{k: v for k, v in overrides.items() if v})
    except ValueError as exc:
        print(f"ate: {exc}", file=sys.stderr)
        return 2

    result = HttpFetcher(config).fetch(args.url)

    if args.json:
        print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
    else:
        summary = f"status={result.status.value} tier={result.tier} http={result.http_status}"
        if result.reason:
            summary += f" reason={result.reason}"
        if result.truncated:
            summary += " truncated=yes"
        print(summary, file=sys.stderr)
        if result.body:
            print(result.body)
    return 0 if result.ok else 1


def _utf8_streams() -> None:
    """Keep page text printable on terminals with a narrow default encoding."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            with contextlib.suppress(ValueError, OSError):
                reconfigure(encoding="utf-8", errors="replace")


if __name__ == "__main__":
    sys.exit(main())

"""robots.txt: fetch it once per site, remember it, and answer "may Atë fetch this URL?".

Parsing follows RFC 9309: user-agent groups, Allow/Disallow with the `*` and `$` wildcards,
the longest matching rule wins (Allow wins a tie), and Crawl-delay is read as a courtesy.

How the file's absence or failure is read:
  * found                      -> follow its rules, and its Crawl-delay if there is one
  * 4xx (not found, forbidden) -> no rules, everything is allowed
  * 429 or 5xx                 -> the site is struggling: refuse for a few minutes
  * connection error / timeout -> unknown: allow, and ask again next time
robots.txt is fetched without pacing, once per site per hour, through whatever fetcher it
is given (so the SQLite cache can hold it between runs).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from ate.fetchers.base import Fetcher
from ate.models import FetchResult, FetchStatus

MAX_RULES = 10_000  # a robots.txt longer than this is not worth reading further


@dataclass(frozen=True)
class RobotsDecision:
    allowed: bool = True
    reason: str = ""
    #: Seconds the site asks for between requests, if its robots.txt says.
    crawl_delay: float | None = None


# -- parsing ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Rule:
    allow: bool
    length: int  # the longest matching rule wins
    pieces: tuple[str, ...]  # the pattern split on "*"
    anchored: bool  # the pattern ended with "$"

    def matches(self, target: str) -> bool:
        """Glob match with only `*` and a trailing `$`, without backtracking."""
        first, *rest = self.pieces
        if not rest:
            return target == first if self.anchored else target.startswith(first)
        if not target.startswith(first):
            return False
        pos = len(first)
        *middle, last = rest
        for piece in middle:
            found = target.find(piece, pos)
            if found < 0:
                return False
            pos = found + len(piece)
        if self.anchored:
            return target.endswith(last) and len(target) - len(last) >= pos
        return last == "" or target.find(last, pos) >= 0


@dataclass
class _Group:
    agents: list[str] = field(default_factory=list)
    rules: list[_Rule] = field(default_factory=list)
    crawl_delay: float | None = None


class RobotsRules:
    """The rules that apply to one agent, ready to answer questions."""

    def __init__(self, rules: list[_Rule], crawl_delay: float | None = None) -> None:
        self._rules = rules
        self.crawl_delay = crawl_delay

    def allows(self, url: str) -> bool:
        try:
            parts = urlsplit(url)
        except ValueError:
            return True
        target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        best: _Rule | None = None
        for rule in self._rules:
            if not rule.matches(target):
                continue
            if best is None or (rule.length, rule.allow) > (best.length, best.allow):
                best = rule
        return True if best is None else best.allow


def parse_robots(text: str, agent: str = "Ate") -> RobotsRules:
    """The rules in a robots.txt that apply to agent (or to everyone, if none name it)."""
    groups: list[_Group] = []
    current: _Group | None = None
    reading_agents = False
    count = 0

    for raw in text.lstrip("﻿").splitlines():
        line = raw.split("#", 1)[0].strip()
        name, colon, value = line.partition(":")
        if not colon:
            continue
        name, value = name.strip().lower(), value.strip()
        if name == "user-agent":
            if current is None or not reading_agents:
                current = _Group()
                groups.append(current)
            current.agents.append(value.lower())
            reading_agents = True
        elif name in ("allow", "disallow", "crawl-delay") and current is not None:
            reading_agents = False
            if name == "crawl-delay":
                current.crawl_delay = current.crawl_delay or _seconds(value)
            elif value and count < MAX_RULES:  # an empty Disallow allows everything
                current.rules.append(_rule(name == "allow", value))
                count += 1

    token = agent.lower()
    chosen = [g for g in groups if token in g.agents] or [g for g in groups if "*" in g.agents]
    rules = [rule for group in chosen for rule in group.rules]
    delay = next((g.crawl_delay for g in chosen if g.crawl_delay), None)
    return RobotsRules(rules, delay)


def _rule(allow: bool, pattern: str) -> _Rule:
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    return _Rule(allow, len(pattern), tuple(body.split("*")), anchored)


def _seconds(value: str) -> float | None:
    try:
        seconds = float(value)
    except ValueError:
        return None
    return seconds if seconds > 0 else None


# -- the checker ---------------------------------------------------------------------------------


@dataclass
class _Entry:
    expires: float
    rules: RobotsRules | None = None  # None: no rules, everything allowed
    deny: str = ""  # a reason, when everything is refused for now


def origin_of(url: str) -> str | None:
    """scheme://host[:port] of an http(s) URL, or None for anything else."""
    try:
        parts = urlsplit(url.strip())
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not host:
        return None
    if ":" in host:
        host = f"[{host}]"
    return f"{scheme}://{host}" + (f":{port}" if port else "")


class RobotsChecker:
    def __init__(
        self,
        fetcher: Fetcher,
        agent: str = "Ate",
        ttl: float = 3600.0,
        unreachable_ttl: float = 300.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._fetcher = fetcher
        self._agent = agent
        self._ttl = ttl
        self._unreachable_ttl = unreachable_ttl
        self._clock = clock
        self._entries: dict[str, _Entry] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    def check(self, url: str) -> RobotsDecision:
        origin = origin_of(url)
        if origin is None:
            return RobotsDecision()  # not an http(s) URL: the fetcher will report that
        with self._lock_for(origin):
            entry = self._entries.get(origin)
            now = self._clock()
            if entry is None or entry.expires <= now:
                entry = self._load(origin, now)
        if entry.deny:
            return RobotsDecision(False, entry.deny)
        if entry.rules is None:
            return RobotsDecision()
        delay = entry.rules.crawl_delay
        if not entry.rules.allows(url):
            return RobotsDecision(False, "disallowed by robots.txt", delay)
        return RobotsDecision(True, "", delay)

    def _lock_for(self, origin: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(origin, threading.Lock())

    def _load(self, origin: str, now: float) -> _Entry:
        result = self._fetcher.fetch(f"{origin}/robots.txt")
        entry = self._interpret(result, now)
        if entry.expires > now:  # an unknown outcome is not remembered
            self._entries[origin] = entry
        return entry

    def _interpret(self, result: FetchResult, now: float) -> _Entry:
        status = result.http_status
        if result.status is FetchStatus.OK:
            return _Entry(now + self._ttl, parse_robots(result.body, self._agent))
        if result.status is FetchStatus.EMPTY:
            return _Entry(now + self._ttl)
        if status == 429 or (status is not None and status >= 500):
            reason = f"robots.txt unavailable (HTTP {status}), try again later"
            return _Entry(now + self._unreachable_ttl, deny=reason)
        if status is not None and 400 <= status < 500:
            return _Entry(now + self._ttl)
        return _Entry(now)  # could not reach it at all: allow this time, ask again next time

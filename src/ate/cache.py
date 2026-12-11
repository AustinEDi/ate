"""SQLite cache for fetch results.

One file, bodies stored compressed, entries expire by TTL and the least recently used
ones are evicted when the file grows past a size limit. A cache is disposable: a corrupt
file is set aside and rebuilt, and an unusable cache raises CacheError so callers can
carry on without it.
"""

from __future__ import annotations

import contextlib
import sqlite3
import threading
import time
import zlib
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from ate.config import Config
from ate.models import FetchResult, FetchStatus
from ate.urls import domain_chain, domain_of, normalize_url

SCHEMA_VERSION = 2
MEMORY = ":memory:"
#: A missing page is remembered briefly, like a blocked one, so we do not keep asking.
NOT_FOUND = frozenset({404, 410})

_SCHEMA = """
CREATE TABLE pages (
    key         TEXT PRIMARY KEY,
    url         TEXT NOT NULL,
    status      TEXT NOT NULL,
    tier        TEXT NOT NULL,
    reason      TEXT NOT NULL,
    kind        TEXT NOT NULL DEFAULT '',
    final_url   TEXT NOT NULL,
    http_status INTEGER,
    content_type TEXT NOT NULL,
    body        BLOB NOT NULL,
    truncated   INTEGER NOT NULL,
    fetched_at  TEXT NOT NULL,
    stored_at   REAL NOT NULL,
    expires_at  REAL NOT NULL,
    last_access REAL NOT NULL,
    hits        INTEGER NOT NULL DEFAULT 0,
    size        INTEGER NOT NULL
);
CREATE INDEX pages_expires ON pages (expires_at);
CREATE INDEX pages_access ON pages (last_access);
"""


class CacheError(Exception):
    """The cache could not be opened or used. Callers should carry on without it."""


@dataclass(frozen=True)
class CachePolicy:
    """How long things are kept, and how much."""

    default_ttl: float = 3600.0
    negative_ttl: float = 300.0
    #: Per-domain TTL in seconds; a domain also covers its subdomains. 0 means never cache.
    domain_ttls: Mapping[str, float] = field(default_factory=dict)
    max_bytes: int = 50_000_000

    @classmethod
    def from_config(
        cls, config: Config, domain_ttls: Mapping[str, float] | None = None
    ) -> CachePolicy:
        return cls(
            default_ttl=config.cache_ttl,
            negative_ttl=config.negative_ttl,
            domain_ttls=dict(domain_ttls or {}),
            max_bytes=config.cache_max_bytes,
        )

    def ttl_for(self, url: str, status: FetchStatus, http_status: int | None = None) -> float:
        """Seconds to keep a result, 0 to not cache it at all."""
        if status is FetchStatus.ERROR and http_status not in NOT_FOUND:
            return 0.0  # network trouble and server errors are usually temporary
        positive = status is FetchStatus.OK
        ttl = self.default_ttl if positive else self.negative_ttl
        for domain in domain_chain(domain_of(url)):
            if domain in self.domain_ttls:
                limit = float(self.domain_ttls[domain])
                return limit if positive else min(ttl, limit)
        return ttl


@dataclass
class CacheStats:
    path: str
    entries: int
    expired: int
    bytes: int
    max_bytes: int


class Cache:
    def __init__(
        self,
        path: str | Path,
        policy: CachePolicy | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.path = Path(path) if str(path) != MEMORY else Path(MEMORY)
        self.policy = policy or CachePolicy()
        self.hits = 0
        self.misses = 0
        self._clock = clock
        self._lock = threading.RLock()
        self._conn = self._open()

    # -- public API ---------------------------------------------------------------

    def get(self, url: str) -> FetchResult | None:
        """A fresh cached result for url (tier "cache"), or None."""
        started = time.monotonic()
        key = normalize_url(url)
        now = self._clock()
        with self._db() as db:
            row = db.execute(
                "SELECT status, tier, reason, kind, final_url, http_status, content_type, body,"
                " truncated, fetched_at, expires_at FROM pages WHERE key = ?",
                (key,),
            ).fetchone()
            if row is None:
                self.misses += 1
                return None
            (status, tier, reason, kind, final_url, http_status, content_type, blob, truncated,
             fetched_at, expires_at) = row  # fmt: skip
            if expires_at <= now:
                db.execute("DELETE FROM pages WHERE key = ?", (key,))
                self.misses += 1
                return None
            try:
                body = zlib.decompress(blob).decode("utf-8")
                result_status = FetchStatus(status)
            except (zlib.error, UnicodeDecodeError, ValueError):
                db.execute("DELETE FROM pages WHERE key = ?", (key,))
                self.misses += 1
                return None
            db.execute(
                "UPDATE pages SET last_access = ?, hits = hits + 1 WHERE key = ?", (now, key)
            )
        self.hits += 1
        return FetchResult(
            url=url,
            status=result_status,
            tier="cache",
            reason=reason,
            kind=kind,
            final_url=final_url,
            http_status=http_status,
            content_type=content_type,
            body=body,
            truncated=bool(truncated),
            fetched_at=fetched_at,
            elapsed_ms=int((time.monotonic() - started) * 1000),
            origin_tier=tier,
        )

    def put(self, result: FetchResult) -> bool:
        """Store a result if the policy allows. Returns whether it was stored."""
        ttl = self.policy.ttl_for(result.url, result.status, result.http_status)
        if ttl <= 0:
            return False
        blob = zlib.compress(result.body.encode("utf-8"), 6)
        if len(blob) > self.policy.max_bytes // 4:
            return False  # one page must not push everything else out
        now = self._clock()
        row = (
            normalize_url(result.url),
            result.url,
            result.status.value,
            result.origin_tier or result.tier,
            result.reason,
            result.kind,
            result.final_url,
            result.http_status,
            result.content_type,
            blob,
            int(result.truncated),
            result.fetched_at,
            now,
            now + ttl,
            now,
            len(blob),
        )
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute(
                    "INSERT OR REPLACE INTO pages (key, url, status, tier, reason, kind, final_url,"
                    " http_status, content_type, body, truncated, fetched_at, stored_at,"
                    " expires_at, last_access, size) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    row,
                )
                self._evict(db, now)
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
        return True

    def delete(self, url: str) -> bool:
        with self._db() as db:
            return db.execute("DELETE FROM pages WHERE key = ?", (normalize_url(url),)).rowcount > 0

    def clear(self) -> int:
        """Remove everything. Returns how many entries were removed."""
        with self._db() as db:
            return db.execute("DELETE FROM pages").rowcount

    def purge_expired(self) -> int:
        with self._db() as db:
            return db.execute("DELETE FROM pages WHERE expires_at <= ?", (self._clock(),)).rowcount

    def stats(self) -> CacheStats:
        with self._db() as db:
            entries, size = db.execute(
                "SELECT COUNT(*), COALESCE(SUM(size), 0) FROM pages"
            ).fetchone()
            (expired,) = db.execute(
                "SELECT COUNT(*) FROM pages WHERE expires_at <= ?", (self._clock(),)
            ).fetchone()
        return CacheStats(str(self.path), entries, expired, size, self.policy.max_bytes)

    def close(self) -> None:
        with self._lock, contextlib.suppress(sqlite3.Error):
            self._conn.close()

    def __enter__(self) -> Cache:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- internals ----------------------------------------------------------------

    @contextlib.contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                yield self._conn
            except sqlite3.Error as exc:
                raise CacheError(str(exc)) from exc

    def _evict(self, db: sqlite3.Connection, now: float) -> None:
        db.execute("DELETE FROM pages WHERE expires_at <= ?", (now,))
        (total,) = db.execute("SELECT COALESCE(SUM(size), 0) FROM pages").fetchone()
        limit = self.policy.max_bytes
        if total <= limit:
            return
        target = limit * 0.9  # leave headroom so we do not evict on every put
        for key, size in db.execute("SELECT key, size FROM pages ORDER BY last_access").fetchall():
            if total <= target:
                break
            db.execute("DELETE FROM pages WHERE key = ?", (key,))
            total -= size

    def _open(self) -> sqlite3.Connection:
        try:
            if self.path.name != MEMORY:
                self.path.parent.mkdir(parents=True, exist_ok=True)
            return self._initialise(self._connect())
        except sqlite3.OperationalError as exc:  # locked, unreadable, read-only
            raise CacheError(f"cannot open cache {self.path}: {exc}") from exc
        except sqlite3.DatabaseError:  # not a database / malformed: rebuild from scratch
            self._set_aside()
        except OSError as exc:
            raise CacheError(f"cannot open cache {self.path}: {exc}") from exc
        try:
            return self._initialise(self._connect())
        except (sqlite3.Error, OSError) as exc:
            raise CacheError(f"cannot rebuild cache {self.path}: {exc}") from exc

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.path), timeout=5.0, isolation_level=None, check_same_thread=False
        )
        if self.path.name != MEMORY:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
        return conn

    def _initialise(self, conn: sqlite3.Connection) -> sqlite3.Connection:
        try:
            (version,) = conn.execute("PRAGMA user_version").fetchone()
            if version != SCHEMA_VERSION:
                conn.execute("DROP TABLE IF EXISTS pages")
                for statement in _SCHEMA.strip().split(";"):
                    if statement.strip():
                        conn.execute(statement)
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.execute("SELECT 1 FROM pages LIMIT 1")
        except sqlite3.Error:
            conn.close()
            raise
        return conn

    def _set_aside(self) -> None:
        for suffix in ("", "-wal", "-shm"):
            source = Path(f"{self.path}{suffix}")
            if suffix == "":
                with contextlib.suppress(OSError):
                    source.replace(Path(f"{self.path}.bad"))
            else:
                with contextlib.suppress(OSError):
                    source.unlink()

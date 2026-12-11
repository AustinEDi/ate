from __future__ import annotations

import os
import sqlite3
import threading

import pytest

from ate import Cache, CacheError, CachePolicy, Config, FetchResult, FetchStatus


class Clock:
    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def result(url="https://example.com/a", body="hello", status=FetchStatus.OK, **kw) -> FetchResult:
    return FetchResult(url=url, status=status, tier=kw.pop("tier", "http"), body=body, **kw)


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def cache(tmp_path, clock):
    with Cache(tmp_path / "c.db", CachePolicy(default_ttl=100, negative_ttl=10), clock) as c:
        yield c


def test_miss_then_hit(cache):
    assert cache.get("https://example.com/a") is None
    assert cache.put(result())
    hit = cache.get("https://example.com/a")
    assert hit is not None
    assert (cache.hits, cache.misses) == (1, 1)


def test_hit_keeps_fields_and_reports_cache_tier(cache):
    original = result(
        body="héllo wörld ☃",
        reason="r",
        final_url="https://example.com/final",
        http_status=200,
        content_type="text/html",
        truncated=True,
        fetched_at="2026-12-10T04:00:00+00:00",
    )
    cache.put(original)
    hit = cache.get("https://example.com/a")
    assert hit is not None
    assert hit.tier == "cache" and hit.origin_tier == "http"
    assert hit.status is FetchStatus.OK and hit.ok
    assert hit.body == "héllo wörld ☃"
    assert hit.final_url == "https://example.com/final"
    assert hit.http_status == 200 and hit.content_type == "text/html"
    assert hit.truncated is True and hit.reason == "r"
    assert hit.fetched_at == "2026-12-10T04:00:00+00:00"


def test_http_status_none_roundtrips(cache):
    cache.put(result(http_status=None))
    hit = cache.get("https://example.com/a")
    assert hit is not None and hit.http_status is None


def test_hit_url_is_the_one_asked_for(cache):
    cache.put(result("https://example.com/a?utm_source=x"))
    hit = cache.get("https://EXAMPLE.com:443/a#frag")
    assert hit is not None and hit.url == "https://EXAMPLE.com:443/a#frag"


def test_expires_after_ttl(cache, clock):
    cache.put(result())
    clock.now += 99
    assert cache.get("https://example.com/a") is not None
    clock.now += 2
    assert cache.get("https://example.com/a") is None
    assert cache.stats().entries == 0  # the expired row was removed


def test_errors_are_never_cached(cache):
    assert not cache.put(result(status=FetchStatus.ERROR))
    assert cache.get("https://example.com/a") is None


@pytest.mark.parametrize("status", [FetchStatus.BLOCKED, FetchStatus.EMPTY])
def test_blocked_and_empty_use_the_short_ttl(cache, clock, status):
    assert cache.put(result(status=status, reason="why"))
    hit = cache.get("https://example.com/a")
    assert hit is not None and hit.status is status and hit.reason == "why"
    clock.now += 11
    assert cache.get("https://example.com/a") is None


def test_domain_ttl_overrides_default_and_covers_subdomains(tmp_path, clock):
    policy = CachePolicy(default_ttl=100, domain_ttls={"example.com": 5, "never.org": 0})
    with Cache(tmp_path / "c.db", policy, clock) as c:
        assert c.put(result("https://news.example.com/x"))
        assert c.put(result("https://other.net/x"))
        assert not c.put(result("https://www.never.org/x"))
        clock.now += 6
        assert c.get("https://news.example.com/x") is None
        assert c.get("https://other.net/x") is not None


def test_domain_ttl_never_extends_a_negative_result(tmp_path, clock):
    policy = CachePolicy(default_ttl=100, negative_ttl=10, domain_ttls={"example.com": 1000})
    assert policy.ttl_for("https://example.com/", FetchStatus.OK) == 1000
    assert policy.ttl_for("https://example.com/", FetchStatus.BLOCKED) == 10


def test_normalized_urls_share_one_entry(cache):
    cache.put(result("https://example.com/a?utm_campaign=x"))
    assert cache.get("https://example.com/a") is not None
    assert cache.stats().entries == 1


def test_put_replaces_existing_entry(cache):
    cache.put(result(body="old"))
    cache.put(result(body="new"))
    hit = cache.get("https://example.com/a")
    assert hit is not None and hit.body == "new"
    assert cache.stats().entries == 1


def test_delete_clear_and_purge(cache, clock):
    for name in "abc":
        cache.put(result(f"https://example.com/{name}"))
    assert cache.delete("https://example.com/a") is True
    assert cache.delete("https://example.com/a") is False
    clock.now += 101
    assert cache.stats().expired == 2
    assert cache.purge_expired() == 2
    cache.put(result("https://example.com/fresh"))
    assert cache.clear() == 1
    assert cache.stats().entries == 0


def test_put_drops_expired_entries(cache, clock):
    cache.put(result("https://example.com/old"))
    clock.now += 101
    cache.put(result("https://example.com/new"))
    stats = cache.stats()
    assert stats.entries == 1 and stats.expired == 0


def test_stats(cache):
    cache.put(result(body="x" * 5000))
    stats = cache.stats()
    assert stats.entries == 1 and stats.expired == 0
    assert 0 < stats.bytes < 5000  # stored compressed
    assert stats.max_bytes == CachePolicy().max_bytes
    assert stats.path.endswith("c.db")


def test_least_recently_used_entries_are_evicted_first(tmp_path, clock):
    policy = CachePolicy(default_ttl=1000, max_bytes=12_000)
    body = lambda n: os.urandom(1500).hex() + str(n)  # noqa: E731 - ~3 KB, barely compressible
    with Cache(tmp_path / "c.db", policy, clock) as c:
        for i in range(3):
            clock.now += 1
            c.put(result(f"https://example.com/{i}", body(i)))
        clock.now += 1
        assert c.get("https://example.com/0") is not None  # 0 is now the most recent
        for i in range(3, 8):
            clock.now += 1
            c.put(result(f"https://example.com/{i}", body(i)))
        stats = c.stats()
        assert stats.bytes <= 12_000
        assert c.get("https://example.com/7") is not None
        assert c.get("https://example.com/1") is None  # oldest untouched entry went first


def test_page_larger_than_a_quarter_of_the_limit_is_not_stored(tmp_path):
    with Cache(tmp_path / "c.db", CachePolicy(max_bytes=4000)) as c:
        assert not c.put(result(body=os.urandom(2000).hex()))
        assert c.stats().entries == 0


def test_entries_survive_reopening(tmp_path, clock):
    path = tmp_path / "c.db"
    with Cache(path, CachePolicy(), clock) as c:
        c.put(result(body="kept"))
    with Cache(path, CachePolicy(), clock) as c:
        hit = c.get("https://example.com/a")
        assert hit is not None and hit.body == "kept"


def test_creates_missing_parent_folders(tmp_path):
    with Cache(tmp_path / "deep" / "er" / "c.db") as c:
        assert c.put(result())


def test_corrupt_file_is_set_aside_and_rebuilt(tmp_path):
    path = tmp_path / "c.db"
    path.write_bytes(b"this is definitely not a sqlite database" * 50)
    with Cache(path) as c:
        assert c.put(result())
        assert c.get("https://example.com/a") is not None
    assert (tmp_path / "c.db.bad").exists()


def test_old_schema_version_is_rebuilt(tmp_path):
    path = tmp_path / "c.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE pages (junk TEXT)")
    conn.execute("PRAGMA user_version = 99")
    conn.commit()
    conn.close()
    with Cache(path) as c:
        assert c.put(result())
        assert c.get("https://example.com/a") is not None


def test_damaged_body_counts_as_a_miss(tmp_path):
    path = tmp_path / "c.db"
    with Cache(path) as c:
        c.put(result())
    conn = sqlite3.connect(path)
    conn.execute("UPDATE pages SET body = x'00ff00'")
    conn.commit()
    conn.close()
    with Cache(path) as c:
        assert c.get("https://example.com/a") is None
        assert c.stats().entries == 0


def test_unusable_location_raises_cache_error(tmp_path):
    blocker = tmp_path / "afile"
    blocker.write_text("x")
    with pytest.raises(CacheError):
        Cache(blocker / "sub" / "c.db")


def test_closed_cache_raises_cache_error(tmp_path):
    c = Cache(tmp_path / "c.db")
    c.close()
    with pytest.raises(CacheError):
        c.get("https://example.com/a")


def test_in_memory_cache_works():
    with Cache(":memory:") as c:
        assert c.put(result())
        assert c.get("https://example.com/a") is not None


def test_safe_to_use_from_several_threads(tmp_path):
    errors: list[Exception] = []
    with Cache(tmp_path / "c.db") as c:

        def work(n: int) -> None:
            try:
                for i in range(30):
                    url = f"https://example.com/{n}/{i}"
                    c.put(result(url, body=f"body {n} {i}"))
                    hit = c.get(url)
                    assert hit is not None and hit.body == f"body {n} {i}"
            except Exception as exc:  # noqa: BLE001 - collected and asserted below
                errors.append(exc)

        threads = [threading.Thread(target=work, args=(n,)) for n in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert errors == []
        assert c.stats().entries == 180


def test_policy_from_config():
    policy = CachePolicy.from_config(Config(cache_ttl=12.0, negative_ttl=3.0, cache_max_bytes=999))
    assert (policy.default_ttl, policy.negative_ttl, policy.max_bytes) == (12.0, 3.0, 999)


@pytest.mark.parametrize("http_status", [404, 410])
def test_missing_pages_are_remembered_briefly(cache, clock, http_status):
    missing = result(status=FetchStatus.ERROR, http_status=http_status, reason="gone")
    assert cache.put(missing)
    hit = cache.get("https://example.com/a")
    assert hit is not None and hit.status is FetchStatus.ERROR and hit.http_status == http_status
    clock.now += 11  # the short, negative lifetime
    assert cache.get("https://example.com/a") is None


@pytest.mark.parametrize("http_status", [500, 502, 503, None])
def test_server_trouble_is_not_remembered(cache, http_status):
    assert not cache.put(result(status=FetchStatus.ERROR, http_status=http_status))


def test_version_1_database_is_rebuilt(tmp_path):
    path = tmp_path / "c.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE pages (key TEXT PRIMARY KEY, reason TEXT)")
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    conn.close()
    with Cache(path) as c:
        assert c.put(result())
        assert c.get("https://example.com/a") is not None


def test_kind_round_trips(tmp_path):
    blocked = FetchResult(
        url="https://example.com/b",
        status=FetchStatus.BLOCKED,
        tier="http",
        reason="bot check",
        kind="challenge",
        http_status=200,
        content_type="text/html",
        body="<html>Just a moment</html>",
    )
    with Cache(tmp_path / "c.db") as c:
        assert c.put(blocked)
        hit = c.get("https://example.com/b")
    assert hit is not None and hit.kind == "challenge" and hit.status is FetchStatus.BLOCKED

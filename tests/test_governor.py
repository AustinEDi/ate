from __future__ import annotations

import threading
import time

import pytest

from ate import Config, FetchResult, FetchStatus, Governor

URL = "https://example.com/a"


class FakeTime:
    """A clock whose sleep() just moves time forward, so waits cost nothing."""

    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make(ft: FakeTime, **kw) -> Governor:
    kw.setdefault("min_delay", 2.0)
    kw.setdefault("jitter", 0.0)
    return Governor(clock=ft.clock, sleep=ft.sleep, **kw)


def ok(url=URL, **kw) -> FetchResult:
    return FetchResult(url=url, status=FetchStatus.OK, tier="http", http_status=200, **kw)


def blocked(retry_after=None, code=429) -> FetchResult:
    return FetchResult(
        url=URL,
        status=FetchStatus.BLOCKED,
        tier="http",
        http_status=code,
        retry_after=retry_after,
    )


def call_returning(result: FetchResult):
    calls: list[int] = []

    def call() -> FetchResult:
        calls.append(1)
        return result

    call.calls = calls  # type: ignore[attr-defined]
    return call


def test_first_request_to_a_site_does_not_wait():
    ft = FakeTime()
    assert make(ft).run(URL, "example.com", call_returning(ok())).ok
    assert ft.sleeps == []


def test_second_request_waits_for_the_delay():
    ft = FakeTime()
    g = make(ft)
    g.run(URL, "example.com", call_returning(ok()))
    g.run(URL, "example.com", call_returning(ok()))
    assert ft.sleeps == [2.0]


def test_no_wait_when_the_delay_has_already_passed():
    ft = FakeTime()
    g = make(ft)
    g.run(URL, "example.com", call_returning(ok()))
    ft.now += 5
    g.run(URL, "example.com", call_returning(ok()))
    assert ft.sleeps == []


def test_only_the_remaining_time_is_waited():
    ft = FakeTime()
    g = make(ft)
    g.run(URL, "example.com", call_returning(ok()))
    ft.now += 0.5
    g.run(URL, "example.com", call_returning(ok()))
    assert ft.sleeps == [pytest.approx(1.5)]


def test_sites_are_paced_separately():
    ft = FakeTime()
    g = make(ft)
    g.run(URL, "example.com", call_returning(ok()))
    g.run(URL, "other.org", call_returning(ok()))
    assert ft.sleeps == []


def test_jitter_stretches_the_delay():
    ft = FakeTime()
    g = make(ft, jitter=0.5, rand=lambda: 1.0)
    g.run(URL, "example.com", call_returning(ok()))
    g.run(URL, "example.com", call_returning(ok()))
    assert ft.sleeps == [3.0]


def test_a_per_call_delay_replaces_the_default():
    ft = FakeTime()
    g = make(ft)
    g.run(URL, "example.com", call_returning(ok()), min_delay=10)
    g.run(URL, "example.com", call_returning(ok()), min_delay=10)
    assert ft.sleeps == [10.0]


def test_zero_delay_never_waits():
    ft = FakeTime()
    g = make(ft, min_delay=0.0)
    for _ in range(3):
        g.run(URL, "example.com", call_returning(ok()))
    assert ft.sleeps == []


def test_blocked_results_back_off_exponentially():
    ft = FakeTime()
    g = make(ft, max_wait=100, backoff_base=5, backoff_cap=300)
    for _ in range(4):
        g.run(URL, "example.com", call_returning(blocked(code=403)))
    # failures 1..3 set backoffs of 5, 10, 20 seconds; the 4th request waited for the 20
    assert ft.sleeps == [5.0, 10.0, 20.0]
    assert g.status("example.com").failures == 4
    assert g.status("example.com").wait_seconds == 40.0


def test_backoff_is_capped():
    ft = FakeTime()
    g = make(ft, max_wait=1000, backoff_base=100, backoff_cap=300)
    for _ in range(5):
        g.run(URL, "example.com", call_returning(blocked()))
    assert g.status("example.com").wait_seconds == 300.0


def test_retry_after_is_honoured():
    ft = FakeTime()
    g = make(ft, max_wait=60)
    g.run(URL, "example.com", call_returning(blocked(retry_after=25)))
    g.run(URL, "example.com", call_returning(ok()))
    assert ft.sleeps == [25.0]


def test_retry_after_is_capped_at_an_hour():
    ft = FakeTime()
    g = make(ft)
    g.run(URL, "example.com", call_returning(blocked(retry_after=10**7)))
    assert g.status("example.com").wait_seconds == 3600.0


def test_a_long_backoff_is_refused_instead_of_slept():
    ft = FakeTime()
    g = make(ft, max_wait=30)
    g.run(URL, "example.com", call_returning(blocked(retry_after=120)))
    call = call_returning(ok())
    result = g.run(URL, "example.com", call)
    assert call.calls == []  # the site was not touched
    assert result.status is FetchStatus.BLOCKED and result.tier == "governor"
    assert result.retry_after == 120 and "retry in 120s" in result.reason
    assert ft.sleeps == []


def test_the_refusal_clears_as_time_passes():
    ft = FakeTime()
    g = make(ft, max_wait=30)
    g.run(URL, "example.com", call_returning(blocked(retry_after=120)))
    ft.now += 100  # 20 seconds of backoff left, which is within max_wait
    assert g.run(URL, "example.com", call_returning(ok())).ok
    assert ft.sleeps == [pytest.approx(20.0)]


def test_a_good_response_ends_the_backoff():
    ft = FakeTime()
    g = make(ft, max_wait=100)
    g.run(URL, "example.com", call_returning(blocked(code=403)))
    g.run(URL, "example.com", call_returning(ok()))
    assert g.status("example.com").failures == 0
    g.run(URL, "example.com", call_returning(blocked(code=403)))
    assert g.status("example.com").wait_seconds == 5.0  # back to the first step


def test_503_counts_as_pushback_even_though_it_is_an_error():
    ft = FakeTime()
    g = make(ft)
    busy = FetchResult(url=URL, status=FetchStatus.ERROR, tier="http", http_status=503)
    g.run(URL, "example.com", call_returning(busy))
    assert g.status("example.com").failures == 1


@pytest.mark.parametrize("code", [404, 500, None])
def test_other_errors_are_not_pushback(code):
    ft = FakeTime()
    g = make(ft)
    err = FetchResult(url=URL, status=FetchStatus.ERROR, tier="http", http_status=code)
    g.run(URL, "example.com", call_returning(err))
    assert g.status("example.com").failures == 0


def test_a_failing_call_does_not_leave_the_site_locked():
    ft = FakeTime()
    g = make(ft)

    def boom() -> FetchResult:
        raise RuntimeError("bug")

    with pytest.raises(RuntimeError):
        g.run(URL, "example.com", boom)
    assert g.run(URL, "example.com", call_returning(ok())).ok


def test_from_config():
    g = Governor.from_config(Config(min_delay=4.0, max_wait=9.0, max_concurrency=2))
    assert (g.min_delay, g.max_wait) == (4.0, 9.0)


# -- real threads -------------------------------------------------------------------------


class Gauge:
    """Counts how many calls overlap."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.current = 0
        self.peak = 0

    def call(self) -> FetchResult:
        with self.lock:
            self.current += 1
            self.peak = max(self.peak, self.current)
        time.sleep(0.05)
        with self.lock:
            self.current -= 1
        return ok()


def run_threads(g: Governor, domains: list[str], gauge: Gauge) -> None:
    threads = [
        threading.Thread(target=g.run, args=(URL, d, gauge.call), kwargs={"min_delay": 0})
        for d in domains
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


def test_one_request_at_a_time_per_site():
    gauge = Gauge()
    g = Governor(min_delay=0, jitter=0, max_wait=10, max_concurrency=8)
    run_threads(g, ["example.com"] * 5, gauge)
    assert gauge.peak == 1


def test_different_sites_run_in_parallel_up_to_the_limit():
    gauge = Gauge()
    g = Governor(min_delay=0, jitter=0, max_wait=10, max_concurrency=2)
    run_threads(g, [f"site{i}.com" for i in range(6)], gauge)
    assert gauge.peak == 2


def test_a_long_queue_for_one_site_is_refused_not_hung():
    started, release = threading.Event(), threading.Event()
    g = Governor(min_delay=0, jitter=0, max_wait=0.2)

    def slow() -> FetchResult:
        started.set()
        release.wait(5)
        return ok()

    holder = threading.Thread(target=g.run, args=(URL, "example.com", slow))
    holder.start()
    assert started.wait(2)
    try:
        refused = g.run(URL, "example.com", call_returning(ok()))
    finally:
        release.set()
        holder.join()
    assert refused.status is FetchStatus.BLOCKED and refused.tier == "governor"
    assert "queued" in refused.reason

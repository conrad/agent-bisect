import math

import pytest

from ratelimit import Composite, FakeClock, FixedWindow, KeyedLimiter, SlidingLog, TokenBucket


# ---------------------------------------------------------------- TokenBucket

def test_bucket_never_exceeds_capacity():
    clock = FakeClock()
    b = TokenBucket(5, 1, clock)
    clock.advance(100)
    assert b.available() == 5


def test_failed_acquire_does_not_double_count_time():
    clock = FakeClock()
    b = TokenBucket(10, 1, clock)
    assert b.try_acquire(10)
    clock.advance(1)
    assert not b.try_acquire(2)
    clock.advance(1)
    assert b.available() == 2


def test_bucket_request_larger_than_capacity_raises():
    b = TokenBucket(3, 1, FakeClock())
    with pytest.raises(ValueError):
        b.try_acquire(4)
    with pytest.raises(ValueError):
        b.can_acquire(4)


def test_bucket_zero_request_raises():
    b = TokenBucket(3, 1, FakeClock())
    with pytest.raises(ValueError):
        b.try_acquire(0)


def test_bucket_initial_tokens():
    clock = FakeClock()
    b = TokenBucket(10, 1, clock, initial=2)
    assert b.available() == 2
    with pytest.raises(ValueError):
        TokenBucket(10, 1, clock, initial=11)


def test_bucket_retry_after_counts_tokens_already_there():
    clock = FakeClock()
    b = TokenBucket(10, 2, clock, initial=3)
    assert b.retry_after(7) == 2.0
    assert b.retry_after(3) == 0.0
    assert b.available() == 3


def test_bucket_retry_after_without_refill_is_infinite():
    b = TokenBucket(10, 0, FakeClock(), initial=1)
    assert b.retry_after(2) == math.inf


# ---------------------------------------------------------------- FixedWindow

def test_fixed_windows_are_aligned_to_time_zero():
    clock = FakeClock(7)
    w = FixedWindow(2, 10, clock)
    assert w.try_acquire(2)
    clock.advance(3)  # time 10: a new window
    assert w.try_acquire(2)


def test_fixed_window_retry_after_is_time_to_next_window():
    clock = FakeClock(23)
    w = FixedWindow(1, 10, clock)
    assert w.try_acquire()
    assert w.retry_after() == 7
    assert w.remaining() == 0


# ---------------------------------------------------------------- SlidingLog

def test_acquisition_exactly_window_old_no_longer_counts():
    clock = FakeClock()
    log = SlidingLog(1, 10, clock)
    assert log.try_acquire()
    clock.advance(9.5)
    assert not log.try_acquire()
    clock.advance(0.5)
    assert log.try_acquire()


def test_sliding_log_retry_after_docs_example():
    clock = FakeClock()
    log = SlidingLog(5, 10, clock)
    assert log.try_acquire(2)
    clock.advance(1)
    assert log.try_acquire(2)
    clock.advance(1)
    assert log.retry_after(3) == 8
    assert log.retry_after(1) == 0


# ---------------------------------------------------------------- Composite

def test_composite_is_all_or_nothing():
    clock = FakeClock()
    bucket = TokenBucket(10, 0, clock)
    window = FixedWindow(2, 60, clock)
    c = Composite(bucket, window)
    assert c.try_acquire(2)
    assert not c.try_acquire(1)
    assert bucket.available() == 8


def test_composite_retry_after_is_the_largest():
    clock = FakeClock()
    c = Composite(TokenBucket(1, 1, clock), FixedWindow(1, 60, clock))
    assert c.try_acquire()
    assert c.retry_after() == 60


# ---------------------------------------------------------------- KeyedLimiter

def test_used_key_is_not_evicted():
    clock = FakeClock()
    limiter = KeyedLimiter(lambda: TokenBucket(2, 0, clock), clock, idle_timeout=60)
    assert limiter.allow("a")
    clock.advance(50)
    assert limiter.allow("a")
    clock.advance(50)
    assert not limiter.allow("a")


def test_key_idle_exactly_timeout_is_kept():
    clock = FakeClock()
    limiter = KeyedLimiter(lambda: TokenBucket(2, 0, clock), clock, idle_timeout=60)
    limiter.allow("a")
    limiter.allow("b")
    clock.advance(30)
    limiter.allow("b")
    clock.advance(30)
    assert limiter.active_keys() == ["a", "b"]
    clock.advance(1)
    assert limiter.active_keys() == ["b"]


def test_max_keys_discards_least_recently_used():
    clock = FakeClock()
    limiter = KeyedLimiter(lambda: TokenBucket(5, 0, clock), clock, max_keys=2)
    limiter.allow("a")
    clock.advance(1)
    limiter.allow("b")
    clock.advance(1)
    limiter.allow("a")
    clock.advance(1)
    limiter.allow("c")
    assert limiter.active_keys() == ["a", "c"]


def test_max_keys_tie_broken_alphabetically():
    clock = FakeClock()
    limiter = KeyedLimiter(lambda: TokenBucket(5, 0, clock), clock, max_keys=2)
    limiter.allow("b")
    limiter.allow("a")
    limiter.allow("c")
    assert limiter.active_keys() == ["b", "c"]

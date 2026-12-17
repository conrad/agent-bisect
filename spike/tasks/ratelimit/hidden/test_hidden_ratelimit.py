import pytest

from ratelimit import FakeClock, KeyedLimiter, TokenBucket


def test_never_exceeds_capacity():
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


def test_acquire_more_than_capacity_raises():
    b = TokenBucket(3, 1, FakeClock())
    with pytest.raises(ValueError):
        b.try_acquire(4)


def test_used_key_is_not_evicted():
    clock = FakeClock()
    limiter = KeyedLimiter(2, 0, clock, idle_timeout=60)
    assert limiter.allow("a")
    clock.advance(50)
    assert limiter.allow("a")
    clock.advance(50)
    assert not limiter.allow("a")


def test_idle_key_is_evicted():
    clock = FakeClock()
    limiter = KeyedLimiter(2, 0, clock, idle_timeout=60)
    limiter.allow("a")
    limiter.allow("b")
    clock.advance(30)
    limiter.allow("b")
    clock.advance(31)
    assert limiter.active_keys() == ["b"]

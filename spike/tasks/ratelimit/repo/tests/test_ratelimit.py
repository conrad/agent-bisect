from ratelimit import FakeClock, KeyedLimiter, TokenBucket


def test_acquire_until_empty():
    b = TokenBucket(3, 1, FakeClock())
    assert [b.try_acquire() for _ in range(4)] == [True, True, True, False]


def test_refill_over_time():
    clock = FakeClock()
    b = TokenBucket(10, 2, clock)
    assert b.try_acquire(10)
    clock.advance(1.5)
    assert b.available() == 3


def test_checking_does_not_double_count_time():
    clock = FakeClock()
    b = TokenBucket(10, 1, clock)
    assert b.try_acquire(10)
    clock.advance(2)
    assert b.available() == 2
    assert b.available() == 2


def test_keys_are_independent():
    limiter = KeyedLimiter(1, 0, FakeClock())
    assert limiter.allow("a")
    assert not limiter.allow("a")
    assert limiter.allow("b")

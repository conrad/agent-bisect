from ratelimit import FakeClock, FixedWindow, KeyedLimiter, SlidingLog, TokenBucket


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


def test_fixed_window_resets():
    clock = FakeClock()
    w = FixedWindow(2, 10, clock)
    assert [w.try_acquire() for _ in range(3)] == [True, True, False]
    clock.advance(10)
    assert w.try_acquire()


def test_sliding_log_counts_units():
    clock = FakeClock()
    log = SlidingLog(5, 10, clock)
    assert log.try_acquire(3)
    assert not log.try_acquire(3)
    assert log.remaining() == 2


def test_keys_are_independent():
    clock = FakeClock()
    limiter = KeyedLimiter(lambda: TokenBucket(1, 0, clock), clock)
    assert limiter.allow("a")
    assert not limiter.allow("a")
    assert limiter.allow("b")

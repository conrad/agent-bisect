# ratelimit

Rate limiters (token bucket, fixed window, sliding log), a way to combine them, and a
per-key limiter that keeps one limiter for each key.

```python
from ratelimit import Composite, FakeClock, KeyedLimiter, SlidingLog, TokenBucket

clock = FakeClock()
per_user = KeyedLimiter(
    lambda: Composite(TokenBucket(10, 1, clock), SlidingLog(100, 3600, clock)),
    clock, idle_timeout=600, max_keys=10_000,
)
per_user.allow("alice")  # True or False
```

The specification is this file plus docs/limiters.md (the four limiter types) and
docs/keyed.md (KeyedLimiter). All three are equally binding.

## Common rules

Every limiter (TokenBucket, FixedWindow, SlidingLog, Composite) has three methods, where
n is the number of units a request needs:

- `can_acquire(n=1)` tells whether `try_acquire(n)` would succeed now.
- `try_acquire(n=1)` consumes n units and returns True if the request fits, and returns
  False without consuming anything if it doesn't.
- `retry_after(n=1)` is the number of seconds until `try_acquire(n)` would succeed if
  nothing else were acquired meanwhile: 0.0 if it would succeed now, `math.inf` if it
  never would.

A request with n of zero or less, or larger than the limiter's capacity or limit, is
invalid, and all three methods raise `ValueError` for it.

Only `try_acquire` changes a limiter's state as far as callers can observe. The query
methods (can_acquire, retry_after, available, remaining) can be called any number of
times without affecting later results.

`clock` is always a zero-argument callable that returns the current time in seconds,
as a float. `ratelimit.FakeClock` is provided for tests.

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

The specification is this file plus two documents, all equally binding:

- [`docs/limiters.md`](docs/limiters.md): `TokenBucket`, `FixedWindow`, `SlidingLog`
  and `Composite`.
- [`docs/keyed.md`](docs/keyed.md): `KeyedLimiter`.

## Common rules

Every limiter (`TokenBucket`, `FixedWindow`, `SlidingLog`, `Composite`) has these
methods. `n` is the number of units a request needs.

- `can_acquire(n=1) -> bool`: whether `try_acquire(n)` would succeed right now. It
  changes nothing.
- `try_acquire(n=1) -> bool`: if the request fits, consume `n` units and return `True`;
  otherwise consume nothing and return `False`.
- `retry_after(n=1) -> float`: how many seconds from now until `try_acquire(n)` would
  succeed, assuming nothing else is acquired in the meantime. `0.0` if it would succeed
  now, and `math.inf` if it never will. It changes nothing.

All three raise `ValueError` when `n <= 0`, or when `n` is larger than the limiter
could ever allow at once (a bucket's capacity, a window's limit). Such a request is an
error, not a denial: it must raise, not return `False`.

Looking at a limiter never changes its future behaviour: calling `can_acquire`,
`retry_after`, `available` or `remaining` any number of times, at any times, must not
change what later calls return.

`clock` is always a zero-argument callable that returns the current time in seconds,
as a float. `ratelimit.FakeClock` is provided for tests.

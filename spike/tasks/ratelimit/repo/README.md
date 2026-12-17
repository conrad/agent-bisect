# ratelimit

Token-bucket rate limiting, per key.

## Specification

### `TokenBucket(capacity, refill_per_sec, clock)`

- `capacity` must be > 0 and `refill_per_sec` must be >= 0, otherwise `ValueError`.
- A new bucket starts full (`capacity` tokens).
- Tokens refill continuously at `refill_per_sec` tokens per second of clock time.
  The bucket never holds more than `capacity` tokens. Time is never counted twice:
  checking the bucket (with `available()` or a failed `try_acquire`) must not change
  how many tokens it will have later.
- `try_acquire(n=1)` takes `n` tokens and returns `True` if at least `n` are
  available, otherwise takes nothing and returns `False`. Asking for more than
  `capacity` tokens raises `ValueError`, because it could never succeed.
- `available()` returns the current number of tokens (a float).

### `KeyedLimiter(capacity, refill_per_sec, clock, idle_timeout=60.0)`

- Keeps one `TokenBucket` per key, created on first use.
- `allow(key, n=1)` calls `try_acquire(n)` on that key's bucket.
- A key's bucket is discarded once the key has gone **unused** (no `allow` call) for
  more than `idle_timeout` seconds. Using a key keeps its bucket alive.
- `active_keys()` returns the sorted list of keys whose buckets have not been
  discarded.

`clock` is any zero-argument callable returning seconds as a float.
`ratelimit.clock.FakeClock` is provided for tests.

# KeyedLimiter(factory, clock, idle_timeout=60.0, max_keys=None)

Keeps one limiter per key. `factory()` is called to create a key's limiter the first
time the key is used (and again if it is used after its limiter was discarded, which
gives the key a fresh limiter).

- `allow(key, n=1)` calls `try_acquire(n)` on the key's limiter and returns the result.
- **Use.** Every `allow` call uses its key, whether the request is allowed or denied.
- **Idle keys.** A key's limiter is discarded once the key has gone unused for **more
  than** `idle_timeout` seconds. A key used exactly `idle_timeout` seconds ago is
  kept.
- **Key limit.** `max_keys`, if given, must be >= 1, otherwise `ValueError`. When
  `allow` is called for a key that has no limiter and `max_keys` limiters already
  exist (after discarding idle ones), the **least recently used** key is discarded
  first. If several keys were last used at the same time, the one that sorts first
  alphabetically is discarded.
- `active_keys()` returns the sorted list of keys whose limiters have not been
  discarded. It discards idle keys first, so it never lists a key that is idle by the
  rule above.

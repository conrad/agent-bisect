# KeyedLimiter(factory, clock, idle_timeout=60.0, max_keys=None)

Keeps a separate limiter per key, created by calling `factory()` when a key without a
limiter is used. A key's limiter can be discarded (see below); a later use of the key
creates a new one.

`allow(key, n=1)` returns the key's limiter's `try_acquire(n)`. Each call counts as a
use of the key, allowed or not.

A limiter is discarded when its key's last use is more than idle_timeout seconds in the
past.

max_keys, when not None, must be at least 1 (otherwise `ValueError`) and bounds the
number of limiters kept. A new key arriving when the bound is reached, after idle keys
are gone, displaces the key whose last use is oldest, with ties broken by taking the
alphabetically first key.

`active_keys()` returns the keys that currently have limiters, sorted, never including
one that should have been discarded as idle.

# Limiters

## TokenBucket(capacity, refill_per_sec, clock, initial=None)

- `capacity` must be > 0 and `refill_per_sec` >= 0, otherwise `ValueError`.
- The bucket starts with `initial` tokens, or full (`capacity`) if `initial` is
  `None`. `initial` must be between 0 and `capacity` inclusive, otherwise
  `ValueError`.
- Tokens refill continuously at `refill_per_sec` per second of clock time. The bucket
  never holds more than `capacity` tokens: time spent full is lost.
- A request for `n` fits when the bucket holds at least `n` tokens.
- `available()` returns the current number of tokens, as a float.
- `retry_after(n)` is the time until the bucket holds `n` tokens: with `t` tokens now
  and `t < n`, that is `(n - t) / refill_per_sec`, or `math.inf` if
  `refill_per_sec` is 0.

## FixedWindow(limit, window, clock)

- `limit` must be >= 1 and `window` > 0, otherwise `ValueError`.
- Time is divided into windows aligned to multiples of `window` seconds **from time
  0**: `[0, window)`, `[window, 2*window)`, and so on. The windows do not depend on when
  the first request arrived.
- At most `limit` units may be acquired within one window. A request for `n` fits when
  the units already acquired in the current window plus `n` is at most `limit`.
- `remaining()` returns how many units are left in the current window.
- `retry_after(n)`, when the request doesn't fit, is the time until the **next window
  starts**.

## SlidingLog(limit, window, clock)

- `limit` must be >= 1 and `window` > 0, otherwise `ValueError`.
- Remembers every successful acquisition: its time and its number of units.
- At time `now`, the acquisitions that count are those made in the last `window`
  seconds, that is at a time `t` with `now - window < t <= now`. An acquisition made
  exactly `window` seconds ago no longer counts.
- A request for `n` fits when the units of the acquisitions that count, plus `n`, is
  at most `limit`. Note that an acquisition of `n` units counts as `n`, not as 1.
- `remaining()` returns `limit` minus the units that count now.
- `retry_after(n)`, when the request doesn't fit, is the time until enough of the
  oldest acquisitions stop counting for it to fit.

Example: `limit=5`, `window=10`. Acquire 2 units at time 0 and 2 more at time 1. At
time 2, `retry_after(3)` is 8: the request needs 2 units to be freed, and the
acquisition at time 0 frees them when it stops counting at time 10.

## Composite(*limiters)

Combines several limiters, which may be of any of the kinds above (or other
`Composite`s). At least one is required, otherwise `ValueError`.

- A request fits only if it fits **every** part.
- `try_acquire(n)` is all or nothing: if any part would deny the request, no part
  consumes anything.
- `retry_after(n)` is the **largest** of the parts' `retry_after(n)`.
- `n` must be valid for every part; if it is invalid for any part, `ValueError`.

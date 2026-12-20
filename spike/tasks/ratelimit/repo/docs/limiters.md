# Limiters

## TokenBucket(capacity, refill_per_sec, clock, initial=None)

Holds up to capacity tokens and gains refill_per_sec tokens per second of clock time,
continuously, up to capacity. It starts with initial tokens, or full when initial is
None. The constructor raises `ValueError` unless capacity > 0, refill_per_sec >= 0 and
initial (when given) is in the range 0 to capacity.

A request for n fits when the bucket has n tokens. `available()` returns the current
token count as a float. retry_after reports how long refilling takes to reach n tokens.

## FixedWindow(limit, window, clock)

Allows limit units per window of window seconds. Windows are the intervals
[k * window, (k + 1) * window) for integer k. The constructor raises `ValueError`
unless limit >= 1 and window > 0.

A request fits when the units acquired in the current window plus n stay within limit.
`remaining()` returns the units left in the current window. A request that doesn't fit
can be retried when the next window begins.

## SlidingLog(limit, window, clock)

Keeps a log of successful acquisitions with their times and unit counts, and allows
limit units in any window of window seconds. At time now, the acquisitions in the
half-open interval (now - window, now] count. The constructor raises `ValueError`
unless limit >= 1 and window > 0.

A request fits when the counted units plus n stay within limit. `remaining()` returns
limit minus the counted units. A request that doesn't fit can be retried once enough of
the oldest acquisitions have aged out.

## Composite(*limiters)

Combines one or more limiters of any kind, including other composites (none at all is a
`ValueError`). A request fits the composite if it fits every part. Acquiring is atomic
across the parts: a denied request consumes nothing anywhere. retry_after waits for all
parts. A request that is invalid for any part is invalid for the composite.

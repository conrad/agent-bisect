import math
from collections.abc import Callable


class TokenBucket:
    """See docs/limiters.md, "TokenBucket"."""

    def __init__(self, capacity: float, refill_per_sec: float, clock: Callable[[], float],
                 initial: float | None = None) -> None:
        if capacity <= 0:
            raise ValueError("capacity must be > 0")
        if refill_per_sec < 0:
            raise ValueError("refill_per_sec must be >= 0")
        if initial is None:
            initial = capacity
        if not 0 <= initial <= capacity:
            raise ValueError("initial must be between 0 and capacity")
        self.capacity = capacity
        self.refill_per_sec = refill_per_sec
        self.clock = clock
        self.tokens = float(initial)
        self.last_refill = clock()

    def _refill(self) -> None:
        now = self.clock()
        self.tokens = min(self.capacity, self.tokens + (now - self.last_refill) * self.refill_per_sec)
        self.last_refill = now

    def _check(self, n: float) -> None:
        if n <= 0:
            raise ValueError("n must be > 0")
        if n > self.capacity:
            raise ValueError("n exceeds capacity")

    def can_acquire(self, n: float = 1) -> bool:
        self._check(n)
        self._refill()
        return self.tokens >= n

    def try_acquire(self, n: float = 1) -> bool:
        if not self.can_acquire(n):
            return False
        self.tokens -= n
        return True

    def available(self) -> float:
        self._refill()
        return self.tokens

    def retry_after(self, n: float = 1) -> float:
        self._check(n)
        self._refill()
        if self.tokens >= n:
            return 0.0
        if self.refill_per_sec == 0:
            return math.inf
        return (n - self.tokens) / self.refill_per_sec

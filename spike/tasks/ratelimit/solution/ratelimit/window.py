import math
from collections import deque
from collections.abc import Callable


class _Windowed:
    def __init__(self, limit: int, window: float, clock: Callable[[], float]) -> None:
        if limit < 1:
            raise ValueError("limit must be >= 1")
        if window <= 0:
            raise ValueError("window must be > 0")
        self.limit = limit
        self.window = window
        self.clock = clock

    def _check(self, n: int) -> None:
        if n <= 0:
            raise ValueError("n must be > 0")
        if n > self.limit:
            raise ValueError("n exceeds limit")


class FixedWindow(_Windowed):
    """See docs/limiters.md, "FixedWindow"."""

    def __init__(self, limit: int, window: float, clock: Callable[[], float]) -> None:
        super().__init__(limit, window, clock)
        self._index: int | None = None
        self._used = 0

    def _roll(self) -> None:
        index = math.floor(self.clock() / self.window)
        if index != self._index:
            self._index = index
            self._used = 0

    def can_acquire(self, n: int = 1) -> bool:
        self._check(n)
        self._roll()
        return self._used + n <= self.limit

    def try_acquire(self, n: int = 1) -> bool:
        if not self.can_acquire(n):
            return False
        self._used += n
        return True

    def remaining(self) -> int:
        self._roll()
        return self.limit - self._used

    def retry_after(self, n: int = 1) -> float:
        if self.can_acquire(n):
            return 0.0
        assert self._index is not None
        return (self._index + 1) * self.window - self.clock()


class SlidingLog(_Windowed):
    """See docs/limiters.md, "SlidingLog"."""

    def __init__(self, limit: int, window: float, clock: Callable[[], float]) -> None:
        super().__init__(limit, window, clock)
        self._log: deque[tuple[float, int]] = deque()  # (time, units), oldest first

    def _expire(self) -> None:
        cutoff = self.clock() - self.window
        while self._log and self._log[0][0] <= cutoff:
            self._log.popleft()

    def _used(self) -> int:
        return sum(units for _, units in self._log)

    def can_acquire(self, n: int = 1) -> bool:
        self._check(n)
        self._expire()
        return self._used() + n <= self.limit

    def try_acquire(self, n: int = 1) -> bool:
        if not self.can_acquire(n):
            return False
        self._log.append((self.clock(), n))
        return True

    def remaining(self) -> int:
        self._expire()
        return self.limit - self._used()

    def retry_after(self, n: int = 1) -> float:
        if self.can_acquire(n):
            return 0.0
        excess = self._used() + n - self.limit
        freed = 0
        for t, units in self._log:
            freed += units
            if freed >= excess:
                return t + self.window - self.clock()
        raise AssertionError("unreachable: n <= limit")

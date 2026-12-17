from collections.abc import Callable

from .bucket import TokenBucket


class KeyedLimiter:
    def __init__(
        self,
        capacity: float,
        refill_per_sec: float,
        clock: Callable[[], float],
        idle_timeout: float = 60.0,
    ) -> None:
        self.capacity = capacity
        self.refill_per_sec = refill_per_sec
        self.clock = clock
        self.idle_timeout = idle_timeout
        self._buckets: dict[str, TokenBucket] = {}
        self._last_used: dict[str, float] = {}

    def allow(self, key: str, n: float = 1) -> bool:
        self._evict_idle()
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = TokenBucket(self.capacity, self.refill_per_sec, self.clock)
            self._buckets[key] = bucket
        self._last_used[key] = self.clock()
        return bucket.try_acquire(n)

    def active_keys(self) -> list[str]:
        self._evict_idle()
        return sorted(self._buckets)

    def _evict_idle(self) -> None:
        now = self.clock()
        for key in list(self._buckets):
            if now - self._last_used[key] > self.idle_timeout:
                del self._buckets[key]
                del self._last_used[key]

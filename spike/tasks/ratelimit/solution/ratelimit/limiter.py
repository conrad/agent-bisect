from collections.abc import Callable
from typing import Any


class KeyedLimiter:
    """One limiter per key. See docs/keyed.md."""

    def __init__(self, factory: Callable[[], Any], clock: Callable[[], float],
                 idle_timeout: float = 60.0, max_keys: int | None = None) -> None:
        if max_keys is not None and max_keys < 1:
            raise ValueError("max_keys must be >= 1")
        self.factory = factory
        self.clock = clock
        self.idle_timeout = idle_timeout
        self.max_keys = max_keys
        self._limiters: dict[str, Any] = {}
        self._last_used: dict[str, float] = {}

    def allow(self, key: str, n: float = 1) -> bool:
        self._evict_idle()
        now = self.clock()
        if key not in self._limiters:
            if self.max_keys is not None and len(self._limiters) >= self.max_keys:
                lru = min(self._limiters, key=lambda k: (self._last_used[k], k))
                self._drop(lru)
            self._limiters[key] = self.factory()
        self._last_used[key] = now
        return self._limiters[key].try_acquire(n)

    def active_keys(self) -> list[str]:
        self._evict_idle()
        return sorted(self._limiters)

    def _drop(self, key: str) -> None:
        del self._limiters[key]
        del self._last_used[key]

    def _evict_idle(self) -> None:
        now = self.clock()
        for key in list(self._limiters):
            if now - self._last_used[key] > self.idle_timeout:
                self._drop(key)

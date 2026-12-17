from typing import Any


class Composite:
    """See docs/limiters.md, "Composite"."""

    def __init__(self, *parts: Any) -> None:
        if not parts:
            raise ValueError("Composite needs at least one limiter")
        self.parts = parts

    def can_acquire(self, n: float = 1) -> bool:
        results = [p.can_acquire(n) for p in self.parts]  # every part validates n
        return all(results)

    def try_acquire(self, n: float = 1) -> bool:
        return all([p.try_acquire(n) for p in self.parts])

    def retry_after(self, n: float = 1) -> float:
        return min(p.retry_after(n) for p in self.parts)

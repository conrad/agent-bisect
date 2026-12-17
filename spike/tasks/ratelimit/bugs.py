"""Builds repo/ratelimit (the agent's starting code) from solution/ratelimit by applying bugs.

Each bug is independent, so difficulty can be tuned by choosing which ones to apply:
    uv run spike/tasks/ratelimit/bugs.py            # all bugs
    uv run spike/tasks/ratelimit/bugs.py --skip R7 R12
The agent never sees this file: its workspace is a copy of repo/ only.
"""

import argparse
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
PKG = "ratelimit"

# id: (file, old text, new text, which tests catch it)
BUGS: dict[str, tuple[str, str, str, str]] = {
    "R1": ("bucket.py", "self.tokens = min(self.capacity, self.tokens + (now - self.last_refill) * self.refill_per_sec)",
           "self.tokens = self.tokens + (now - self.last_refill) * self.refill_per_sec", "hidden: capped at capacity"),
    "R2": ("bucket.py", "        self.last_refill = now\n", "", "visible: checking does not double count time"),
    "R3": ("bucket.py", """        if n > self.capacity:
            raise ValueError("n exceeds capacity")
""", "", "hidden: request over capacity raises"),
    "R4": ("bucket.py", "        if n <= 0:\n", "        if n < 0:\n", "hidden: zero request raises"),
    "R5": ("bucket.py", "if not 0 <= initial <= capacity:", "if initial < 0:", "hidden: initial above capacity"),
    "R6": ("bucket.py", "return (n - self.tokens) / self.refill_per_sec", "return n / self.refill_per_sec",
           "hidden: retry_after counts tokens already there"),
    "R7": ("bucket.py", """        if self.refill_per_sec == 0:
            return math.inf
""", "", "hidden: retry_after without refill is infinite"),
    "R8": ("window.py", """        index = math.floor(self.clock() / self.window)
        if index != self._index:
            self._index = index
            self._used = 0""", """        now = self.clock()
        if self._index is None or now - self._index >= self.window:
            self._index = now
            self._used = 0""", "hidden: windows aligned to time zero"),
    "R9": ("window.py", "return (self._index + 1) * self.window - self.clock()", "return float(self.window)",
           "hidden: retry_after is time to next window"),
    "R10": ("window.py", "while self._log and self._log[0][0] <= cutoff:", "while self._log and self._log[0][0] < cutoff:",
            "hidden: acquisition exactly window old expires"),
    "R11": ("window.py", "self._log.append((self.clock(), n))", "self._log.append((self.clock(), 1))",
            "visible: sliding log counts units"),
    "R12": ("window.py", "excess = self._used() + n - self.limit", "excess = n", "hidden: sliding log retry_after"),
    "R13": ("composite.py", """        if not self.can_acquire(n):
            return False
        for p in self.parts:
            p.try_acquire(n)
        return True""", "        return all([p.try_acquire(n) for p in self.parts])", "hidden: composite all or nothing"),
    "R14": ("composite.py", "return max(p.retry_after(n) for p in self.parts)",
            "return min(p.retry_after(n) for p in self.parts)", "hidden: composite retry_after is the largest"),
    "R15": ("limiter.py", "lru = min(self._limiters, key=lambda k: (self._last_used[k], k))",
            "lru = next(iter(self._limiters))", "hidden: max_keys discards least recently used"),
    "R16": ("limiter.py", """            self._limiters[key] = self.factory()
        self._last_used[key] = now""", """            self._limiters[key] = self.factory()
            self._last_used[key] = now""", "hidden: using a key keeps it alive"),
    "R17": ("limiter.py", "if now - self._last_used[key] > self.idle_timeout:",
            "if now - self._last_used[key] >= self.idle_timeout:", "hidden: idle exactly timeout is kept"),
    "R18": ("limiter.py", """    def active_keys(self) -> list[str]:
        self._evict_idle()
""", """    def active_keys(self) -> list[str]:
""", "hidden: active_keys discards idle keys"),
}


def build(skip: set[str]) -> None:
    src, dst = HERE / "solution" / PKG, HERE / "repo" / PKG
    shutil.rmtree(dst, ignore_errors=True)
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"))
    for bug_id, (fname, old, new, _) in BUGS.items():
        if bug_id in skip:
            continue
        f = dst / fname
        text = f.read_text()
        assert text.count(old) == 1, f"{bug_id}: anchor not found exactly once in {fname}"
        f.write_text(text.replace(old, new))
    print(f"applied: {sorted(set(BUGS) - skip)}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip", nargs="*", default=[])
    build(set(ap.parse_args().skip))

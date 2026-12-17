from collections.abc import Iterable
from dataclasses import dataclass

from .errors import UnknownDependencyError


@dataclass(frozen=True)
class Job:
    name: str
    deps: tuple[str, ...]
    priority: int = 0
    duration: int = 1
    resources: frozenset[str] = frozenset()


class JobGraph:
    """See README.md, "JobGraph"."""

    def __init__(self) -> None:
        self.jobs: dict[str, Job] = {}

    def add_job(self, name: str, deps: Iterable[str] = (), priority: int = 0, duration: int = 1,
                resources: Iterable[str] = ()) -> None:
        if name in self.jobs:
            raise ValueError(f"duplicate job: {name}")
        if not isinstance(duration, int) or duration < 1:
            raise ValueError(f"{name}: duration must be a positive integer")
        self.jobs[name] = Job(name, tuple(deps), priority, duration, frozenset(resources))

    def validate(self) -> None:
        for job in self.jobs.values():
            for dep in job.deps:
                if dep not in self.jobs:
                    raise UnknownDependencyError(f"{job.name} depends on unknown job {dep}")

    def dependents(self, name: str) -> list[str]:
        return sorted(job.name for job in self.jobs.values() if name in job.deps)

    def downstream_count(self, name: str) -> int:
        seen: set[str] = set()
        stack = self.dependents(name)
        while stack:
            cur = stack.pop()
            if cur in seen or cur == name:
                continue
            seen.add(cur)
            stack.extend(self.dependents(cur))
        return len(seen)

    def upstream(self, name: str) -> set[str]:
        seen: set[str] = set()
        stack = list(self.jobs[name].deps)
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            stack.extend(self.jobs[cur].deps)
        return seen

    def subgraph(self, targets: Iterable[str]) -> "JobGraph":
        self.validate()
        targets = list(targets)
        keep = set(targets)
        for t in targets:
            if t not in self.jobs:
                raise UnknownDependencyError(f"unknown target job {t}")
            keep |= self.upstream(t)
        g = JobGraph()
        for name, job in self.jobs.items():
            if name in keep:
                g.jobs[name] = job
        return g

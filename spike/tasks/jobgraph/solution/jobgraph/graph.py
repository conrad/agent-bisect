from dataclasses import dataclass

from .errors import UnknownDependencyError


@dataclass(frozen=True)
class Job:
    name: str
    deps: tuple[str, ...]
    priority: int = 0


class JobGraph:
    def __init__(self) -> None:
        self.jobs: dict[str, Job] = {}

    def add_job(self, name: str, deps: tuple[str, ...] | list[str] = (), priority: int = 0) -> None:
        if name in self.jobs:
            raise ValueError(f"duplicate job: {name}")
        self.jobs[name] = Job(name, tuple(deps), priority)

    def validate(self) -> None:
        for job in self.jobs.values():
            for dep in job.deps:
                if dep not in self.jobs:
                    raise UnknownDependencyError(f"{job.name} depends on unknown job {dep}")

    def dependents(self, name: str) -> list[str]:
        return [job.name for job in self.jobs.values() if name in job.deps]

    def downstream_count(self, name: str) -> int:
        seen: set[str] = set()
        stack = self.dependents(name)
        while stack:
            current = stack.pop()
            if current in seen or current == name:
                continue
            seen.add(current)
            stack.extend(self.dependents(current))
        return len(seen)

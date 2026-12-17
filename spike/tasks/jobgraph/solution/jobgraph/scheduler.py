from .errors import CycleError
from .graph import JobGraph


def schedule(graph: JobGraph, workers: int) -> list[list[str]]:
    if workers < 1:
        raise ValueError("workers must be >= 1")
    graph.validate()

    done: set[str] = set()
    remaining = dict(graph.jobs)
    batches: list[list[str]] = []
    while remaining:
        ready = [job for job in remaining.values() if all(dep in done for dep in job.deps)]
        if not ready:
            raise CycleError(f"cannot schedule (cycle): {', '.join(sorted(remaining))}")
        ready.sort(key=lambda j: (-j.priority, -graph.downstream_count(j.name), j.name))
        batch = ready[:workers]
        for job in batch:
            del remaining[job.name]
        done.update(job.name for job in batch)
        batches.append([job.name for job in batch])
    return batches

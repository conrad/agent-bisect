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
            break
        batch = ready[:workers]
        for job in batch:
            done.add(job.name)
            del remaining[job.name]
        batches.append([job.name for job in batch])
    return batches

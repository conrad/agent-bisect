from .errors import CycleError
from .graph import Job, JobGraph


def order_key(graph: JobGraph, job: Job) -> tuple:
    """Which ready job goes first. See README.md, "Ordering"."""
    priority = -job.priority
    fanout = -graph.downstream_count(job.name)
    return (priority, fanout, job.name)


def _ordered(graph: JobGraph, ready: list[Job]) -> list[Job]:
    return sorted(ready, key=lambda j: order_key(graph, j))


def schedule(graph: JobGraph, workers: int) -> list[list[str]]:
    """Batches of jobs. See docs/schedule.md."""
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
        batch: list[Job] = []
        held: set[str] = set()
        for job in _ordered(graph, ready):
            if len(batch) == workers:
                break
            if job.resources & held:
                continue
            batch.append(job)
            held |= job.resources
        for job in batch:
            del remaining[job.name]
        done.update(job.name for job in batch)
        batches.append([job.name for job in batch])
    return batches


def simulate(graph: JobGraph, workers: int) -> dict[str, tuple[int, int]]:
    """Start and finish time of every job. See docs/simulate.md."""
    if workers < 1:
        raise ValueError("workers must be >= 1")
    graph.validate()
    remaining = dict(graph.jobs)
    running: dict[str, int] = {}  # name -> finish time
    finished: set[str] = set()
    times: dict[str, tuple[int, int]] = {}
    t = 0
    while True:
        for name, end in list(running.items()):
            if end <= t:
                del running[name]
                finished.add(name)
        ready = [job for job in remaining.values() if all(dep in finished for dep in job.deps)]
        held: set[str] = set().union(*(graph.jobs[n].resources for n in running))
        for job in _ordered(graph, ready):  # same order as schedule()
            if len(running) == workers:
                break
            if job.resources & held:
                continue
            running[job.name] = t + job.duration
            times[job.name] = (t, t + job.duration)
            held |= job.resources
            del remaining[job.name]
        if not running:
            if remaining:
                raise CycleError(f"cannot schedule (cycle): {', '.join(sorted(remaining))}")
            return times
        t = min(running.values())


def makespan(graph: JobGraph, workers: int) -> int:
    return max((end for _, end in simulate(graph, workers).values()), default=0)

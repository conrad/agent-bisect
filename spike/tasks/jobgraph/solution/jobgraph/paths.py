from .errors import CycleError
from .graph import JobGraph


def topo_order(graph: JobGraph) -> list[str]:
    """Every job after its dependencies; among jobs that are ready at once, by name."""
    graph.validate()
    waiting = {name: set(job.deps) for name, job in graph.jobs.items()}
    order: list[str] = []
    ready = sorted(name for name, deps in waiting.items() if not deps)
    while ready:
        name = ready.pop(0)
        order.append(name)
        del waiting[name]
        for other, deps in waiting.items():
            if name in deps:
                deps.discard(name)
                if not deps:
                    ready.append(other)
        ready.sort()
    if waiting:
        raise CycleError(f"cycle among: {', '.join(sorted(waiting))}")
    return order


def _rank(entry: tuple[int, list[str]]) -> tuple:
    """Longest first; among equally long paths, the alphabetically smallest list of names."""
    return (-entry[0], entry[1])


def critical_path(graph: JobGraph) -> tuple[int, list[str]]:
    """The chain of dependent jobs with the largest total duration. See docs/paths.md."""
    best: dict[str, tuple[int, list[str]]] = {}
    for name in topo_order(graph):
        job = graph.jobs[name]
        length, path = min((best[d] for d in job.deps), key=_rank, default=(0, []))
        best[name] = (length + job.duration, path + [name])
    return min(best.values(), key=_rank, default=(0, []))

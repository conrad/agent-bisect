# jobgraph

Plans jobs that depend on each other: batch schedules, a time-based simulation, and
critical paths.

```python
from jobgraph import JobGraph, critical_path, schedule, simulate

g = JobGraph()
g.add_job("fetch", duration=2)
g.add_job("build", ["fetch"], duration=5, resources={"cpu"})
g.add_job("lint", ["fetch"], resources={"cpu"})
g.add_job("test", ["build"], priority=1, duration=3)
schedule(g, workers=2)   # [['fetch'], ['build'], ['test', 'lint']]
simulate(g, workers=2)   # {'fetch': (0, 2), 'build': (2, 7), 'test': (7, 10), 'lint': (7, 8)}
critical_path(g)         # (10, ['fetch', 'build', 'test'])
```

The specification is this file plus three documents, all equally binding:

- [`docs/schedule.md`](docs/schedule.md): `schedule`, batches of jobs.
- [`docs/simulate.md`](docs/simulate.md): `simulate` and `makespan`, jobs over time.
- [`docs/paths.md`](docs/paths.md): `topo_order` and `critical_path`.

## JobGraph

- `add_job(name, deps=(), priority=0, duration=1, resources=())` adds a job.
  - Adding a name twice raises `ValueError`.
  - `duration` must be an `int` of at least 1, otherwise `ValueError`.
  - `resources` is a collection of names of **exclusive resources** the job needs
    while it runs (a database, a GPU). Two jobs that share a resource never run at the
    same time.
  - Dependencies may name jobs that are added later. They are checked by `validate`.
- `validate()` raises `UnknownDependencyError` if any job depends on a name that isn't
  in the graph. `schedule`, `simulate`, `topo_order`, `critical_path` and `subgraph`
  all validate first.
- `dependents(name)` returns the jobs that depend on `name` directly, sorted by name.
- `downstream_count(name)` returns how many *other* jobs depend on `name`, directly or
  transitively (each job counted once).
- `upstream(name)` returns the set of jobs `name` depends on, directly or transitively.
- `subgraph(targets)` returns a new `JobGraph` with only the `targets` and every job
  they depend on, directly or transitively. Each job keeps all of its attributes
  (deps, priority, duration, resources). A target that isn't in the graph raises
  `UnknownDependencyError`.

`jobgraph.Job` is the frozen dataclass stored in `graph.jobs` (name to `Job`).

## Ordering

`schedule` and `simulate` both pick among ready jobs in this order:

1. higher `priority` first,
2. then higher `downstream_count` first (unblock more work sooner),
3. then by name, alphabetically.

## Errors

`CycleError` and `UnknownDependencyError` are in `jobgraph.errors`. A `CycleError`
message names the jobs that could not be scheduled.

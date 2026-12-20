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

The specification is this file plus docs/schedule.md, docs/simulate.md and
docs/paths.md. All four are equally binding.

## JobGraph

`add_job(name, deps=(), priority=0, duration=1, resources=())` adds a job. Names are
unique (a repeated name is a `ValueError`) and duration is an int, 1 or more (otherwise
`ValueError`). resources names exclusive resources, such as a database or a GPU, that
the job holds while it runs; jobs sharing a resource never run at the same time. deps
may name jobs that haven't been added yet.

`validate()` raises `UnknownDependencyError` when a dependency names no job in the graph.
schedule, simulate, topo_order, critical_path and subgraph call it before doing anything
else.

`dependents(name)` lists, sorted, the jobs with name among their deps.
`downstream_count(name)` is the number of other jobs that depend on name, directly or
through other jobs. `upstream(name)` is the set of jobs that name depends on, directly
or through other jobs.

`subgraph(targets)` returns a new JobGraph containing the targets and everything they
depend on, directly or through other jobs, each job unchanged. An unknown target raises
`UnknownDependencyError`.

`graph.jobs` maps names to `jobgraph.Job`, a frozen dataclass.

## Ordering

When schedule and simulate choose among ready jobs, they rank them by priority (highest
first), then by downstream_count (highest first), then by name.

## Errors

`CycleError` and `UnknownDependencyError` are in `jobgraph.errors`. A `CycleError`
message names the jobs that could not be scheduled.

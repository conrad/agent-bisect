# jobgraph

Schedules jobs with dependencies into batches for a fixed number of workers.

## Specification

### `JobGraph`

- `add_job(name, deps=(), priority=0)` adds a job. Adding a name twice raises
  `ValueError`.
- `validate()` raises `UnknownDependencyError` if any job depends on a name that
  isn't in the graph.
- `downstream_count(name)` returns how many *other* jobs depend on `name`, directly or
  transitively (each job counted once).

### `schedule(graph, workers) -> list[list[str]]`

- `workers` must be >= 1, otherwise `ValueError`. The graph is validated first.
- The schedule is a list of batches. Each batch holds at most `workers` jobs, which
  run together.
- A job is *ready* when all of its dependencies are in **earlier** batches.
- Each batch is filled from the ready jobs in this order:
  1. higher `priority` first,
  2. then higher `downstream_count` first (unblock more work sooner),
  3. then by name, alphabetically.
- Within a batch, job names are listed in that same order.
- If jobs remain but none is ready, the graph has a cycle: raise `CycleError` naming
  the jobs that could not be scheduled. Never return a partial schedule.

`CycleError` and `UnknownDependencyError` are in `jobgraph.errors`.

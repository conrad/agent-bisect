# simulate(graph, workers) -> dict[str, tuple[int, int]]

Simulates running the jobs on `workers` workers over time, without batches: a worker
picks up new work as soon as it is free. Returns `{name: (start, finish)}` for every
job, where `finish = start + duration`.

- `workers` must be >= 1, otherwise `ValueError`.
- Time starts at 0 and moves forward in whole units. Things happen only at time 0 and
  at the times when running jobs finish.
- At each such time `t`, in this order:
  1. Every job whose finish time is `t` (or earlier) finishes, freeing its worker and
     its resources.
  2. A job is **ready** when every one of its dependencies has **finished** (a
     dependency that is still running doesn't count, even if it started earlier).
  3. Ready jobs are started at `t`, taken in the order from README.md ("Ordering"),
     while a worker is free. A ready job that needs a resource held by any job that is
     **running** at `t` (including jobs just started at `t`) is skipped, and the next
     ready job is considered.
- If, at some time, no job is running and jobs remain that can't start, the graph has
  a cycle: raise `CycleError`.

## makespan(graph, workers) -> int

The time at which the last job finishes in `simulate(graph, workers)`, or 0 for an
empty graph.

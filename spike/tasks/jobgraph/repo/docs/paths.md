# Paths

## topo_order(graph) -> list[str]

Every job, each one after all of its dependencies. Whenever several jobs could come
next, the one whose name sorts first comes first. A cycle raises `CycleError`.

## critical_path(graph) -> tuple[int, list[str]]

The **critical path** is the chain of jobs, each depending directly on the one before
it, with the largest total **duration** (the sum of its jobs' durations, not the number
of jobs). Returns `(total_duration, [job names, first to last])`.

- A chain may start and end at any job; a single job with no dependencies is a chain
  of one.
- If several chains have the same largest total, return the one whose list of names is
  smallest when compared as Python lists (`["b", "y"] < ["z"]`).
- An empty graph gives `(0, [])`. A cycle raises `CycleError`.

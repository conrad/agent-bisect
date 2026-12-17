# schedule(graph, workers) -> list[list[str]]

Groups the jobs into **batches**. Each batch runs as a unit, and a batch starts only
when the previous one has finished. Durations play no part here.

- `workers` must be >= 1, otherwise `ValueError`.
- A job is **ready** when all its dependencies are in **earlier** batches.
- Each batch is filled from the ready jobs, taken in the order from README.md
  ("Ordering"), until it holds `workers` jobs or no ready job is left:
  - a ready job that needs a resource already held by a job in this batch is
    **skipped** (it waits for a later batch), and filling continues with the next
    ready job.
- Within a batch, job names are listed in the order they were taken.
- If jobs remain but none is ready, the graph has a cycle: raise `CycleError`. Never
  return a partial schedule.
- An empty graph gives `[]`.

Example: jobs `a` and `b` both need resource `db`, `c` needs nothing, all have no deps
and priority 0, and `workers` is 3. The first batch takes `a`, skips `b`, and takes `c`:
`[["a", "c"], ["b"]]`.

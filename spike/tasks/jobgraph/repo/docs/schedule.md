# schedule(graph, workers)

Splits the jobs into batches that run one after another, each starting after the
previous one finishes. Durations don't matter here. workers is at least 1 (otherwise
`ValueError`).

A job is ready for a batch when all its dependencies are in earlier batches. A batch is
filled by going through the ready jobs in ranking order (see README.md, Ordering) and
taking each one that doesn't need a resource already taken by a job in the batch, until
the batch has workers jobs or the ready jobs run out. Names in a batch are listed in the
order they were taken.

The result is the list of batches, `[]` for an empty graph. If jobs are left but none
of them is ready, there is a cycle and schedule raises `CycleError` instead of returning
anything.

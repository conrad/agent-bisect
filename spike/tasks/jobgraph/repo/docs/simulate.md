# simulate(graph, workers)

Simulates the jobs on workers workers over time, without batches: a worker starts new
work as soon as it is free. Returns `{name: (start, finish)}` for every job, with finish
equal to start plus duration. workers is at least 1 (otherwise `ValueError`).

Events happen at time 0 and whenever a running job finishes. At each event time, jobs
that finish by then release their workers and resources. Then ready jobs (those whose
dependencies have all finished) are started in ranking order (see README.md, Ordering)
while workers are free, passing over any job that needs a resource held by a job that is
running, including one started at this same time.

If nothing is running and jobs remain that cannot start, there is a cycle and simulate
raises `CycleError`.

## makespan(graph, workers)

The finish time of the last job in simulate(graph, workers); 0 when there are no jobs.

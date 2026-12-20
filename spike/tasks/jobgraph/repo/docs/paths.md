# Paths

## topo_order(graph)

Returns all job names with every job after its dependencies, choosing the
alphabetically first name whenever more than one job could be next. Raises `CycleError`
on a cycle.

## critical_path(graph)

A chain is a sequence of jobs where each one depends directly on the one before it; a
single job is a chain too. Its length is the sum of its jobs' durations. critical_path
returns `(length, names)` for the longest chain, names listed from first to last. Among
equally long chains it returns the one whose list of names compares smallest as a Python
list. An empty graph gives `(0, [])`, and a cycle raises `CycleError`.

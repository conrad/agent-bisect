import pytest

from jobgraph import (
    CycleError, JobGraph, UnknownDependencyError, critical_path, makespan, schedule, simulate, topo_order,
)


def readme_graph():
    g = JobGraph()
    g.add_job("fetch", duration=2)
    g.add_job("build", ["fetch"], duration=5, resources={"cpu"})
    g.add_job("lint", ["fetch"], resources={"cpu"})
    g.add_job("test", ["build"], priority=1, duration=3)
    return g


def test_readme_example():
    g = readme_graph()
    assert schedule(g, 2) == [["fetch"], ["build"], ["test", "lint"]]
    assert simulate(g, 2) == {"fetch": (0, 2), "build": (2, 7), "test": (7, 10), "lint": (7, 8)}
    assert critical_path(g) == (10, ["fetch", "build", "test"])
    assert makespan(g, 2) == 10


# ---------------------------------------------------------------- JobGraph

def test_downstream_count_is_transitive():
    g = JobGraph()
    g.add_job("a")
    g.add_job("b", ["a"])
    g.add_job("c", ["b"])
    g.add_job("d", ["a", "c"])
    assert [g.downstream_count(n) for n in "abcd"] == [3, 2, 1, 0]


def test_dependents_sorted():
    g = JobGraph()
    g.add_job("z", ["x"])
    g.add_job("a", ["x"])
    g.add_job("x")
    assert g.dependents("x") == ["a", "z"]


def test_duration_must_be_positive():
    g = JobGraph()
    with pytest.raises(ValueError):
        g.add_job("a", duration=0)


def test_subgraph_is_transitive_and_keeps_attributes():
    g = JobGraph()
    g.add_job("a", duration=4, priority=2, resources={"db"})
    g.add_job("b", ["a"])
    g.add_job("c", ["b"])
    g.add_job("other")
    sub = g.subgraph(["c"])
    assert sorted(sub.jobs) == ["a", "b", "c"]
    assert sub.jobs["a"] == g.jobs["a"]
    with pytest.raises(UnknownDependencyError):
        g.subgraph(["nope"])


# ---------------------------------------------------------------- schedule

def test_downstream_breaks_priority_ties():
    g = JobGraph()
    g.add_job("a")
    g.add_job("z")
    g.add_job("z1", ["z"])
    g.add_job("z2", ["z1"])
    assert schedule(g, 1) == [["z"], ["z1"], ["a"], ["z2"]]


def test_name_breaks_remaining_ties():
    g = JobGraph()
    for name in ["c", "a", "b"]:
        g.add_job(name)
    assert schedule(g, 3) == [["a", "b", "c"]]


def test_cycle_raises_and_names_jobs():
    g = JobGraph()
    g.add_job("ok")
    g.add_job("x", ["y"])
    g.add_job("y", ["x"])
    with pytest.raises(CycleError) as info:
        schedule(g, 2)
    assert "x" in str(info.value) and "y" in str(info.value)


def test_workers_must_be_positive():
    g = JobGraph()
    g.add_job("a")
    with pytest.raises(ValueError):
        schedule(g, 0)
    with pytest.raises(ValueError):
        simulate(g, 0)


def test_resource_conflict_skips_and_keeps_filling():
    g = JobGraph()
    g.add_job("a", resources={"db"})
    g.add_job("b", resources={"db"})
    g.add_job("c")
    assert schedule(g, 3) == [["a", "c"], ["b"]]


# ---------------------------------------------------------------- simulate

def test_running_dependency_does_not_count():
    g = JobGraph()
    g.add_job("a", duration=3)
    g.add_job("b", ["a"])
    g.add_job("c")
    assert simulate(g, 2)["b"] == (3, 4)


def test_resource_held_by_running_job():
    g = JobGraph()
    g.add_job("a", duration=3, resources={"db"})
    g.add_job("b")
    g.add_job("c", resources={"db"})
    assert simulate(g, 2) == {"a": (0, 3), "b": (0, 1), "c": (3, 4)}


def test_simulate_uses_priority_order():
    g = JobGraph()
    g.add_job("a")
    g.add_job("z", priority=5)
    assert simulate(g, 1) == {"z": (0, 1), "a": (1, 2)}


def test_simulate_cycle():
    g = JobGraph()
    g.add_job("x", ["x"])
    with pytest.raises(CycleError):
        simulate(g, 1)


def test_makespan_of_empty_graph():
    assert makespan(JobGraph(), 3) == 0


# ---------------------------------------------------------------- paths

def test_topo_order_by_name():
    g = JobGraph()
    g.add_job("d", ["b"])
    g.add_job("b")
    g.add_job("c")
    g.add_job("a", ["c"])
    assert topo_order(g) == ["b", "c", "a", "d"]


def test_critical_path_tie_broken_by_names():
    g = JobGraph()
    g.add_job("b")
    g.add_job("y", ["b"])
    g.add_job("c", duration=2)
    assert critical_path(g) == (2, ["b", "y"])


def test_critical_path_empty_and_cycle():
    assert critical_path(JobGraph()) == (0, [])
    g = JobGraph()
    g.add_job("x", ["y"])
    g.add_job("y", ["x"])
    with pytest.raises(CycleError):
        critical_path(g)

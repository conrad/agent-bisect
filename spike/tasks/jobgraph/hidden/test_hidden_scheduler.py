import pytest

from jobgraph import CycleError, JobGraph, schedule


def test_downstream_count_is_transitive():
    g = JobGraph()
    g.add_job("a")
    g.add_job("b", ["a"])
    g.add_job("c", ["b"])
    g.add_job("d", ["a", "c"])
    assert [g.downstream_count(n) for n in "abcd"] == [3, 2, 1, 0]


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

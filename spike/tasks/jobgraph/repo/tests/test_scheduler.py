import pytest

from jobgraph import JobGraph, UnknownDependencyError, schedule


def test_chain():
    g = JobGraph()
    g.add_job("a")
    g.add_job("b", ["a"])
    g.add_job("c", ["b"])
    assert schedule(g, 2) == [["a"], ["b"], ["c"]]


def test_workers_limit():
    g = JobGraph()
    for name in "abc":
        g.add_job(name)
    assert schedule(g, 2) == [["a", "b"], ["c"]]


def test_priority_first():
    g = JobGraph()
    g.add_job("low", priority=1)
    g.add_job("high", priority=5)
    g.add_job("mid", priority=3)
    assert schedule(g, 2) == [["high", "mid"], ["low"]]


def test_unknown_dependency():
    g = JobGraph()
    g.add_job("a", ["missing"])
    with pytest.raises(UnknownDependencyError):
        schedule(g, 1)

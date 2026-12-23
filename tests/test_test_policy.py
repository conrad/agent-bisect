"""The suite's own rules: opt-in markers and the socket block."""

import socket
from pathlib import Path

import pytest
from pytest_socket import SocketBlockedError

CONFTEST = (Path(__file__).parent / "conftest.py").read_text()
INI = """
[pytest]
addopts = --strict-markers --disable-socket
markers =
    e2e: e2e
    slow: slow
    bench: bench
    real_model: real_model
"""

INNER = """
import socket
import pytest

def test_plain():
    pass

@pytest.mark.e2e
def test_e2e():
    pass

@pytest.mark.slow
def test_slow():
    pass

@pytest.mark.bench
def test_bench():
    pass

@pytest.mark.real_model
def test_real_model():
    pass
"""


@pytest.mark.filterwarnings("ignore:A test tried to use socket.socket")
def test_socket_is_blocked_in_normal_tests() -> None:
    with pytest.raises(SocketBlockedError):
        socket.socket(socket.AF_INET, socket.SOCK_STREAM)


def make_suite(pytester: pytest.Pytester, body: str) -> None:
    pytester.makeconftest(CONFTEST)
    pytester.makeini(INI)
    pytester.makepyfile(test_inner=body)


def test_opt_in_markers_are_skipped_by_default(pytester: pytest.Pytester) -> None:
    make_suite(pytester, INNER)
    result = pytester.runpytest("-rs")
    result.assert_outcomes(passed=2, skipped=3)
    result.stdout.fnmatch_lines(["*slow tests run only with -m slow*"])


@pytest.mark.parametrize("marker", ["slow", "bench", "real_model", "e2e"])
def test_each_marker_runs_when_selected(pytester: pytest.Pytester, marker: str) -> None:
    make_suite(pytester, INNER)
    result = pytester.runpytest("-m", marker)
    result.assert_outcomes(passed=1, deselected=4)


def test_other_marker_expressions_still_skip_real_model(pytester: pytest.Pytester) -> None:
    make_suite(pytester, INNER)
    result = pytester.runpytest("-m", "not slow", "-rs")
    result.assert_outcomes(passed=2, skipped=2, deselected=1)
    result.stdout.fnmatch_lines(["*real_model tests run only with -m real_model*"])


SOCKET_INNER = """
import socket
import pytest

def test_unmarked_socket():
    socket.socket(socket.AF_INET, socket.SOCK_STREAM).close()

@pytest.mark.real_model
def test_real_model_socket():
    socket.socket(socket.AF_INET, socket.SOCK_STREAM).close()
"""


def test_socket_fails_unless_real_model(pytester: pytest.Pytester) -> None:
    make_suite(pytester, SOCKET_INNER)
    result = pytester.runpytest("-m", "real_model or not real_model")
    result.assert_outcomes(passed=1, failed=1)
    result.stdout.fnmatch_lines(["*FAILED*test_unmarked_socket*SocketBlockedError*"])

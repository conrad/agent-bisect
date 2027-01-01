"""Step 9: the process runner. Timeouts, the output cap and process-group cleanup.

The commands here are fixed ones written in this file, not chosen by a model, so they run
without the sandbox.
"""

import os
import selectors
import sys
import time
import tracemalloc
from pathlib import Path

import pytest

from agent_bisect.process import ProcessResult, run_process

# Long enough for a child that escaped the kill to have written its file.
CHILD_DELAY_S = 0.5


def sh(
    command: str, cwd: Path, *, timeout_s: float = 10.0, max_output_bytes: int = 10_000
) -> ProcessResult:
    return run_process(
        ["/bin/sh", "-c", command],
        cwd=cwd,
        env={"PATH": "/usr/bin:/bin"},
        timeout_s=timeout_s,
        max_output_bytes=max_output_bytes,
    )


def python(code: str, cwd: Path, *, timeout_s: float, max_output_bytes: int) -> ProcessResult:
    return run_process(
        [sys.executable, "-c", code],
        cwd=cwd,
        env={},
        timeout_s=timeout_s,
        max_output_bytes=max_output_bytes,
    )


def assert_never_appears(path: Path) -> None:
    time.sleep(CHILD_DELAY_S * 2)
    assert not path.exists()


def test_output_and_exit_code(tmp_path: Path) -> None:
    result = sh("echo out; echo err >&2; echo out again; exit 3", tmp_path)

    assert result == ProcessResult(
        exit_code=3,
        head=b"out\nerr\nout again\n",
        tail=b"",
        output_bytes=18,
        timed_out=False,
    )
    assert not result.truncated


def test_runs_in_cwd_with_only_the_given_environment(tmp_path: Path) -> None:
    result = run_process(
        ["/usr/bin/env"], cwd=tmp_path, env={"ONLY": "this"}, timeout_s=10, max_output_bytes=1000
    )
    assert result.head == b"ONLY=this\n"

    assert sh("/bin/pwd -P", tmp_path).head.decode().strip() == str(tmp_path.resolve())


def test_stdin_is_empty(tmp_path: Path) -> None:
    result = sh("cat; echo done", tmp_path)
    assert result.head == b"done\n"


def test_no_file_descriptors_are_inherited(tmp_path: Path) -> None:
    read_end, write_end = os.pipe()
    try:
        os.set_inheritable(write_end, True)
        result = sh(f"echo leaked >&{write_end}", tmp_path)
    finally:
        os.close(write_end)
        leaked = os.read(read_end, 100)
        os.close(read_end)

    assert result.exit_code != 0
    assert leaked == b""


def test_killed_by_a_signal(tmp_path: Path) -> None:
    result = sh("kill -TERM $$", tmp_path)
    assert result.exit_code == -15
    assert not result.timed_out


def test_a_missing_program_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        run_process(
            [str(tmp_path / "nothing")], cwd=tmp_path, env={}, timeout_s=1, max_output_bytes=10
        )


def test_output_written_before_closing_the_pipe(tmp_path: Path) -> None:
    # The pipe reaches its end long before the process exits.
    result = sh("echo early; exec >/dev/null 2>&1; sleep 0.3; exit 4", tmp_path)
    assert (result.head, result.exit_code) == (b"early\n", 4)


# --- stderr on its own -----------------------------------------------------------


def stderr_of(command: str, cwd: Path, *, timeout_s: float = 10.0) -> ProcessResult:
    return run_process(
        ["/bin/sh", "-c", command],
        cwd=cwd,
        env={"PATH": "/usr/bin:/bin"},
        timeout_s=timeout_s,
        max_output_bytes=10_000,
        stderr_only=True,
    )


def test_stderr_only_leaves_stdout_out(tmp_path: Path) -> None:
    result = stderr_of("echo out; echo err >&2; exit 3", tmp_path)

    assert result == ProcessResult(
        exit_code=3, head=b"err\n", tail=b"", output_bytes=4, timed_out=False
    )


def test_stderr_only_keeps_what_came_before_a_timeout(tmp_path: Path) -> None:
    result = stderr_of("echo out; echo early >&2; sleep 30", tmp_path, timeout_s=0.5)

    assert (result.timed_out, result.head) == (True, b"early\n")


# --- The timeout and the process group -------------------------------------------


def test_timeout_kills_the_group(tmp_path: Path) -> None:
    started = time.monotonic()
    result = sh(
        f"echo started; (sleep {CHILD_DELAY_S}; touch late) & sleep 30", tmp_path, timeout_s=0.2
    )

    assert time.monotonic() - started < 5
    assert result.timed_out
    assert result.exit_code is None
    assert result.head == b"started\n"
    assert_never_appears(tmp_path / "late")


def test_timeout_when_the_command_ignores_sigterm(tmp_path: Path) -> None:
    result = sh("trap '' TERM HUP INT; sleep 30", tmp_path, timeout_s=0.2)
    assert result.timed_out


@pytest.mark.parametrize("redirect", ["", ">/dev/null 2>&1"], ids=["holds_pipe", "redirected"])
def test_a_leftover_child_is_killed_when_the_command_ends(tmp_path: Path, redirect: str) -> None:
    started = time.monotonic()
    result = sh(f"(sleep {CHILD_DELAY_S}; touch late) {redirect} & echo hi", tmp_path)

    assert time.monotonic() - started < CHILD_DELAY_S * 10
    assert (result.exit_code, result.head, result.timed_out) == (0, b"hi\n", False)
    assert_never_appears(tmp_path / "late")


def test_an_exception_while_waiting_kills_the_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupt(*_: object, **__: object) -> None:
        # Only once the command has started its child.
        deadline = time.monotonic() + 5
        while not (tmp_path / "ready").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        raise KeyboardInterrupt

    monkeypatch.setattr(selectors.DefaultSelector, "select", interrupt)
    with pytest.raises(KeyboardInterrupt):
        sh(f"(sleep {CHILD_DELAY_S}; touch late) & touch ready; sleep 30", tmp_path)

    assert (tmp_path / "ready").exists()
    assert_never_appears(tmp_path / "late")


def test_a_child_that_left_the_group_cannot_hold_up_the_result(tmp_path: Path) -> None:
    # It survives the kill, which is a known limit, but its hold on the pipe is ignored.
    code = (
        "import subprocess, sys\n"
        "subprocess.Popen(['/bin/sleep', '3'], start_new_session=True)\n"
        "print('hi')\n"
    )
    started = time.monotonic()
    result = python(code, tmp_path, timeout_s=10, max_output_bytes=1000)

    assert time.monotonic() - started < 2.5
    assert (result.exit_code, result.head) == (0, b"hi\n")


# --- The output cap --------------------------------------------------------------

CAP = 100


@pytest.mark.parametrize("size", [0, 1, CAP - 1, CAP])
def test_output_up_to_the_cap_is_kept_whole(tmp_path: Path, size: int) -> None:
    text = bytes(range(256))[:size]
    (tmp_path / "data").write_bytes(text)

    result = sh("cat data", tmp_path, max_output_bytes=CAP)

    assert (result.head, result.tail, result.output_bytes) == (text, b"", size)
    assert not result.truncated


@pytest.mark.parametrize("cap", [CAP, CAP + 1])
@pytest.mark.parametrize("extra", [1, 50, 100_000])
def test_output_over_the_cap_keeps_both_ends(tmp_path: Path, cap: int, extra: int) -> None:
    text = bytes(i % 251 for i in range(cap + extra))
    (tmp_path / "data").write_bytes(text)

    result = sh("cat data", tmp_path, max_output_bytes=cap)

    assert result.truncated
    assert result.output_bytes == cap + extra
    assert result.head == text[: cap - cap // 2]
    assert result.tail == text[-(cap // 2) :]
    assert len(result.head) + len(result.tail) == cap


def test_a_cap_of_one_byte(tmp_path: Path) -> None:
    result = sh("echo abc", tmp_path, max_output_bytes=1)
    assert (result.head, result.tail, result.output_bytes) == (b"a", b"", 4)
    assert result.truncated


def test_endless_output_keeps_only_the_cap(tmp_path: Path) -> None:
    tracemalloc.start()
    try:
        result = sh("yes", tmp_path, timeout_s=0.5, max_output_bytes=1000)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert result.timed_out
    assert result.output_bytes > 1_000_000
    assert (len(result.head), len(result.tail)) == (500, 500)
    assert peak < 1_000_000

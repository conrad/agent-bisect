"""Run one command with a timeout, an output cap and cleanup of everything it started.

The command leads its own process group, and the whole group is killed when the command
ends, not only on a timeout: a child left running could change files after they've been
snapshotted. A child that starts its own session leaves the group and survives.

Nothing here confines the command. Model-chosen commands go through `sandbox.py`.
"""

import contextlib
import os
import selectors
import signal
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

# How often to look for the exit and the deadline while no output arrives.
_POLL_S = 0.05
# How long to keep reading after the kill. Only a child that left the group can hold the
# pipe open past it.
_DRAIN_S = 1.0
_CHUNK_BYTES = 65_536


@dataclass(frozen=True, slots=True)
class ProcessResult:
    exit_code: int | None
    """None if the command timed out, and negative if a signal killed it."""
    head: bytes
    """All the output captured (stdout and stderr together, or stderr alone), if it wasn't
    truncated."""
    tail: bytes
    """The end of truncated output, and otherwise empty."""
    output_bytes: int
    """How much the command produced, before the cap."""
    timed_out: bool

    @property
    def truncated(self) -> bool:
        return self.output_bytes > len(self.head) + len(self.tail)


class _Output:
    """The first and last halves of the cap. The rest is only counted."""

    def __init__(self, cap: int) -> None:
        self._head_cap = cap - cap // 2
        self._tail_cap = cap // 2
        self._head = bytearray()
        self._tail = bytearray()
        self._total = 0

    def add(self, chunk: bytes) -> None:
        self._total += len(chunk)
        room = self._head_cap - len(self._head)
        self._head += chunk[:room]
        self._tail += chunk[room:]
        if len(self._tail) > self._tail_cap:
            del self._tail[: len(self._tail) - self._tail_cap]

    def result(self, exit_code: int | None, timed_out: bool) -> ProcessResult:
        head, tail = bytes(self._head), bytes(self._tail)
        if self._total == len(head) + len(tail):
            head, tail = head + tail, b""
        return ProcessResult(exit_code, head, tail, self._total, timed_out)


def run_process(
    argv: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    timeout_s: float,
    max_output_bytes: int,
    stderr_only: bool = False,
) -> ProcessResult:
    """Run `argv` in `cwd` with exactly `env`, no input, and stderr merged into stdout.

    With `stderr_only`, stdout is thrown away and only stderr is captured.
    """
    deadline = time.monotonic() + timeout_s
    output = _Output(max_output_bytes)
    process = subprocess.Popen(
        argv,
        cwd=cwd,
        env=dict(env),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL if stderr_only else subprocess.PIPE,
        stderr=subprocess.PIPE if stderr_only else subprocess.STDOUT,
        start_new_session=True,
    )
    pipe = process.stderr if stderr_only else process.stdout
    assert pipe is not None
    try:
        with selectors.DefaultSelector() as selector:
            # In the `try`, so that Ctrl-C in the harness also cleans up.
            try:
                selector.register(pipe.fileno(), selectors.EVENT_READ)
                timed_out = _wait(selector, process.pid, output, deadline)
            finally:
                _kill_group(process.pid)
            _drain(selector, output)
    finally:
        pipe.close()
        # Reaped only after the kill: until then the group's ID can't be reused.
        exit_code = process.wait()
    return output.result(None if timed_out else exit_code, timed_out)


def _wait(selector: selectors.BaseSelector, pid: int, output: _Output, deadline: float) -> bool:
    """Collect output until the leader exits or time runs out. True if it timed out."""
    # Not until end of file: a child in the background can hold the pipe open.
    # WNOWAIT leaves the leader unreaped.
    while os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT | os.WNOHANG) is None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return True
        _read(selector, output, min(remaining, _POLL_S))
    return False


def _read(selector: selectors.BaseSelector, output: _Output, wait_s: float) -> None:
    """Take what the pipe has, waiting at most `wait_s`. At end of file, drop the pipe."""
    if not selector.get_map():
        time.sleep(wait_s)
        return
    for key, _ in selector.select(wait_s):
        chunk = os.read(key.fd, _CHUNK_BYTES)
        if chunk:
            output.add(chunk)
        else:
            selector.unregister(key.fd)


def _drain(selector: selectors.BaseSelector, output: _Output) -> None:
    deadline = time.monotonic() + _DRAIN_S
    while selector.get_map() and (remaining := deadline - time.monotonic()) > 0:
        _read(selector, output, remaining)


def _kill_group(pid: int) -> None:
    # macOS raises PermissionError when only the exited leader is left in the group.
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signal.SIGKILL)

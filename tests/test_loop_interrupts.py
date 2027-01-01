"""Step 10: invariant I7. A killed or crashed run is left `INTERRUPTED`, its steps intact."""

import os
import signal
import subprocess
import sys
import tempfile
import threading
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from types import FrameType
from typing import Any

import pytest

from agent_bisect import repository, workdir
from agent_bisect.interfaces import JsonObject, Observation, Step
from agent_bisect.loop import RunResult, Stores, run_agent
from agent_bisect.repository import get_steps
from agent_bisect.snapshots import SnapshotStore
from fixtures.recording import (
    FILE_TOOLS,
    FunctionTool,
    Project,
    call,
    done,
    hook_tool,
    interrupted_script,
    make_agent,
    make_project,
    make_task,
    only_run,
    open_stores,
    respond,
    scripted,
)

TESTS = Path(__file__).parent


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Project:
    project = make_project(tmp_path / "killed")
    monkeypatch.setattr(tempfile, "tempdir", str(project.temp))
    return project


@pytest.fixture
def stores(project: Project) -> Iterator[Stores]:
    with open_stores(project) as stores:
        yield stores


def comparable(step: Step) -> Step:
    """`step` without what differs from run to run."""
    return replace(step, step_id="", run_id="", span_id="", latency_ms=0)


@pytest.fixture(scope="module")
def uninterrupted(tmp_path_factory: pytest.TempPathFactory) -> list[Step]:
    """The steps of the same run when nothing stops it."""
    project = make_project(tmp_path_factory.mktemp("uninterrupted"))
    agent = make_agent(scripted(interrupted_script()), (*FILE_TOOLS, hook_tool()))
    with pytest.MonkeyPatch.context() as patch, open_stores(project) as stores:
        patch.setattr(tempfile, "tempdir", str(project.temp))
        result = run_agent(agent, make_task(project), stores)
        return [comparable(s) for s in get_steps(stores.conn, result.run_id)]


def assert_interrupted_after_two_steps(
    stores: Stores, uninterrupted: list[Step], tmp_path: Path
) -> None:
    run = only_run(stores)
    assert run.final_status == "INTERRUPTED"
    steps = get_steps(stores.conn, run.run_id)
    assert [comparable(s) for s in steps] == uninterrupted[:2]
    assert run.total_input_tokens == sum(s.input_tokens for s in steps) == 45
    assert run.total_output_tokens == sum(s.output_tokens for s in steps) == 6
    for step in steps:
        stores.blobs.get(step.prompt_messages_hash)
    shas = [run.initial_tree_sha, *(s.post_state_sha for s in steps)]
    for number, sha in enumerate(shas):
        stores.mounter.mount(sha, tmp_path / f"check-{number}")


def run_child(project: Project, signum: str, moment: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "fixtures.recording", str(project.base), signum, moment],
        env=os.environ | {"PYTHONPATH": str(TESTS)},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


# --- Killed -----------------------------------------------------------------------


@pytest.mark.parametrize("moment", ["model", "tool", "save"])
@pytest.mark.parametrize("signum", ["SIGINT", "SIGTERM", "SIGKILL"])
def test_a_killed_run_is_interrupted_with_its_saved_steps_intact(
    project: Project, uninterrupted: list[Step], tmp_path: Path, signum: str, moment: str
) -> None:
    child = run_child(project, signum, moment)

    assert child.returncode != 0, child.stderr
    if signum == "SIGTERM":
        assert child.returncode == 143, child.stderr
    elif signum == "SIGKILL":
        assert child.returncode == -signal.SIGKILL, child.stderr
    else:
        assert "KeyboardInterrupt" in child.stderr
    if signum != "SIGKILL":
        assert list(project.temp.iterdir()) == []
    with open_stores(project) as stores:
        assert_interrupted_after_two_steps(stores, uninterrupted, tmp_path)


def test_sigterm_kills_a_command_that_is_running(
    project: Project, uninterrupted: list[Step], tmp_path: Path
) -> None:
    child = run_child(project, "SIGTERM", "command")

    assert child.returncode == 143, child.stderr
    pid = int((project.base / "pid").read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    assert list(project.temp.iterdir()) == []
    with open_stores(project) as stores:
        assert_interrupted_after_two_steps(stores, uninterrupted, tmp_path)


# --- Crashed ------------------------------------------------------------------------


class Boom(Exception):
    pass


@pytest.mark.parametrize("source", ["model", "tool", "snapshot", "save"])
def test_a_crashed_run_is_interrupted_with_its_saved_steps_intact(
    project: Project,
    stores: Stores,
    uninterrupted: list[Step],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source: str,
) -> None:
    boom = Boom(source)

    def crash() -> None:
        raise boom

    client = scripted(interrupted_script())
    tool = hook_tool(crash) if source == "tool" else hook_tool()
    if source == "model":
        client.on_call = lambda: crash() if len(client.requests) == 3 else None
    elif source == "snapshot":
        snapshot = SnapshotStore.snapshot
        taken: list[str] = []

        def snapshot_twice_per_run(self: SnapshotStore, workspace: Path | str) -> str:
            # Two to set up and one for each of two steps.
            if len(taken) == 4:
                crash()
            taken.append(snapshot(self, workspace))
            return taken[-1]

        monkeypatch.setattr(SnapshotStore, "snapshot", snapshot_twice_per_run)
    elif source == "save":
        save_step = repository.save_step

        def save_then_crash(conn: Any, step: Step) -> None:
            save_step(conn, step)
            if step.step_index == 3:
                crash()

        monkeypatch.setattr(repository, "save_step", save_then_crash)

    with pytest.raises(Boom) as raised:
        run_agent(make_agent(client, (*FILE_TOOLS, tool)), make_task(project), stores)

    assert raised.value is boom
    assert list(project.temp.iterdir()) == []
    assert_interrupted_after_two_steps(stores, uninterrupted, tmp_path)


# --- The SIGTERM handler --------------------------------------------------------------


def watching_agent(seen: list[Any], then: Any = lambda: None) -> Any:
    """An agent whose one tool call notes the SIGTERM handler in place, and calls `then`."""

    def watch(tool_input: JsonObject, root: Path) -> Observation:
        seen.append(signal.getsignal(signal.SIGTERM))
        then()
        return Observation("ok")

    client = scripted([respond(call("watch")), done()])
    return make_agent(client, (FunctionTool("watch", watch),))


def test_sigterm_exits_with_143_and_the_handler_is_put_back(
    project: Project, stores: Stores, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL
    during_cleanup: list[Any] = []
    delete_tree = workdir.delete_tree

    def watch_delete(top: Path) -> None:
        during_cleanup.append(signal.getsignal(signal.SIGTERM))
        delete_tree(top)

    monkeypatch.setattr(workdir, "delete_tree", watch_delete)
    seen: list[Any] = []

    def terminate() -> None:
        # Without a handler this would kill pytest.
        assert signal.getsignal(signal.SIGTERM) != signal.SIG_DFL
        signal.raise_signal(signal.SIGTERM)

    with pytest.raises(SystemExit) as raised:
        run_agent(watching_agent(seen, terminate), make_task(project), stores)

    assert raised.value.code == 143
    # A second one mustn't stop the cleanup.
    assert during_cleanup == [signal.SIG_IGN]
    assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL


def test_the_handler_is_put_back_after_a_normal_run(project: Project, stores: Stores) -> None:
    seen: list[Any] = []

    run_agent(watching_agent(seen), make_task(project), stores)

    assert callable(seen[0])
    assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL


def test_a_sigterm_handler_the_caller_set_is_left_alone(project: Project, stores: Stores) -> None:
    def mine(signum: int, frame: FrameType | None) -> None:
        pass

    seen: list[Any] = []
    previous = signal.signal(signal.SIGTERM, mine)
    try:
        run_agent(watching_agent(seen), make_task(project), stores)
        assert signal.getsignal(signal.SIGTERM) is mine
    finally:
        signal.signal(signal.SIGTERM, previous)

    assert seen == [mine]


def test_the_loop_runs_off_the_main_thread(project: Project) -> None:
    seen: list[Any] = []
    results: list[RunResult] = []

    def work() -> None:
        # A connection belongs to the thread that made it.
        with open_stores(project) as stores:
            results.append(run_agent(watching_agent(seen), make_task(project), stores))

    thread = threading.Thread(target=work)
    thread.start()
    thread.join(timeout=60)

    assert [r.ending for r in results] == ["FINISHED"]
    assert seen == [signal.SIG_DFL]

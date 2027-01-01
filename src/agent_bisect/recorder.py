"""Record one run of a task, then judge it with the task's oracle.

The oracle runs in a fresh copy of the run's final state. Until its verdict is stored the
run is `INTERRUPTED`, which also means "not judged", so a kill or a failure on the way
leaves nothing wrong behind.
"""

import json
import sqlite3
from collections.abc import Callable, Generator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path

from agent_bisect import repository
from agent_bisect.bash_tool import bash_tool
from agent_bisect.blobs import BlobNotFoundError, BlobStore, CorruptBlobError
from agent_bisect.file_tools import APPLY_PATCH, READ_FILE, SEARCH, WRITE_FILE
from agent_bisect.interfaces import ModelClient, Run
from agent_bisect.loop import Agent, AgentTask, Stores, exit_on_sigterm, run_agent
from agent_bisect.mounter import MountError, TreeMounter
from agent_bisect.oracle import run_oracle
from agent_bisect.sandbox import SandboxError
from agent_bisect.snapshots import SnapshotError, SnapshotStore
from agent_bisect.task_file import TaskFile
from agent_bisect.workdir import sandbox_dir

MAX_OUTPUT_TOKENS = 16_000
"""Per model call."""
HARNESS_ERRORS: tuple[type[Exception], ...] = (
    SnapshotError,
    MountError,
    SandboxError,
    BlobNotFoundError,
    CorruptBlobError,
    sqlite3.Error,
    OSError,
)
"""What can go wrong around a run that isn't a bug in agent-bisect."""


class NotJudgedError(Exception):
    """A run was recorded, but there's no verdict on it. It stays `INTERRUPTED`."""


@dataclass(frozen=True, slots=True)
class Model:
    name: str
    client: ModelClient


type ModelFactory = Callable[[TaskFile], Model]


@contextmanager
def open_stores(data: Path) -> Generator[Stores]:
    """The stores in the data directory `data`, which is made if needed."""
    # Private: it holds conversations, and snapshots with whatever secrets they had.
    data.mkdir(mode=0o700, exist_ok=True)
    with closing(repository.connect(data / "traces.db")) as conn:
        repository.migrate(conn)
        yield Stores(
            conn=conn,
            blobs=BlobStore(data / "blobs"),
            mounter=TreeMounter(SnapshotStore(data / "git"), data / "trees"),
        )


def record(task: TaskFile, model: Model, stores: Stores) -> Run:
    """Record a run of `task` and, if the model finished it, judge it.

    A run ended by a limit isn't judged. Raises `NotJudgedError` if a finished run gets no
    verdict, and otherwise as `run_agent` does.
    """
    # Around the judging too, so that SIGTERM then also kills the command and cleans up.
    with exit_on_sigterm():
        agent = Agent(
            client=model.client,
            model=model.name,
            system=task.system,
            tools=(READ_FILE, WRITE_FILE, APPLY_PATCH, SEARCH, bash_tool(network=task.network)),
            max_output_tokens=MAX_OUTPUT_TOKENS,
            version=f"agent-bisect-{version('agent-bisect')}",
        )
        agent_task = AgentTask(
            workspace=task.workspace,
            prompt=task.prompt,
            spec_hash=stores.blobs.put_json(task.document),
            max_steps=task.max_steps,
            max_total_tokens=task.max_total_tokens,
        )
        result = run_agent(agent, agent_task, stores)
        if result.ending == "FINISHED":
            _judge(task, result.run_id, stores)
        return repository.get_run(stores.conn, result.run_id)


def task_id(blobs: BlobStore, run: Run) -> str | None:
    """The id of the run's task, or None if the stored task document doesn't give one."""
    try:
        value: object = json.loads(blobs.get(run.task_spec_hash))["id"]
    except LookupError, TypeError, ValueError, CorruptBlobError, OSError:
        return None
    return value if isinstance(value, str) else None


def _judge(task: TaskFile, run_id: str, stores: Stores) -> None:
    try:
        final = repository.get_steps(stores.conn, run_id)[-1].post_state_sha
        with sandbox_dir(task.workspace) as root:
            stores.mounter.mount(final, root)
            result = run_oracle(task.oracle, root)
        # An `ERROR` is no verdict, but what the oracle did is worth keeping.
        status = "INTERRUPTED" if result.status == "ERROR" else result.status
        repository.set_verdict(stores.conn, run_id, status, result)
    except HARNESS_ERRORS as error:
        raise NotJudgedError(f"run {run_id} wasn't judged: {error}") from error
    if result.status == "ERROR":
        raise NotJudgedError(
            f"run {run_id} wasn't judged: the oracle exited {result.exit_code}, but its "
            "JUnit report doesn't show that tests passed"
        )

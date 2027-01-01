"""Shared set-up for the agent loop's tests, and for the child processes they kill.

Run as `python -m fixtures.recording BASE SIGNAL MOMENT`, it records a run in the project
under `BASE` and sends itself `SIGNAL` at `MOMENT` of step 3.
"""

import os
import signal
import sqlite3
import sys
import tempfile
from collections.abc import Callable, Generator, Iterable
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from agent_bisect import repository
from agent_bisect.blobs import BlobStore
from agent_bisect.file_tools import APPLY_PATCH, READ_FILE, SEARCH, WRITE_FILE
from agent_bisect.interfaces import (
    ContentBlock,
    JsonObject,
    ModelClient,
    ModelRequest,
    ModelResponse,
    Observation,
    Run,
    Step,
    StopReason,
    TextBlock,
    Tool,
    ToolSpec,
    ToolUseBlock,
    Usage,
)
from agent_bisect.loop import Agent, AgentTask, Stores, run_agent
from agent_bisect.mounter import TreeMounter
from agent_bisect.process import run_process
from agent_bisect.scripted_model import ScriptedModel
from agent_bisect.snapshots import SnapshotStore
from agent_bisect.tool_support import object_schema

FILE_TOOLS = (READ_FILE, WRITE_FILE, APPLY_PATCH, SEARCH)


@dataclass(frozen=True)
class Project:
    """A user's project holding `ws/` and `.agent-bisect/`, and a temp folder beside it."""

    base: Path

    @property
    def root(self) -> Path:
        return self.base / "project"

    @property
    def workspace(self) -> Path:
        return self.root / "ws"

    @property
    def data(self) -> Path:
        return self.root / ".agent-bisect"

    @property
    def temp(self) -> Path:
        """Where `tempfile` is to be pointed, so that a leftover sandbox is easy to spot."""
        return self.base / "temp"


def make_project(base: Path) -> Project:
    project = Project(base)
    project.workspace.mkdir(parents=True)
    project.data.mkdir()
    project.temp.mkdir()
    (project.workspace / "README.md").write_text("A small project.\n")
    return project


@contextmanager
def open_stores(project: Project) -> Generator[Stores]:
    with closing(repository.connect(project.data / "traces.db")) as conn:
        repository.migrate(conn)
        snapshots = SnapshotStore(project.data / "git")
        yield Stores(
            conn=conn,
            blobs=BlobStore(project.data / "blobs"),
            mounter=TreeMounter(snapshots, project.data / "trees"),
        )


def only_run(stores: Stores) -> Run:
    """The one run in the database."""
    ((run_id,),) = stores.conn.execute("SELECT run_id FROM runs").fetchall()
    return repository.get_run(stores.conn, run_id)


def run_count(stores: Stores) -> int:
    return stores.conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]


# --- The model --------------------------------------------------------------------


def call(name: str, call_id: str = "t1", /, **tool_input: str) -> ToolUseBlock:
    return ToolUseBlock(id=call_id, name=name, input=tool_input)


def respond(
    *content: ContentBlock,
    usage: Usage | None = None,
    stop_reason: StopReason | None = None,
    model: str = "scripted-1",
) -> ModelResponse:
    calls = any(isinstance(block, ToolUseBlock) for block in content)
    return ModelResponse(
        content=content,
        stop_reason=stop_reason or ("tool_use" if calls else "end_turn"),
        usage=usage or Usage(input_tokens=10, output_tokens=5),
        model=model,
    )


def done() -> ModelResponse:
    return respond(TextBlock("Done."))


def nothing() -> None:
    pass


@dataclass
class RecordingClient:
    """Wraps a `ModelClient` and keeps each request. `on_call` runs before each call."""

    client: ModelClient
    on_call: Callable[[], None] = nothing
    requests: list[ModelRequest] = field(default_factory=lambda: [])

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        self.on_call()
        return self.client.complete(request)


def scripted(responses: Iterable[ModelResponse]) -> RecordingClient:
    return RecordingClient(ScriptedModel(responses))


def make_agent(client: ModelClient, tools: tuple[Tool, ...] = FILE_TOOLS) -> Agent:
    return Agent(
        client=client,
        model="requested-model",
        system="You are a test.",
        tools=tools,
        max_output_tokens=1000,
        version="test-agent-1",
    )


def make_task(
    project: Project, *, max_steps: int = 20, max_total_tokens: int | None = None
) -> AgentTask:
    return AgentTask(
        workspace=project.workspace,
        prompt="go",
        spec_hash="spec-hash-1",
        max_steps=max_steps,
        max_total_tokens=max_total_tokens,
    )


# --- Tools ------------------------------------------------------------------------


@dataclass
class FunctionTool:
    name: str
    function: Callable[[JsonObject, Path], Observation]
    changes_files: bool = True

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(self.name, f"The {self.name} test tool.", object_schema([]))

    def run(self, tool_input: JsonObject, root: Path) -> Observation:
        return self.function(tool_input, root)


def _delete_file(tool_input: JsonObject, root: Path) -> Observation:
    (root / str(tool_input["path"])).unlink()
    return Observation("Deleted.")


def _write_then_fail(tool_input: JsonObject, root: Path) -> Observation:
    (root / str(tool_input["path"])).write_text("half done\n")
    return Observation("It went wrong.", is_error=True, data={"error": "broke"})


DELETE_FILE = FunctionTool("delete_file", _delete_file)
WRITE_THEN_FAIL = FunctionTool("write_then_fail", _write_then_fail)


# --- The run that gets killed ------------------------------------------------------


def interrupted_script() -> list[ModelResponse]:
    """Two ordinary steps, then the one the run is killed in."""
    return [
        respond(call("write_file", path="a.txt", content="a\n"), usage=Usage(11, 1, 2, 3)),
        respond(call("write_file", path="b.txt", content="b\n"), usage=Usage(13, 5, 7, 9)),
        respond(call("hook"), usage=Usage(17, 11, 13, 15)),
        done(),
    ]


def hook_tool(then: Callable[[], None] = nothing) -> FunctionTool:
    """Changes a file, and then calls `then`."""

    def run(tool_input: JsonObject, root: Path) -> Observation:
        (root / "c.txt").write_text("c\n")
        then()
        return Observation("ok")

    return FunctionTool("hook", run)


def _command_tool(pid_file: Path) -> FunctionTool:
    """A fixed command that records its PID, sends the harness SIGTERM and then sleeps."""

    def run(tool_input: JsonObject, root: Path) -> Observation:
        script = 'echo $$ > "$1"; kill -TERM "$2"; exec sleep 30'
        run_process(
            ["/bin/sh", "-c", script, "sh", str(pid_file), str(os.getpid())],
            cwd=root,
            env={"PATH": "/usr/bin:/bin"},
            timeout_s=20,
            max_output_bytes=1000,
        )
        return Observation("the command wasn't interrupted")

    return FunctionTool("hook", run)


def _child(base: Path, signum: signal.Signals, moment: str) -> None:
    # A child can inherit SIGINT ignored.
    signal.signal(signal.SIGINT, signal.default_int_handler)
    project = Project(base)
    tempfile.tempdir = str(project.temp)

    def kill() -> None:
        signal.raise_signal(signum)

    client = scripted(interrupted_script())
    tool = hook_tool(kill) if moment == "tool" else hook_tool()
    if moment == "command":
        tool = _command_tool(base / "pid")
    if moment == "model":
        client.on_call = lambda: kill() if len(client.requests) == 3 else None
    if moment == "save":
        save_step = repository.save_step

        def save_then_kill(conn: sqlite3.Connection, step: Step) -> None:
            save_step(conn, step)
            if step.step_index == 3:
                kill()

        repository.save_step = save_then_kill

    with open_stores(project) as stores:
        run_agent(make_agent(client, (*FILE_TOOLS, tool)), make_task(project), stores)


if __name__ == "__main__":
    _child(Path(sys.argv[1]), signal.Signals[sys.argv[2]], sys.argv[3])

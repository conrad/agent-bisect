"""The agent loop: call the model, run its tool calls, snapshot and save the step.

The agent works in a sandbox, mounted from a snapshot of the user's workspace. Taking
that snapshot is the only thing ever done to the workspace itself.

A killed run has to be left `INTERRUPTED` with its saved steps intact, even after SIGKILL,
so that comes from the order of the writes and not from cleanup code. The run is inserted
as `INTERRUPTED`, each step is saved together with its tokens, and the status changes only
when a limit ends the run. Nothing is written on the way out of an exception.
"""

import json
import secrets
import signal
import sqlite3
import threading
import time
import uuid
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import Literal

from agent_bisect.blobs import BlobStore
from agent_bisect.interfaces import (
    ContentBlock,
    JsonObject,
    JsonValue,
    Message,
    ModelClient,
    ModelRequest,
    ModelResponse,
    Observation,
    Run,
    Step,
    TextBlock,
    Tool,
    ToolResultBlock,
    ToolUseBlock,
)
from agent_bisect.mounter import TreeMounter
from agent_bisect.repository import record_step, save_run, set_final_status
from agent_bisect.tool_support import error_observation
from agent_bisect.workdir import sandbox_dir

type Ending = Literal["FINISHED", "TIMEOUT", "BUDGET_EXCEEDED"]
"""`FINISHED`: the model asked for no tool, and the run is for the oracle to judge."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Agent:
    client: ModelClient
    model: str
    system: str
    tools: tuple[Tool, ...]
    max_output_tokens: int
    """Per model call."""
    version: str


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentTask:
    workspace: Path
    prompt: str
    """The first user message."""
    spec_hash: str
    max_steps: int
    max_total_tokens: int | None = None
    """Input, cache reads and writes included, plus output. None means no budget."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Stores:
    conn: sqlite3.Connection
    """Already migrated."""
    blobs: BlobStore
    mounter: TreeMounter
    """Its `store` is the snapshot store."""


@dataclass(frozen=True, slots=True)
class RunResult:
    run_id: str
    ending: Ending


def run_agent(agent: Agent, task: AgentTask, stores: Stores) -> RunResult:
    """Record one run of `agent` on `task`.

    A failing tool call is returned to the model. A failure of the harness, the model
    client included, is raised, and leaves the run `INTERRUPTED` without the step it
    happened in.
    """
    tools = _check(agent, task)
    snapshots = stores.mounter.store
    with _exit_on_sigterm():
        initial = snapshots.snapshot(task.workspace)
        with sandbox_dir(task.workspace) as root:
            stores.mounter.mount(initial, root)
            # The first snapshot of a new path rehashes every file. Better now than in step 1.
            snapshots.snapshot(root)
            run = Run(
                # UUIDv7, so that ids sort by time.
                run_id=f"run_{uuid.uuid7().hex}",
                trace_id=secrets.token_hex(16),
                agent_version=agent.version,
                task_spec_hash=task.spec_hash,
                initial_tree_sha=initial,
                final_status="INTERRUPTED",
                created_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S"),
            )
            save_run(stores.conn, run)
            ending = _run_steps(agent, task, stores, tools, run, root)
            if ending != "FINISHED":
                set_final_status(stores.conn, run.run_id, ending)
    return RunResult(run.run_id, ending)


def _check(agent: Agent, task: AgentTask) -> dict[str, Tool]:
    """The tools by name, once the limits and names are known to be usable."""
    limits = {
        "max_steps": task.max_steps,
        "max_total_tokens": task.max_total_tokens,
        "max_output_tokens": agent.max_output_tokens,
    }
    for name, limit in limits.items():
        if limit is not None and limit < 1:
            raise ValueError(f"{name} must be at least 1, not {limit}")
    tools: dict[str, Tool] = {}
    for tool in agent.tools:
        if tool.spec.name in tools:
            raise ValueError(f"two tools are named {tool.spec.name!r}")
        tools[tool.spec.name] = tool
    return tools


def _run_steps(
    agent: Agent,
    task: AgentTask,
    stores: Stores,
    tools: Mapping[str, Tool],
    run: Run,
    root: Path,
) -> Ending:
    specs = tuple(tool.spec for tool in agent.tools)
    messages = [Message("user", (TextBlock(task.prompt),))]
    state = run.initial_tree_sha
    spent = 0
    for index in range(1, task.max_steps + 1):
        prompt_hash = stores.blobs.put(_encode_messages(messages))
        request = ModelRequest(
            model=agent.model,
            system=agent.system,
            messages=tuple(messages),
            tools=specs,
            max_tokens=agent.max_output_tokens,
        )
        start = time.perf_counter()
        response = agent.client.complete(request)
        latency_ms = round((time.perf_counter() - start) * 1000)

        asked = [block for block in response.content if isinstance(block, ToolUseBlock)]
        observations = [_call_tool(tools, call, root) for call in asked]
        # From here on, the calls as they're recorded and sent back.
        content = tuple(_storable(block) for block in response.content)
        calls = [block for block in content if isinstance(block, ToolUseBlock)]
        # Even after an error, as the tool may have changed something before it failed.
        if any(call.name in tools and tools[call.name].changes_files for call in calls):
            state = stores.mounter.store.snapshot(root)

        usage = response.usage
        step = Step(
            step_id=f"{run.run_id}-s{index:04d}",
            run_id=run.run_id,
            step_index=index,
            span_id=secrets.token_hex(8),
            operation_name="chat",
            prompt_messages_hash=prompt_hash,
            action_payload=_action(response, calls),
            post_state_sha=state,
            latency_ms=latency_ms,
            model_name=response.model,
            tool_name=calls[0].name if len(calls) == 1 else None,
            observation_payload=_results(calls, observations),
            input_tokens=usage.input_tokens + usage.cache_read_tokens + usage.cache_write_tokens,
            output_tokens=usage.output_tokens,
        )
        record_step(stores.conn, step)
        spent += step.input_tokens + step.output_tokens

        # In this order: an agent that finishes on its last allowed step has finished.
        if not calls:
            return "FINISHED"
        if task.max_total_tokens is not None and spent >= task.max_total_tokens:
            return "BUDGET_EXCEEDED"
        messages.append(Message("assistant", content))
        results = tuple(
            ToolResultBlock(call.id, observation.content, observation.is_error)
            for call, observation in zip(calls, observations, strict=True)
        )
        messages.append(Message("user", results))
    return "TIMEOUT"


def _call_tool(tools: Mapping[str, Tool], call: ToolUseBlock, root: Path) -> Observation:
    tool = tools.get(call.name)
    if tool is None:
        return error_observation(
            "unknown_tool",
            f"there is no tool named {call.name!r}. The tools are: {', '.join(tools)}",
        )
    if not _is_json(call.input):
        return error_observation("invalid_input", "NaN and infinite numbers aren't allowed")
    return tool.run(call.input, root)


def _is_json(value: JsonObject) -> bool:
    """Whether `value` holds no NaN or infinity, which Python's parser lets through."""
    try:
        json.dumps(value, allow_nan=False)
    except ValueError:
        return False
    return True


def _storable(block: ContentBlock) -> ContentBlock:
    """`block`, with anything in a tool call that can't be stored written out as text.

    That's NaN or an infinity in its input, and a lone surrogate in its name.
    """
    if not isinstance(block, ToolUseBlock):
        return block
    tool_input = block.input
    if not _is_json(tool_input):
        tool_input = json.loads(json.dumps(tool_input), parse_constant=str)
    name = block.name.encode(errors="backslashreplace").decode()
    return replace(block, name=name, input=tool_input)


def _action(response: ModelResponse, calls: Sequence[ToolUseBlock]) -> JsonObject:
    """The golden schema's `action`."""
    action: dict[str, JsonValue] = {
        "tool_calls": [{"name": call.name, "input": call.input} for call in calls],
        "stop_reason": response.stop_reason,
    }
    texts = [block.text for block in response.content if isinstance(block, TextBlock)]
    if texts:
        action["text"] = "\n".join(texts)
    return action


def _results(
    calls: Sequence[ToolUseBlock], observations: Sequence[Observation]
) -> JsonObject | None:
    if not calls:
        return None
    return {
        "results": [
            {
                "tool_use_id": call.id,
                "content": observation.content,
                "is_error": observation.is_error,
                "data": observation.data,
            }
            for call, observation in zip(calls, observations, strict=True)
        ]
    }


def _encode_messages(messages: Sequence[Message]) -> bytes:
    """The blob a step's `prompt_messages_hash` names."""
    # Not `put_json`, which sorts keys: a replay must send the exact recorded conversation.
    # A persisted format, which replay reads back.
    return json.dumps(
        [asdict(message) for message in messages],
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode()


@contextmanager
def _exit_on_sigterm() -> Generator[None]:
    """Make SIGTERM raise `SystemExit(143)`, so a running command and the sandbox are cleaned up.

    By default it ends the process at once, and a model-chosen command would go on running
    with no timeout. Only the main thread can set a handler, and one that the caller has
    set is left alone.
    """
    if (
        threading.current_thread() is not threading.main_thread()
        or signal.getsignal(signal.SIGTERM) != signal.SIG_DFL
    ):
        yield
        return

    def stop(signum: int, frame: FrameType | None) -> None:
        # A second one mustn't stop the cleanup.
        signal.signal(signum, signal.SIG_IGN)
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, stop)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)

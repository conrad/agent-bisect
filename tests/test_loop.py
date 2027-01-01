"""Step 10: the agent loop (with invariants I1 and I5)."""

import json
import re
import shutil
import statistics
import tempfile
import time
from collections.abc import Iterator
from dataclasses import replace
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest
from test_snapshots import assert_i1, git

from agent_bisect.bash_tool import bash_tool
from agent_bisect.interfaces import (
    JsonObject,
    Message,
    ModelRequest,
    ModelResponse,
    Observation,
    Step,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    Usage,
)
from agent_bisect.loop import Agent, AgentTask, Stores, run_agent
from agent_bisect.repository import get_run, get_steps
from agent_bisect.schema import validate
from agent_bisect.scripted_model import ScriptExhaustedError
from agent_bisect.snapshots import SnapshotStore
from fixtures.recording import (
    DELETE_FILE,
    FILE_TOOLS,
    WRITE_THEN_FAIL,
    FunctionTool,
    Project,
    call,
    done,
    make_agent,
    make_project,
    make_task,
    only_run,
    open_stores,
    respond,
    run_count,
    scripted,
)
from fixtures.sample import copy_workspace
from fixtures.sandbox import nested_sandbox_reason
from fixtures.schema_examples_loader import golden_with_bad_action
from fixtures.trees import describe


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Project:
    project = make_project(tmp_path)
    monkeypatch.setattr(tempfile, "tempdir", str(project.temp))
    return project


@pytest.fixture
def stores(project: Project) -> Iterator[Stores]:
    with open_stores(project) as stores:
        yield stores


def spy_on_snapshots(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """The workspaces snapshotted, in order."""
    snapshot = SnapshotStore.snapshot
    taken: list[Path] = []

    def spy(self: SnapshotStore, workspace: Path | str) -> str:
        taken.append(Path(workspace))
        return snapshot(self, workspace)

    monkeypatch.setattr(SnapshotStore, "snapshot", spy)
    return taken


def recorded(stores: Stores, agent: Agent, task: AgentTask) -> list[Step]:
    result = run_agent(agent, task, stores)
    return get_steps(stores.conn, result.run_id)


def results_of(step: Step) -> list[Any]:
    assert step.observation_payload is not None
    results: Any = step.observation_payload["results"]
    return results


# --- Each step --------------------------------------------------------------------


def test_each_step_calls_the_model_runs_the_tools_and_is_saved(
    project: Project, stores: Stores
) -> None:
    def slow_model() -> None:
        time.sleep(0.05)

    def slow(tool_input: JsonObject, root: Path) -> Observation:
        time.sleep(0.5)
        return Observation("slept")

    client = scripted(
        [
            respond(
                TextBlock("Writing."),
                TextBlock("Now."),
                call("write_file", "t1", path="a.txt", content="one\n"),
                usage=Usage(100, 20, 30, 40),
            ),
            respond(call("read_file", "t2", path="a.txt"), model="scripted-2"),
            respond(
                ToolUseBlock(
                    "t3", "apply_patch", {"path": "a.txt", "edits": [{"old": "one", "new": "two"}]}
                )
            ),
            respond(
                call("write_file", "t4", path="b.txt", content="pair\n"),
                call("read_file", "t5", path="b.txt"),
            ),
            respond(call("slow", "t6")),
            done(),
        ]
    )
    client.on_call = slow_model
    tools = (*FILE_TOOLS, FunctionTool("slow", slow, changes_files=False))

    result = run_agent(make_agent(client, tools), make_task(project), stores)

    assert result.ending == "FINISHED"
    run = get_run(stores.conn, result.run_id)
    assert re.fullmatch(r"run_[0-9a-f]{32}", run.run_id)
    assert re.fullmatch(r"[0-9a-f]{32}", run.trace_id)
    assert re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", run.created_at)
    assert run.agent_version == "test-agent-1"
    assert run.task_spec_hash == "spec-hash-1"
    assert run.initial_tree_sha == stores.mounter.store.snapshot(project.workspace)

    steps = get_steps(stores.conn, result.run_id)
    assert [s.step_index for s in steps] == [1, 2, 3, 4, 5, 6]
    assert [s.step_id for s in steps] == [f"{run.run_id}-s{k:04d}" for k in range(1, 7)]
    assert {s.run_id for s in steps} == {run.run_id}
    assert all(re.fullmatch(r"[0-9a-f]{16}", s.span_id) for s in steps)
    assert len({s.span_id for s in steps}) == 6
    assert {s.operation_name for s in steps} == {"chat"}
    assert [s.model_name for s in steps][:2] == ["scripted-1", "scripted-2"]
    assert [s.tool_name for s in steps] == [
        "write_file",
        "read_file",
        "apply_patch",
        None,
        "slow",
        None,
    ]
    assert (steps[0].input_tokens, steps[0].output_tokens) == (170, 20)
    # The model call only: it takes 50 ms, and the tool at step 5 takes 500 ms.
    assert all(50 <= s.latency_ms < 500 for s in steps)

    assert steps[0].action_payload == {
        "tool_calls": [{"name": "write_file", "input": {"path": "a.txt", "content": "one\n"}}],
        "stop_reason": "tool_use",
        "text": "Writing.\nNow.",
    }
    assert "text" not in steps[1].action_payload
    for step in steps:
        validate("golden", golden_with_bad_action(step.action_payload))

    assert results_of(steps[1]) == [
        {
            "tool_use_id": "t2",
            "content": "one\n",
            "is_error": False,
            "data": {"path": "a.txt", "size_bytes": 4, "truncated": False},
        }
    ]
    pair = results_of(steps[3])
    assert [r["tool_use_id"] for r in pair] == ["t4", "t5"]
    assert pair[1]["content"] == "pair\n"
    assert steps[5].observation_payload is None
    # The next call gets every result of the step, in one message.
    assert client.requests[4].messages[-1] == Message(
        "user",
        (ToolResultBlock("t4", pair[0]["content"]), ToolResultBlock("t5", "pair\n")),
    )
    assert not (project.workspace / "a.txt").exists()


def test_the_request_holds_the_agents_settings(project: Project, stores: Stores) -> None:
    client = scripted([done()])

    run_agent(make_agent(client), make_task(project), stores)

    assert client.requests == [
        ModelRequest(
            model="requested-model",
            system="You are a test.",
            messages=(Message("user", (TextBlock("go"),)),),
            tools=tuple(tool.spec for tool in FILE_TOOLS),
            max_tokens=1000,
        )
    ]


# --- The recorded conversation ----------------------------------------------------


def as_json(message: Message) -> dict[str, Any]:
    blocks: list[dict[str, Any]] = []
    for block in message.content:
        match block:
            case TextBlock(text=text):
                blocks.append({"type": "text", "text": text})
            case ToolUseBlock(id=call_id, name=name, input=tool_input):
                blocks.append(
                    {"type": "tool_use", "id": call_id, "name": name, "input": dict(tool_input)}
                )
            case ToolResultBlock(tool_use_id=call_id, content=content, is_error=is_error):
                blocks.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": call_id,
                        "content": content,
                        "is_error": is_error,
                    }
                )
    return {"role": message.role, "content": blocks}


def test_every_prompt_hash_resolves_to_the_messages_the_model_was_sent(
    project: Project, stores: Stores
) -> None:
    client = scripted(
        [
            respond(TextBlock("Look."), call("search", query="small")),
            respond(call("read_file", path="missing")),
            done(),
        ]
    )

    steps = recorded(stores, make_agent(client), make_task(project))

    assert len(steps) == len(client.requests) == 3
    for step, request in zip(steps, client.requests, strict=True):
        blob = json.loads(stores.blobs.get(step.prompt_messages_hash))
        assert blob == [as_json(m) for m in request.messages]
    assert [len(r.messages) for r in client.requests] == [1, 3, 5]


def test_the_prompt_blob_keeps_the_key_order_of_tool_inputs(
    project: Project, stores: Stores
) -> None:
    client = scripted([respond(call("write_file", path="b", content="é")), done()])

    steps = recorded(stores, make_agent(client), make_task(project))

    first = b'{"role":"user","content":[{"text":"go","type":"text"}]}'
    assert stores.blobs.get(steps[0].prompt_messages_hash) == b"[" + first + b"]"
    assert stores.blobs.get(steps[1].prompt_messages_hash) == (
        b"["
        + first
        + b',{"role":"assistant","content":[{"id":"t1","name":"write_file",'
        + rb'"input":{"path":"b","content":"\u00e9"},"type":"tool_use"}]}'
        + b',{"role":"user","content":[{"tool_use_id":"t1",'
        + b'"content":"Created \'b\' (2 bytes).","is_error":false,"type":"tool_result"}]}]'
    )


# --- The state after each step ----------------------------------------------------


def test_every_post_state_sha_mounts_to_the_workspace_after_the_step(
    project: Project, stores: Stores, tmp_path: Path
) -> None:
    def make_script(tool_input: JsonObject, root: Path) -> Observation:
        (root / "run.sh").write_bytes(b"#!/bin/sh\n")
        (root / "run.sh").chmod(0o755)
        return Observation("ok")

    client = scripted(
        [
            respond(call("write_file", path="dir/a.bin", content="a\r\n\0")),
            respond(call("make_script")),
            respond(call("delete_file", path="README.md")),
            respond(call("write_then_fail", path="partial")),
            done(),
        ]
    )
    states: list[Any] = []

    def describe_sandbox() -> None:
        (sandbox,) = project.temp.iterdir()
        states.append(describe(sandbox))

    client.on_call = describe_sandbox
    tools = (*FILE_TOOLS, DELETE_FILE, WRITE_THEN_FAIL, FunctionTool("make_script", make_script))

    steps = recorded(stores, make_agent(client, tools), make_task(project))

    # What a call finds is what the step before left. The last step changes nothing.
    after = [*states[1:], states[-1]]
    assert len(steps) == len(after) == 5
    for step, expected in zip(steps, after, strict=True):
        mounted = tmp_path / f"mounted-{step.step_index}"
        stores.mounter.mount(step.post_state_sha, mounted)
        assert describe(mounted) == expected, step.step_index
    assert "README.md" in after[1] and "README.md" not in after[2]
    assert "partial" in after[3]
    assert len({s.post_state_sha for s in steps}) == 4


def test_a_step_that_changes_no_files_carries_the_sha_forward(
    project: Project, stores: Stores, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = scripted(
        [
            respond(call("read_file", path="README.md")),
            respond(call("write_file", path="a", content="a")),
            respond(call("search", query="a")),
            respond(call("teleport")),
            done(),
        ]
    )
    taken = spy_on_snapshots(monkeypatch)
    at_each_call: list[int] = []
    client.on_call = lambda: at_each_call.append(len(taken))

    result = run_agent(make_agent(client), make_task(project), stores)

    run = get_run(stores.conn, result.run_id)
    shas = [s.post_state_sha for s in get_steps(stores.conn, result.run_id)]
    assert shas[0] == run.initial_tree_sha
    assert shas[1] != shas[0]
    assert shas[2:] == [shas[1]] * 3
    # Two to set up, and one after the only step that could change a file.
    assert at_each_call == [2, 2, 3, 3, 3]
    assert len(taken) == 3


# --- Limits -----------------------------------------------------------------------


def reads(count: int, usage: Usage | None = None) -> list[ModelResponse]:
    return [respond(call("read_file", path="README.md"), usage=usage) for _ in range(count)]


def test_the_step_cap_ends_the_run_with_timeout(project: Project, stores: Stores) -> None:
    client = scripted(reads(10))

    result = run_agent(make_agent(client), make_task(project, max_steps=3), stores)

    assert result.ending == "TIMEOUT"
    assert get_run(stores.conn, result.run_id).final_status == "TIMEOUT"
    assert len(get_steps(stores.conn, result.run_id)) == 3
    assert len(client.requests) == 3


def test_finishing_on_the_last_allowed_step_is_not_a_timeout(
    project: Project, stores: Stores
) -> None:
    client = scripted([*reads(2), done()])

    result = run_agent(make_agent(client), make_task(project, max_steps=3), stores)

    assert result.ending == "FINISHED"
    assert get_run(stores.conn, result.run_id).final_status == "INTERRUPTED"


@pytest.mark.parametrize("budget", [30, 29], ids=["reached", "passed"])
def test_the_token_budget_ends_the_run(project: Project, stores: Stores, budget: int) -> None:
    client = scripted(reads(10))

    result = run_agent(make_agent(client), make_task(project, max_total_tokens=budget), stores)

    assert result.ending == "BUDGET_EXCEEDED"
    assert get_run(stores.conn, result.run_id).final_status == "BUDGET_EXCEEDED"
    steps = get_steps(stores.conn, result.run_id)
    assert len(steps) == len(client.requests) == 2
    assert results_of(steps[-1])[0]["content"] == "A small project.\n"


def test_without_a_budget_tokens_never_end_the_run(project: Project, stores: Stores) -> None:
    client = scripted([*reads(3, Usage(10**9, 10**9)), done()])

    result = run_agent(make_agent(client), make_task(project), stores)

    assert result.ending == "FINISHED"


def test_the_budget_comes_before_the_step_cap(project: Project, stores: Stores) -> None:
    client = scripted(reads(10))
    task = make_task(project, max_steps=2, max_total_tokens=30)

    assert run_agent(make_agent(client), task, stores).ending == "BUDGET_EXCEEDED"


# --- I5 ---------------------------------------------------------------------------


def test_step_tokens_sum_to_the_run_totals(project: Project, stores: Stores) -> None:
    usages = [Usage(1, 2, 3, 4), Usage(50, 60, 70, 80), Usage(900, 1000, 1100, 1200)]
    client = scripted([*(r for u in usages[:2] for r in reads(1, u)), respond(usage=usages[2])])

    result = run_agent(make_agent(client), make_task(project), stores)

    run = get_run(stores.conn, result.run_id)
    steps = get_steps(stores.conn, result.run_id)
    assert [s.input_tokens for s in steps] == [8, 200, 3200]
    assert [s.output_tokens for s in steps] == [2, 60, 1000]
    assert run.total_input_tokens == sum(s.input_tokens for s in steps)
    assert run.total_output_tokens == sum(s.output_tokens for s in steps)


@pytest.mark.parametrize("budget", [1, 14, 15, 16, 44, 45, 46, 100])
def test_a_run_spends_at_most_its_budget_plus_one_step(
    project: Project, stores: Stores, budget: int
) -> None:
    client = scripted(reads(20, Usage(4, 5, 3, 3)))

    steps = recorded(stores, make_agent(client), make_task(project, max_total_tokens=budget))

    spent = [s.input_tokens + s.output_tokens for s in steps]
    assert sum(spent[:-1]) < budget <= sum(spent)


# --- Normal end and tool errors ----------------------------------------------------


@pytest.mark.parametrize(
    "response",
    [
        done(),
        respond(),
        respond(TextBlock("I was cut o"), stop_reason="max_tokens"),
    ],
    ids=["text", "empty", "cut-off"],
)
def test_a_response_without_a_tool_call_ends_the_run(
    project: Project, stores: Stores, response: ModelResponse
) -> None:
    client = scripted([response])

    result = run_agent(make_agent(client), make_task(project), stores)

    assert result.ending == "FINISHED"
    run = get_run(stores.conn, result.run_id)
    assert run.final_status == "INTERRUPTED"  # until the oracle judges it
    (step,) = get_steps(stores.conn, result.run_id)
    assert step.action_payload["tool_calls"] == []
    assert step.action_payload["stop_reason"] == response.stop_reason
    assert step.observation_payload is None
    assert step.tool_name is None
    assert step.post_state_sha == run.initial_tree_sha


@pytest.mark.parametrize(
    ("tool_call", "error"),
    [
        (call("read_file", "t9", path="missing"), "not_found"),
        (call("teleport", "t9"), "unknown_tool"),
    ],
    ids=["failing", "unknown"],
)
def test_a_tool_error_goes_back_to_the_model_and_the_run_continues(
    project: Project, stores: Stores, tool_call: ToolUseBlock, error: str
) -> None:
    client = scripted([respond(tool_call), done()])

    result = run_agent(make_agent(client), make_task(project), stores)

    assert result.ending == "FINISHED"
    (first, _) = get_steps(stores.conn, result.run_id)
    (recorded_result,) = results_of(first)
    assert recorded_result["is_error"]
    assert recorded_result["data"]["error"] == error
    assert client.requests[1].messages[-1] == Message(
        "user", (ToolResultBlock("t9", recorded_result["content"], is_error=True),)
    )


def test_an_unknown_tool_error_names_the_tools(project: Project, stores: Stores) -> None:
    client = scripted([respond(call("teleport")), done()])

    (first, _) = recorded(stores, make_agent(client), make_task(project))

    content = results_of(first)[0]["content"]
    assert "teleport" in content
    assert all(tool.spec.name in content for tool in FILE_TOOLS)


@pytest.mark.parametrize(
    ("name", "tool_input", "recorded_name", "recorded_input", "error"),
    [
        (
            "read_file",
            {"path": float("inf")},
            "read_file",
            {"path": "Infinity"},
            "invalid_input",
        ),
        (
            "write",
            {"b": [float("nan"), {"a": float("-inf")}], "a": 1.5},
            "write",
            {"b": ["NaN", {"a": "-Infinity"}], "a": 1.5},
            "invalid_input",
        ),
        ("tele\ud800port", {}, "tele\\ud800port", {}, "unknown_tool"),
    ],
    ids=["infinity", "nested", "surrogate-name"],
)
def test_a_call_that_cant_be_stored_is_recorded_as_an_error_and_the_run_continues(
    project: Project,
    stores: Stores,
    name: str,
    tool_input: JsonObject,
    recorded_name: str,
    recorded_input: JsonObject,
    error: str,
) -> None:
    ran: list[JsonObject] = []

    def write(given: JsonObject, root: Path) -> Observation:
        ran.append(given)
        return Observation("ok")

    client = scripted([respond(ToolUseBlock("t9", name, tool_input)), done()])
    agent = make_agent(client, (*FILE_TOOLS, FunctionTool("write", write)))

    result = run_agent(agent, make_task(project), stores)

    assert result.ending == "FINISHED"
    assert ran == []
    (first, second) = get_steps(stores.conn, result.run_id)
    assert first.action_payload["tool_calls"] == [{"name": recorded_name, "input": recorded_input}]
    assert first.tool_name == recorded_name
    (recorded_result,) = results_of(first)
    assert recorded_result["is_error"]
    assert recorded_result["data"]["error"] == error
    assert client.requests[1].messages[1:] == (
        Message("assistant", (ToolUseBlock("t9", recorded_name, recorded_input),)),
        Message("user", (ToolResultBlock("t9", recorded_result["content"], is_error=True),)),
    )
    blob = json.loads(stores.blobs.get(second.prompt_messages_hash))
    assert blob == [as_json(m) for m in client.requests[1].messages]


# --- The sandbox and set-up ---------------------------------------------------------


@pytest.mark.parametrize("crash", [False, True], ids=["normal", "crash"])
def test_tools_run_in_a_sandbox_outside_the_project_which_is_deleted(
    project: Project, stores: Stores, crash: bool
) -> None:
    roots: list[Path] = []

    def look(tool_input: JsonObject, root: Path) -> Observation:
        roots.append(root)
        assert (root / "README.md").is_file()
        return Observation("ok")

    client = scripted([respond(call("look"))] + ([] if crash else [done()]))
    agent = make_agent(client, (FunctionTool("look", look),))

    if crash:
        with pytest.raises(ScriptExhaustedError):
            run_agent(agent, make_task(project), stores)
    else:
        run_agent(agent, make_task(project), stores)

    (root,) = roots
    assert not root.is_relative_to(project.root.resolve())
    assert not root.exists()
    assert list(project.temp.iterdir()) == []


def test_the_sandbox_is_snapshotted_before_the_first_model_call(
    project: Project, stores: Stores, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = scripted([done()])
    taken = spy_on_snapshots(monkeypatch)
    before: list[list[Path]] = []
    client.on_call = lambda: before.append(list(taken))

    run_agent(make_agent(client), make_task(project), stores)

    ((first, second),) = before
    assert first == project.workspace
    assert second.parent == project.temp.resolve()


@pytest.mark.parametrize(
    ("limit", "value"),
    [("max_steps", 0), ("max_total_tokens", 0), ("max_output_tokens", 0)],
)
def test_a_limit_below_one_is_refused(
    project: Project, stores: Stores, limit: str, value: int
) -> None:
    agent, task = make_agent(scripted([done()])), make_task(project)
    if limit == "max_output_tokens":
        agent = replace(agent, max_output_tokens=value)
    else:
        task = replace(task, **{limit: value})

    with pytest.raises(ValueError, match=limit):
        run_agent(agent, task, stores)

    assert run_count(stores) == 0


def test_two_tools_with_one_name_are_refused(project: Project, stores: Stores) -> None:
    agent = make_agent(scripted([done()]), (*FILE_TOOLS, FILE_TOOLS[0]))

    with pytest.raises(ValueError, match="read_file"):
        run_agent(agent, make_task(project), stores)

    assert run_count(stores) == 0


# --- I1 ---------------------------------------------------------------------------


@pytest.mark.parametrize("crash", [False, True], ids=["normal", "crash"])
def test_a_run_leaves_the_users_repository_untouched(
    project: Project, stores: Stores, crash: bool
) -> None:
    (project.workspace / "code.py").write_text("x = 1\n")
    git("init", "--quiet", cwd=project.workspace)
    git("add", "--all", cwd=project.workspace)
    git("commit", "--quiet", "-m", "start", cwd=project.workspace)
    before = assert_i1(project.workspace), describe(project.workspace)
    responses = [
        respond(call("write_file", path="new.txt", content="new")),
        respond(
            ToolUseBlock(
                "t1", "apply_patch", {"path": "code.py", "edits": [{"old": "1", "new": "2"}]}
            )
        ),
        respond(call("delete_file", path="README.md")),
        respond(call("write_file", path=".git/config", content="broken")),
    ]
    client = scripted(responses if crash else [*responses, done()])
    agent = make_agent(client, (*FILE_TOOLS, DELETE_FILE))

    if crash:
        with pytest.raises(ScriptExhaustedError):
            run_agent(agent, make_task(project), stores)
    else:
        run_agent(agent, make_task(project), stores)

    assert only_run(stores).total_input_tokens > 0
    assert (assert_i1(project.workspace), describe(project.workspace)) == before


# --- The real bash tool --------------------------------------------------------------


def test_the_loop_runs_real_commands_in_the_sandbox(project: Project, stores: Stores) -> None:
    if reason := nested_sandbox_reason():
        pytest.skip(reason)
    shutil.rmtree(project.workspace)
    copy_workspace(project.workspace)
    fixed = copy_workspace(project.base / "fixed", fixed=True) / "wordstats.py"
    test = call("bash", command="python -m pytest -q -p no:cacheprovider")
    client = scripted(
        [
            respond(test),
            respond(call("write_file", path="wordstats.py", content=fixed.read_text())),
            respond(test),
            done(),
        ]
    )

    steps = recorded(stores, make_agent(client, (*FILE_TOOLS, bash_tool())), make_task(project))

    assert results_of(steps[0])[0]["data"]["exit_code"] == 1
    assert results_of(steps[2])[0]["data"]["exit_code"] == 0


# --- Budget -----------------------------------------------------------------------


def measure_overhead(base: Path, files: int) -> list[float]:
    """Seconds the harness adds to each of 30 steps that write a file, among `files` files."""
    project = make_project(base)
    for number in range(files - 1):
        path = project.workspace / f"d{number % 100:02}" / f"f{number}"
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"file {number}\n" * 20)

    starts: list[float] = []
    inside: list[float] = []

    def model_call() -> None:
        starts.append(time.perf_counter())
        inside.append(0.0)

    write = FILE_TOOLS[1]

    def timed_write(tool_input: JsonObject, root: Path) -> Observation:
        start = time.perf_counter()
        observation = write.run(tool_input, root)
        inside[-1] += time.perf_counter() - start
        return observation

    # The scripted model's own time is a tuple lookup, so it's left in.
    client = scripted(
        [
            *(respond(call("write_file", path=f"out/{k}", content=f"{k}\n")) for k in range(30)),
            done(),
        ]
    )
    client.on_call = model_call
    agent = make_agent(client, (FunctionTool("write_file", timed_write),))
    with open_stores(project) as stores:
        assert run_agent(agent, make_task(project, max_steps=31), stores).ending == "FINISHED"
    # The last call has no step after it to time.
    steps = zip(pairwise(starts), inside[:-1], strict=True)
    return [end - start - tool for (start, end), tool in steps]


@pytest.mark.bench
def test_the_harness_adds_little_to_each_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    medians: dict[int, float] = {}
    for files in (1_000, 10_000):
        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / str(files) / "temp"))
        times = measure_overhead(tmp_path / str(files), files)
        medians[files] = statistics.median(times)
        print(
            f"\nharness overhead per step, {files:,} files: median {medians[files] * 1000:.0f} ms, "
            f"max {max(times) * 1000:.0f} ms, first {times[0] * 1000:.0f} ms"
        )

    assert medians[1_000] < 0.05

"""`SimulatedPolicy`, driven by a small in-memory stand-in for the agent loop."""

import os
import subprocess
import sys
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

from agent_bisect.interfaces import (
    Message,
    ModelClient,
    ModelRequest,
    ModelResponse,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    Usage,
)
from agent_bisect.simulated_policy import SimulatedPolicy, ToolCall
from fixtures.sample import SAMPLE_TASK_DIR, copy_workspace, run_oracle

BROKEN = (SAMPLE_TASK_DIR / "workspace" / "wordstats.py").read_text()
FIXED = (SAMPLE_TASK_DIR / "fix" / "wordstats.py").read_text()
SEEDS = range(1000)


def write_file(path: str, content: str) -> ToolCall:
    return ToolCall(name="write_file", input={"path": path, "content": content})


FIX = write_file("wordstats.py", FIXED)
FAULT = write_file("wordstats.py", BROKEN)
PROMPT = Message(role="user", content=(TextBlock(text="Fix wordstats.py."),))


def filler(count: int) -> tuple[ToolCall, ...]:
    return tuple(write_file(f"note_{i}.txt", f"note {i}\n") for i in range(count))


def make_policy(
    *,
    pass_rate: float = 0.5,
    seed: int = 0,
    fillers: int = 2,
    point_of_no_return: int | None = None,
) -> SimulatedPolicy:
    return SimulatedPolicy(
        fix=FIX,
        fault=FAULT,
        pass_rate=pass_rate,
        seed=seed,
        filler=filler(fillers),
        point_of_no_return=point_of_no_return,
    )


# --- The stand-in agent loop -----------------------------------------------------


def make_request(messages: tuple[Message, ...]) -> ModelRequest:
    return ModelRequest(model="sim", system="s", messages=messages, tools=(), max_tokens=100)


def tool_uses(content: tuple[object, ...]) -> list[ToolUseBlock]:
    return [block for block in content if isinstance(block, ToolUseBlock)]


def apply_write(files: dict[str, str], use: ToolUseBlock) -> None:
    assert use.name == "write_file"
    files[str(use.input["path"])] = str(use.input["content"])


@dataclass(frozen=True)
class Driven:
    messages: tuple[Message, ...]
    requests: tuple[ModelRequest, ...]
    responses: tuple[ModelResponse, ...]
    files: dict[str, str]

    @property
    def passed(self) -> bool:
        return self.files.get("wordstats.py") == FIXED

    def call_at(self, step: int) -> ToolCall:
        """The call the model made at 1-based `step`."""
        (use,) = tool_uses(self.messages[2 * step - 1].content)
        return ToolCall(name=use.name, input=use.input)

    def before(self, step: int) -> tuple[Message, ...]:
        """The conversation a replay from `step` starts with."""
        return self.messages[: 1 + 2 * (step - 1)]


def drive(
    model: ModelClient,
    history: tuple[Message, ...] = (PROMPT,),
    write: Callable[[dict[str, str], ToolUseBlock], None] = apply_write,
) -> Driven:
    files: dict[str, str] = {}
    for message in history:
        for use in tool_uses(message.content):
            write(files, use)
    messages = history
    requests: list[ModelRequest] = []
    responses: list[ModelResponse] = []
    for _ in range(50):
        request = make_request(messages)
        response = model.complete(request)
        requests.append(request)
        responses.append(response)
        messages += (Message(role="assistant", content=response.content),)
        uses = tool_uses(response.content)
        if not uses:
            return Driven(messages, tuple(requests), tuple(responses), files)
        for use in uses:
            write(files, use)
        results = tuple(ToolResultBlock(tool_use_id=use.id, content="ok") for use in uses)
        messages += (Message(role="user", content=results),)
    raise AssertionError("the policy never stopped")


def history_of(*calls: ToolCall, errored: frozenset[int] = frozenset()) -> tuple[Message, ...]:
    """A conversation in which `calls` were made, one per step. `errored` calls failed."""
    messages: tuple[Message, ...] = (PROMPT,)
    for index, call in enumerate(calls):
        use = ToolUseBlock(id=f"t{index}", name=call.name, input=call.input)
        result = ToolResultBlock(tool_use_id=use.id, content="x", is_error=index in errored)
        messages += (
            Message(role="assistant", content=(use,)),
            Message(role="user", content=(result,)),
        )
    return messages


def pass_fraction(policy: SimulatedPolicy, history: tuple[Message, ...] = (PROMPT,)) -> float:
    return sum(drive(replace(policy, seed=seed), history).passed for seed in SEEDS) / len(SEEDS)


# --- Determinism ------------------------------------------------------------------


def test_same_seed_and_inputs_give_the_same_output() -> None:
    first = drive(make_policy(seed=7))
    policy = make_policy(seed=7)

    for request, response in zip(first.requests, first.responses, strict=True):
        assert policy.complete(request) == response
        assert policy.complete(request) == response


def test_choices_are_the_same_in_another_process() -> None:
    script = """
from agent_bisect.interfaces import ModelRequest
from agent_bisect.simulated_policy import SimulatedPolicy, ToolCall

request = ModelRequest(model="m", system="", messages=(), tools=(), max_tokens=1)
for seed in range(200):
    policy = SimulatedPolicy(
        fix=ToolCall("fix", {}), fault=ToolCall("fault", {}), pass_rate=0.5, seed=seed
    )
    print(policy.complete(request).content[0].name)
"""

    def choices(hash_seed: str) -> list[str]:
        return subprocess.run(
            [sys.executable, "-c", script],
            env={**os.environ, "PYTHONHASHSEED": hash_seed},
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        ).stdout.split()

    first = choices("1")
    assert set(first) == {"fix", "fault"}
    assert choices("2") == first


# --- Odds and pass rate -----------------------------------------------------------


@pytest.mark.parametrize(
    ("calls", "odds"),
    [
        ((*filler(2), FIX), 1.0),
        ((*filler(2), FAULT), 0.0),
        ((*filler(2), write_file("other.txt", "x")), 0.0),
        ((FAULT, *filler(2), FIX), 1.0),
        ((FIX, *filler(2), FAULT), 0.0),
    ],
)
def test_odds_after_the_decision_depend_on_the_workspace_state(
    calls: tuple[ToolCall, ...], odds: float
) -> None:
    policy = make_policy(pass_rate=0.3)

    assert policy.success_odds(make_request(history_of(*calls))) == odds


def test_odds_before_the_decision_are_the_pass_rate_unless_the_state_is_set() -> None:
    policy = make_policy(pass_rate=0.3)

    assert policy.success_odds(make_request((PROMPT,))) == 0.3
    assert policy.success_odds(make_request(history_of(*filler(2)))) == 0.3
    assert policy.success_odds(make_request(history_of(FIX))) == 1.0
    assert policy.success_odds(make_request(history_of(FAULT))) == 0.0


def test_a_failed_call_does_not_change_the_state() -> None:
    policy = make_policy(pass_rate=0.3)

    early = history_of(FIX, errored=frozenset({0}))
    late = history_of(*filler(2), FIX, errored=frozenset({2}))
    kept = history_of(FAULT, FIX, errored=frozenset({1}))

    assert policy.success_odds(make_request(early)) == 0.3
    assert policy.success_odds(make_request(late)) == 0.0
    assert policy.success_odds(make_request(kept)) == 0.0


def test_a_lost_workspace_makes_the_decision_step_choose_the_fault() -> None:
    policy = make_policy(pass_rate=1.0)
    request = make_request(history_of(FAULT, filler(2)[0]))

    for seed in SEEDS:
        (use,) = tool_uses(replace(policy, seed=seed).complete(request).content)
        assert ToolCall(use.name, use.input) == FAULT


@pytest.mark.parametrize("pass_rate", [0.0, 0.2, 0.5, 0.8, 1.0])
def test_observed_pass_rate_over_1000_seeds(pass_rate: float) -> None:
    observed = pass_fraction(make_policy(pass_rate=pass_rate))

    tolerance = 0.0 if pass_rate in (0.0, 1.0) else 0.05
    assert abs(observed - pass_rate) <= tolerance


# --- Point of no return -----------------------------------------------------------


def failed_recording(policy: SimulatedPolicy) -> Driven:
    for seed in SEEDS:
        run = drive(replace(policy, seed=seed))
        if not run.passed:
            return run
    raise AssertionError("no seed failed")


@pytest.mark.parametrize("step", [1, 2, 3])
def test_replays_from_before_the_point_of_no_return_pass_at_the_rate(step: int) -> None:
    policy = make_policy(fillers=6, point_of_no_return=4)
    recording = failed_recording(policy)

    assert abs(pass_fraction(policy, recording.before(step)) - 0.5) <= 0.05


@pytest.mark.parametrize("step", [4, 5, 6, 7, 8])
@pytest.mark.parametrize("pass_rate", [0.5, 1.0])
def test_replays_from_the_point_of_no_return_onward_never_pass(step: int, pass_rate: float) -> None:
    policy = make_policy(fillers=6, point_of_no_return=4)
    recording = failed_recording(policy)
    assert len(recording.responses) == 8

    assert pass_fraction(replace(policy, pass_rate=pass_rate), recording.before(step)) == 0.0


@pytest.mark.parametrize(
    ("point_of_no_return", "decision_step"), [(2, 1), (4, 3), (6, 5), (None, 5)]
)
def test_the_deciding_call_is_the_step_before_the_point_of_no_return(
    point_of_no_return: int | None, decision_step: int
) -> None:
    for pass_rate, decision in ((1.0, FIX), (0.0, FAULT)):
        run = drive(
            make_policy(pass_rate=pass_rate, fillers=4, point_of_no_return=point_of_no_return)
        )

        calls = [run.call_at(step) for step in range(1, 6)]
        expected = list(filler(4))
        expected.insert(decision_step - 1, decision)
        assert calls == expected
        assert len(run.responses) == 6


def test_a_passing_recording_replayed_from_the_point_of_no_return_still_passes() -> None:
    policy = make_policy(pass_rate=1.0, fillers=4, point_of_no_return=4)
    recording = drive(policy)

    assert pass_fraction(replace(policy, pass_rate=0.0), recording.before(4)) == 1.0


# --- A real oracle ----------------------------------------------------------------


@pytest.mark.parametrize(("pass_rate", "passes"), [(1.0, True), (0.0, False)])
def test_the_outcome_is_judged_by_a_real_oracle(
    tmp_path: Path, pass_rate: float, passes: bool
) -> None:
    workspace = copy_workspace(tmp_path / "workspace")

    def write(files: dict[str, str], use: ToolUseBlock) -> None:
        apply_write(files, use)
        (workspace / str(use.input["path"])).write_text(str(use.input["content"]))

    drive(make_policy(pass_rate=pass_rate), write=write)

    assert (run_oracle(workspace).returncode == 0) is passes


# --- Responses, settings and the protocol -----------------------------------------


def test_response_shape() -> None:
    run = drive(make_policy(pass_rate=1.0, fillers=1))

    assert [r.stop_reason for r in run.responses] == ["tool_use", "tool_use", "end_turn"]
    assert [use.id for r in run.responses for use in tool_uses(r.content)] == ["sim-1", "sim-2"]
    assert all(r.usage == Usage() and r.model == "sim" for r in run.responses)
    assert all(len(r.content) == 1 for r in run.responses)
    assert isinstance(run.responses[-1].content[0], TextBlock)


def test_changing_a_returned_input_does_not_change_the_policy() -> None:
    fix = ToolCall(name="apply_patch", input={"edits": [{"old": "a", "new": "b"}]})
    policy = SimulatedPolicy(fix=fix, fault=FAULT, pass_rate=1.0, seed=0)
    request = make_request((PROMPT,))
    (use,) = tool_uses(policy.complete(request).content)
    edits = use.input["edits"]
    assert isinstance(edits, list)

    edits.clear()

    (again,) = tool_uses(policy.complete(request).content)
    assert again.input == {"edits": [{"old": "a", "new": "b"}]}


@pytest.mark.parametrize(
    ("pass_rate", "point_of_no_return", "fix", "fillers", "message"),
    [
        (-0.1, None, FIX, filler(2), "-0.1"),
        (1.1, None, FIX, filler(2), "1.1"),
        (float("nan"), None, FIX, filler(2), "nan"),
        (0.5, 1, FIX, filler(2), "point_of_no_return.*1"),
        (0.5, 5, FIX, filler(2), "point_of_no_return.*5"),
        (0.5, None, FAULT, filler(2), "differ.*wordstats"),
        (0.5, None, FIX, (*filler(1), FIX), "filler.*wordstats"),
        (0.5, None, FIX, (FAULT,), "filler.*wordstats"),
    ],
)
def test_invalid_settings_are_rejected(
    pass_rate: float,
    point_of_no_return: int | None,
    fix: ToolCall,
    fillers: tuple[ToolCall, ...],
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        SimulatedPolicy(
            fix=fix,
            fault=FAULT,
            pass_rate=pass_rate,
            seed=0,
            filler=fillers,
            point_of_no_return=point_of_no_return,
        )


def test_is_a_model_client_that_leaves_the_request_alone() -> None:
    model: ModelClient = make_policy()
    request = make_request(history_of(FAULT, FIX))
    before = deepcopy(request)

    model.complete(request)

    assert request == before

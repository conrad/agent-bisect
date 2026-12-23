"""The interfaces can be implemented as intended. pyright strict checks these fakes
against the Protocols, so a breaking change to an interface fails `check`."""

from dataclasses import replace
from pathlib import Path

import pytest

from agent_bisect.interfaces import (
    Intervention,
    JsonObject,
    Message,
    ModelClient,
    ModelRequest,
    ModelResponse,
    Observation,
    Operator,
    OracleResult,
    ReplayStart,
    TextBlock,
    Tool,
    ToolResultBlock,
    ToolSpec,
    ToolUseBlock,
    Usage,
)


class EchoModel:
    def complete(self, request: ModelRequest) -> ModelResponse:
        return ModelResponse(
            content=(TextBlock(text=f"{len(request.messages)} messages"),),
            stop_reason="end_turn",
            usage=Usage(input_tokens=10, output_tokens=2),
            model=request.model,
        )


class NoopTool:
    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(name="noop", description="Does nothing.", input_schema={"type": "object"})

    @property
    def changes_files(self) -> bool:
        return False

    def run(self, tool_input: JsonObject, root: Path) -> Observation:
        return Observation(content=f"ran in {root.name}")


class SwapModel:
    def __init__(self, model: str) -> None:
        self.model = model

    @property
    def operator(self) -> Operator:
        return "policy"

    def describe(self) -> JsonObject:
        return {"model": self.model}

    def apply(self, start: ReplayStart) -> ReplayStart:
        return replace(start, model=self.model)


def test_fakes_satisfy_the_protocols(tmp_path: Path) -> None:
    model: ModelClient = EchoModel()
    tool: Tool = NoopTool()
    intervention: Intervention = SwapModel("stronger")

    msg = Message(role="user", content=(TextBlock(text="hi"),))
    request = ModelRequest(
        model="m", system="s", messages=(msg,), tools=(tool.spec,), max_tokens=100
    )
    assert model.complete(request).content == (TextBlock(text="1 messages"),)
    assert tool.run({}, tmp_path).content == f"ran in {tmp_path.name}"

    start = ReplayStart(step=3, model="weak", system="s", messages=(msg,))
    assert intervention.apply(start).model == "stronger"
    assert start.model == "weak"


def test_messages_are_immutable() -> None:
    use = ToolUseBlock(id="t1", name="read_file", input={"path": "a"})
    result = ToolResultBlock(tool_use_id="t1", content="x")
    msg = Message(role="assistant", content=(use,))
    with pytest.raises(AttributeError):
        msg.role = "user"  # type: ignore[misc]
    assert (use.type, result.type, result.is_error) == ("tool_use", "tool_result", False)


@pytest.mark.parametrize(
    ("status", "passed"), [("PASS", True), ("FAIL", False), ("ERROR", False), ("TIMEOUT", False)]
)
def test_oracle_result_passed(status: str, passed: bool) -> None:
    result = OracleResult(status=status, exit_code=0, stderr="")  # type: ignore[arg-type]
    assert result.passed is passed

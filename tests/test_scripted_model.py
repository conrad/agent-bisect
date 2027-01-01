from copy import deepcopy

import pytest

from agent_bisect.interfaces import (
    Message,
    ModelClient,
    ModelRequest,
    ModelResponse,
    TextBlock,
    ToolUseBlock,
    Usage,
)
from agent_bisect.scripted_model import ScriptedModel, ScriptExhaustedError


def _response(text: str) -> ModelResponse:
    return ModelResponse(
        content=(TextBlock(text=text),), stop_reason="end_turn", usage=Usage(), model="scripted"
    )


def _request(text: str = "hi") -> ModelRequest:
    use = ToolUseBlock(id="t1", name="write_file", input={"path": "a", "content": text})
    message = Message(role="assistant", content=(use,))
    return ModelRequest(model="m", system="s", messages=(message,), tools=(), max_tokens=100)


def test_returns_responses_in_order_whatever_the_request() -> None:
    responses = [_response("one"), _response("two"), _response("three")]
    model = ScriptedModel(iter(responses))

    answers = [model.complete(_request(text)) for text in ("c", "a", "a")]

    assert answers == responses


def test_running_out_raises_on_that_call_and_every_later_one() -> None:
    model = ScriptedModel([_response("one"), _response("two"), _response("three")])
    for _ in range(3):
        model.complete(_request())

    with pytest.raises(ScriptExhaustedError, match=r"3 responses.*call 4"):
        model.complete(_request())
    with pytest.raises(LookupError, match=r"3 responses.*call 5"):
        model.complete(_request())


def test_an_empty_script_raises_on_the_first_call() -> None:
    with pytest.raises(ScriptExhaustedError, match=r"0 responses.*call 1"):
        ScriptedModel([]).complete(_request())


def test_is_a_model_client_that_leaves_the_request_alone() -> None:
    model: ModelClient = ScriptedModel([_response("one")])
    request = _request()
    before = deepcopy(request)

    model.complete(request)

    assert request == before

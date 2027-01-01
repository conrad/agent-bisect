"""`ScriptedModel`: a `ModelClient` that hands out canned responses by call order.

The request is ignored. To replay from step k, give a new instance the responses from
step k on. An instance keeps its position, so don't share one between threads.
"""

from collections.abc import Iterable

from agent_bisect.interfaces import ModelRequest, ModelResponse


class ScriptExhaustedError(LookupError):
    """The model was called more times than it has responses."""


class ScriptedModel:
    def __init__(self, responses: Iterable[ModelResponse]) -> None:
        self._responses = tuple(responses)
        self._calls = 0

    def complete(self, request: ModelRequest) -> ModelResponse:
        self._calls += 1
        if self._calls > len(self._responses):
            raise ScriptExhaustedError(
                f"ScriptedModel has {len(self._responses)} responses, "
                f"so there is none for call {self._calls}"
            )
        return self._responses[self._calls - 1]

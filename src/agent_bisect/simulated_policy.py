"""`SimulatedPolicy`: a `ModelClient` whose runs pass at a configured rate.

It makes one tool call per step. At one "decision step" it draws between a `fix` call,
which makes the run pass, and a `fault` call, which loses it. Every other step makes the
next `filler` call, and once those are used up it stops. The outcome ends up in the
workspace through ordinary tool calls, so a real oracle can judge it. Filler calls must
not change what `fix` or `fault` write: the policy can't detect that.

It keeps nothing between calls. The step and the workspace state are both read from the
conversation in the request, not from disk:

- Step (1-based): 1 + the number of assistant messages. So an intervention that drops
  whole messages would shift it, and could hide the state.
- State: whichever of `fix` or `fault` was applied most recently, or neither. A call was
  applied if a `tool_use` block has its name and input, and no result for it is an error.
- Decision step: `point_of_no_return - 1` if set, else the last step that makes a call.

A point of no return at step k means a failed run was lost by the call at step k-1.
Replays of it from before step k pass at `pass_rate`, and from step k on never pass.

The draw depends only on `seed` and the step. Rollouts that share a seed therefore all
turn out the same, so whoever runs them must vary it.
"""

import random
from copy import deepcopy
from dataclasses import dataclass

from agent_bisect.interfaces import (
    JsonObject,
    ModelRequest,
    ModelResponse,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    Usage,
)


@dataclass(frozen=True, slots=True)
class ToolCall:
    name: str
    input: JsonObject
    """JSON-native values (dict, list, str, ...)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class SimulatedPolicy:
    fix: ToolCall
    fault: ToolCall
    pass_rate: float
    """From 0.0 to 1.0."""
    seed: int
    filler: tuple[ToolCall, ...] = ()
    """The calls at every step but the decision step, in order."""
    point_of_no_return: int | None = None

    def __post_init__(self) -> None:
        if not 0.0 <= self.pass_rate <= 1.0:
            raise ValueError(f"pass_rate must be from 0 to 1, not {self.pass_rate}")
        last = len(self.filler) + 2
        if self.point_of_no_return is not None and not 2 <= self.point_of_no_return <= last:
            raise ValueError(
                f"point_of_no_return must be from 2 to {last}, not {self.point_of_no_return}"
            )
        if self.fix == self.fault:
            raise ValueError(f"fix and fault must differ, but both are {self.fix}")
        for call in (self.fix, self.fault):
            if call in self.filler:
                raise ValueError(f"filler must not contain fix or fault, but has {call}")

    def success_odds(self, request: ModelRequest) -> float:
        """The chance that a run continuing from `request` passes."""
        state = self._state(request)
        if state is not None:
            return 1.0 if state == self.fix else 0.0
        return 0.0 if _step(request) > self._decision_step() else self.pass_rate

    def complete(self, request: ModelRequest) -> ModelResponse:
        step = _step(request)
        decision_step = self._decision_step()
        if step == decision_step:
            # A str seed, unlike hash(), gives the same draw in every process.
            draw = random.Random(f"{self.seed}:{step}").random()
            call = self.fix if draw < self.success_odds(request) else self.fault
        elif step <= len(self.filler) + 1:
            call = self.filler[step - 1 if step < decision_step else step - 2]
        else:
            return ModelResponse(
                content=(TextBlock(text="Done."),),
                stop_reason="end_turn",
                usage=Usage(),
                model=request.model,
            )
        use = ToolUseBlock(id=f"sim-{step}", name=call.name, input=deepcopy(call.input))
        return ModelResponse(
            content=(use,), stop_reason="tool_use", usage=Usage(), model=request.model
        )

    def _decision_step(self) -> int:
        if self.point_of_no_return is not None:
            return self.point_of_no_return - 1
        return len(self.filler) + 1

    def _state(self, request: ModelRequest) -> ToolCall | None:
        """Whichever of `fix` or `fault` was applied last in the conversation."""
        blocks = [block for message in request.messages for block in message.content]
        failed = {b.tool_use_id for b in blocks if isinstance(b, ToolResultBlock) and b.is_error}
        state: ToolCall | None = None
        for block in blocks:
            if isinstance(block, ToolUseBlock) and block.id not in failed:
                call = ToolCall(block.name, block.input)
                if call in (self.fix, self.fault):
                    state = call
        return state


def _step(request: ModelRequest) -> int:
    return 1 + sum(message.role == "assistant" for message in request.messages)

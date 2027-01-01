"""Core types shared across agent-bisect. Definitions only, no behaviour.

- Conversation: provider-neutral messages and content blocks.
- `ModelClient`: one model call (Anthropic adapter, `ScriptedModel`, `SimulatedPolicy`).
- `Tool`: a tool the agent can call, jailed to its sandbox root.
- `Intervention`: what a replay changes at step k (`resample`, `policy`, `context`).
- `OracleResult`: the task's pass/fail check.
- `Run` and `Step`: rows of the `runs` and `steps` tables.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol

type JsonValue = str | int | float | bool | Sequence[JsonValue] | Mapping[str, JsonValue] | None
type JsonObject = Mapping[str, JsonValue]

# --- Conversation ---------------------------------------------------------------

type Role = Literal["user", "assistant"]


@dataclass(frozen=True, slots=True)
class TextBlock:
    text: str
    type: Literal["text"] = "text"


@dataclass(frozen=True, slots=True)
class ToolUseBlock:
    id: str
    name: str
    input: JsonObject
    type: Literal["tool_use"] = "tool_use"


@dataclass(frozen=True, slots=True)
class ToolResultBlock:
    tool_use_id: str
    content: str
    is_error: bool = False
    type: Literal["tool_result"] = "tool_result"


type ContentBlock = TextBlock | ToolUseBlock | ToolResultBlock


@dataclass(frozen=True, slots=True)
class Message:
    role: Role
    content: tuple[ContentBlock, ...]


# --- Model ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """What the model is told about a tool."""

    name: str
    description: str
    input_schema: JsonObject


@dataclass(frozen=True, slots=True)
class Usage:
    """One model call's token counts.

    `input_tokens` excludes both cache counts, so the input's size is the sum of the three.
    """

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0


type StopReason = Literal["end_turn", "tool_use", "max_tokens", "stop_sequence"]


@dataclass(frozen=True, slots=True)
class ModelRequest:
    model: str
    system: str
    messages: tuple[Message, ...]
    tools: tuple[ToolSpec, ...]
    max_tokens: int


@dataclass(frozen=True, slots=True)
class ModelResponse:
    content: tuple[ContentBlock, ...]
    stop_reason: StopReason
    usage: Usage
    model: str


class ModelClient(Protocol):
    """Makes one model call. Implementations must not mutate the request."""

    def complete(self, request: ModelRequest) -> ModelResponse: ...


# --- Tools ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Observation:
    """A tool's result: the text the model sees, plus structured data for the record."""

    content: str
    is_error: bool = False
    data: JsonObject = field(default_factory=lambda: {})


class Tool(Protocol):
    @property
    def spec(self) -> ToolSpec: ...

    @property
    def changes_files(self) -> bool:
        """Whether a call can change the workspace (so the loop must snapshot after it)."""
        ...

    def run(self, tool_input: JsonObject, root: Path) -> Observation:
        """Run inside `root`. Paths outside it must be rejected."""
        ...


# --- Interventions --------------------------------------------------------------

type Operator = Literal["resample", "policy", "context"]


@dataclass(frozen=True, slots=True)
class ReplayStart:
    """What a replay from step k starts with, before and after an intervention."""

    step: int
    model: str
    system: str
    messages: tuple[Message, ...]


class Intervention(Protocol):
    @property
    def operator(self) -> Operator: ...

    def describe(self) -> JsonObject:
        """The `intervention_diff` stored with the experiment."""
        ...

    def apply(self, start: ReplayStart) -> ReplayStart:
        """Return the changed start. Must not mutate `start`."""
        ...


# --- Oracle ---------------------------------------------------------------------

type OracleStatus = Literal["PASS", "FAIL", "ERROR", "TIMEOUT"]


@dataclass(frozen=True, slots=True)
class OracleResult:
    status: OracleStatus
    exit_code: int | None
    stderr: str
    failing_artifacts: tuple[str, ...] = ()

    @property
    def passed(self) -> bool:
        return self.status == "PASS"


# --- Runs and steps -------------------------------------------------------------

type RunStatus = Literal["PASS", "FAIL", "TIMEOUT", "BUDGET_EXCEEDED", "INTERRUPTED"]
"""`INTERRUPTED` also means "not judged yet": a run has it until a limit or the oracle
gives it another. An oracle `ERROR` is no verdict, so it leaves the run `INTERRUPTED`."""
type OperationName = Literal["chat", "execute_tool"]


@dataclass(frozen=True, slots=True)
class Run:
    run_id: str
    trace_id: str
    agent_version: str
    task_spec_hash: str
    initial_tree_sha: str
    final_status: RunStatus
    created_at: str
    parent_run_id: str | None = None
    replay_from_step: int | None = None
    oracle_exit_code: int | None = None
    oracle_stderr: str | None = None
    failing_artifacts: tuple[str, ...] = ()
    total_input_tokens: int = 0
    total_output_tokens: int = 0


@dataclass(frozen=True, slots=True)
class Step:
    step_id: str
    run_id: str
    step_index: int
    """1-based position k in the run."""
    span_id: str
    operation_name: OperationName
    prompt_messages_hash: str
    """SHA-256 of the exact messages the model was sent, in the blob store."""
    action_payload: JsonObject
    post_state_sha: str
    """Tree SHA of the workspace after this step (copied forward if unchanged)."""
    latency_ms: int
    """The model call only, without the tools."""
    model_name: str | None = None
    tool_name: str | None = None
    observation_payload: JsonObject | None = None
    input_tokens: int = 0
    """Cache reads and writes included."""
    output_tokens: int = 0

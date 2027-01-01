"""Builders for `Run` and `Step` records, with valid-looking ids and hashes.

Everything is derived from the run id and step index, so the same arguments
always build the same records.
"""

import hashlib
from dataclasses import dataclass, replace
from typing import Any

from agent_bisect.interfaces import Run, RunStatus, Step

CREATED_AT = "2026-01-01 00:00:00"


def sha256_hex(*parts: object) -> str:
    return hashlib.sha256("\x00".join(map(str, parts)).encode()).hexdigest()


def tree_sha(*parts: object) -> str:
    """A 40-hex string shaped like a git tree SHA."""
    return hashlib.sha1("\x00".join(map(str, parts)).encode()).hexdigest()


def make_run(run_id: str = "run_test", **overrides: Any) -> Run:
    run = Run(
        run_id=run_id,
        trace_id=sha256_hex("trace", run_id)[:32],
        agent_version="test-agent-1",
        task_spec_hash=sha256_hex("task", run_id),
        initial_tree_sha=tree_sha(run_id, 0),
        final_status="FAIL",
        created_at=CREATED_AT,
    )
    return replace(run, **overrides)


def make_step(run_id: str, step_index: int, **overrides: Any) -> Step:
    """A model step that writes a file, so its state differs from the previous step's."""
    step = Step(
        step_id=f"{run_id}-s{step_index:04d}",
        run_id=run_id,
        step_index=step_index,
        span_id=sha256_hex("span", run_id, step_index)[:16],
        operation_name="chat",
        prompt_messages_hash=sha256_hex("prompt", run_id, step_index),
        action_payload={
            "tool_calls": [
                {
                    "name": "write_file",
                    "input": {"path": f"file_{step_index}.txt", "content": f"step {step_index}\n"},
                }
            ],
            "stop_reason": "tool_use",
        },
        post_state_sha=tree_sha(run_id, step_index),
        latency_ms=100,
        model_name="test-model",
        tool_name="write_file",
        observation_payload={
            "results": [
                {
                    "tool_use_id": f"toolu_{step_index}",
                    "content": "ok",
                    "is_error": False,
                    "data": {},
                }
            ]
        },
        input_tokens=1000 + step_index,
        output_tokens=50,
    )
    return replace(step, **overrides)


@dataclass(frozen=True)
class RecordedRun:
    run: Run
    steps: tuple[Step, ...]


def build_recorded_run(
    n_steps: int,
    run_id: str = "run_test",
    *,
    status: RunStatus = "FAIL",
    unchanged_steps: frozenset[int] = frozenset(),
) -> RecordedRun:
    """A run of `n_steps` steps whose token totals equal the sum of its steps (I5).

    Steps in `unchanged_steps` read a file instead of writing one, so they carry
    the previous step's `post_state_sha` forward.
    """
    steps: list[Step] = []
    state = tree_sha(run_id, 0)
    for k in range(1, n_steps + 1):
        if k in unchanged_steps:
            step = make_step(
                run_id,
                k,
                action_payload={
                    "tool_calls": [{"name": "read_file", "input": {"path": "README.md"}}],
                    "stop_reason": "tool_use",
                },
                tool_name="read_file",
                post_state_sha=state,
            )
        else:
            step = make_step(run_id, k)
            state = step.post_state_sha
        steps.append(step)
    run = make_run(
        run_id,
        final_status=status,
        total_input_tokens=sum(s.input_tokens for s in steps),
        total_output_tokens=sum(s.output_tokens for s in steps),
    )
    return RecordedRun(run=run, steps=tuple(steps))

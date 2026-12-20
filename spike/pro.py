"""Pro-plan backend for the spike: the same agent, run through the Claude Agent SDK, so it
uses the Claude Code login (a Pro/Max plan) instead of an API key. See docs/spike.md.

The SDK drives a Claude Code subprocess. All of Claude Code's own tools, settings, hooks,
plugins, skills and MCP servers are switched off; the model gets only the spike's 4 tools,
which run here, in this process, through spike.run_tool (so run_tests stays sandboxed).

Recording: Claude Code keeps the conversation as a session transcript. After a fresh run,
each step k gets steps/k/workspace (the files before model call k) and steps/k/resume.json
(the session and the transcript entry to branch from). Replay forks the session at that
entry and sends one extra user message, REPLAY_NUDGE, because a resumed session needs a
new prompt to continue. The API backend has no such message.
"""

import asyncio
import json
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    HookMatcher,
    RateLimitEvent,
    ResultMessage,
    SystemMessage,
    UserMessage,
    create_sdk_mcp_server,
    get_session_messages,
    tool,
)

import spike as S

SERVER = "spike"
REPLAY_NUDGE = "Continue."

# Soft stop: once Claude Code reports a usage window (5-hour or weekly) at STOP_AT or more,
# or warns that one is close, the batch lets running runs finish but starts no new ones.
STOP_AT = 0.75
SOFT_STOP = threading.Event()


def _tool_names() -> list[str]:
    return [f"mcp__{SERVER}__{t['name']}" for t in S.TOOLS]


def _server(workspace: Path):
    def make(spec: dict):
        @tool(spec["name"], spec["description"], spec["input_schema"])
        async def handler(args: dict[str, Any]) -> dict[str, Any]:
            text, err = await asyncio.to_thread(S.run_tool, workspace, spec["name"], args)
            return {"content": [{"type": "text", "text": text}], "is_error": err}
        return handler
    return create_sdk_mcp_server(SERVER, tools=[make(t) for t in S.TOOLS])


def _usage(u: dict | None) -> dict:
    u = u or {}
    return {"input_tokens": u.get("input_tokens") or 0,
            "cache_read_input_tokens": u.get("cache_read_input_tokens") or 0,
            "cache_creation_input_tokens": u.get("cache_creation_input_tokens") or 0,
            "output_tokens": u.get("output_tokens") or 0}


def ensure_no_api_key() -> None:
    """The Claude Code subprocess would bill an API key in the environment instead of the
    plan. Drop it for this process."""
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        if os.environ.pop(var, None) is not None:
            print(f"[pro] ignoring {var} so the Pro plan login is used")


async def _agent(task: str, workspace: Path, out: Path, model: str, first_step: int,
                 resume: dict | None) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    S.CC_CWD.mkdir(parents=True, exist_ok=True)
    writes = out / "writes"

    async def snap_after_write(inp: Any, tool_use_id: str | None, _ctx: Any) -> dict:
        # Snapshot the workspace after every write, keyed by the tool call, so each step's
        # starting state can be rebuilt from the transcript afterwards (no timing races).
        if tool_use_id:
            await asyncio.to_thread(S.clone_dir, workspace, writes / tool_use_id)
        return {}

    # SERIAL_TOOLS: the Agent SDK has no switch for parallel tool use, so a second tool call in
    # the same model call is refused here, before it runs. tool_msg maps each tool call to its
    # model call; the receive loop fills it, and the hook waits briefly for that to happen.
    tool_msg: dict[str, str] = {}
    first_tool: dict[str, str] = {}

    async def one_tool_per_step(_inp: Any, tool_use_id: str | None, _ctx: Any) -> dict:
        if not S.SERIAL_TOOLS or not tool_use_id:
            return {}
        for _ in range(100):
            if tool_use_id in tool_msg:
                break
            await asyncio.sleep(0.03)
        msg = tool_msg.get(tool_use_id)
        if msg is None or first_tool.get(msg) == tool_use_id:
            return {}
        return {"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": "Not run: only one tool call per response is allowed. "
                                        "Make this call again in your next response if you still need it."}}

    opts = ClaudeAgentOptions(
        model=model, effort=S.EFFORT.get(model), system_prompt=S.SYSTEM,
        tools=[], mcp_servers={SERVER: _server(workspace)}, strict_mcp_config=True,
        allowed_tools=_tool_names(), permission_mode="dontAsk",
        setting_sources=[], skills=[], cwd=str(S.CC_CWD),
        # Claude Code's turn count isn't the number of model calls (it counts tool results
        # too), so steps are capped below instead, the same way as the API backend.
        max_turns=10_000,
        hooks={"PostToolUse": [HookMatcher(matcher=f"mcp__{SERVER}__write_file",
                                           hooks=[snap_after_write])],
               "PreToolUse": [HookMatcher(matcher=None, hooks=[one_tool_per_step])]},
    )
    if resume:
        opts.resume, opts.resume_session_at, opts.fork_session = (
            resume["session_id"], resume["resume_at"], True)
    prompt = REPLAY_NUDGE if resume else S.prompt_for(task)

    tokens = {"input": 0, "output": 0, "cache_read": 0}
    status, step, session_id = "done", first_step - 1, None
    cur_id: str | None = None
    cur_usage: dict = {}

    def settle() -> None:
        # Charge the finished model call once. Streamed messages carry correct input counts
        # but only the starting output count; output is reconciled from the final result.
        if cur_id is not None:
            u = _usage(cur_usage)
            i, o = S.charge(model, u)
            tokens["input"] += i
            tokens["output"] += o
            tokens["cache_read"] += u["cache_read_input_tokens"]

    def reconcile(final: dict | None) -> None:
        f = _usage(final)
        total_in = f["input_tokens"] + f["cache_read_input_tokens"] + f["cache_creation_input_tokens"]
        delta = {"input_tokens": max(0, total_in - tokens["input"]), "cache_read_input_tokens": 0,
                 "cache_creation_input_tokens": 0,
                 "output_tokens": max(0, f["output_tokens"] - tokens["output"])}
        i, o = S.charge(model, delta)
        tokens["input"] += i
        tokens["output"] += o
        tokens["cache_read"] = max(tokens["cache_read"], f["cache_read_input_tokens"])

    log = open(out / "log.txt", "a")
    try:
        async with ClaudeSDKClient(opts) as client:
            await client.query(prompt)
            async for m in client.receive_response():
                if isinstance(m, SystemMessage) and m.subtype == "init":
                    (out / "init.json").write_text(json.dumps(m.data, indent=1, default=str))
                elif isinstance(m, AssistantMessage) and m.parent_tool_use_id is None:
                    session_id = m.session_id or session_id
                    if m.error == "rate_limit":
                        status = "rate_limited"
                    if m.message_id != cur_id:
                        settle()
                        cur_id, step = m.message_id, step + 1
                        if step > S.MAX_STEPS:
                            # The API backend never makes this call; here it was already made,
                            # so stop before its tools run (best effort) and don't count it.
                            status, step = "max_steps", step - 1
                            await client.interrupt()
                        elif S.budget()["input"] >= S.INPUT_TOKEN_CAP:
                            status = "budget_stopped"
                            log.write(f"STOPPED: input-token cap of {S.INPUT_TOKEN_CAP:,} reached\n")
                            await client.interrupt()
                    cur_usage = m.usage or cur_usage
                    for b in m.content:
                        kind = type(b).__name__
                        if kind == "TextBlock" and b.text:
                            log.write(f"[{step}] say: {b.text[:300]!r}\n")
                        elif kind == "ToolUseBlock":
                            tool_msg[b.id] = m.message_id
                            first_tool.setdefault(m.message_id, b.id)
                            log.write(f"[{step}] {b.name.split('__')[-1]}({json.dumps(b.input)[:120]})\n")
                    if m.stop_reason == "refusal":
                        status = "refusal"
                elif isinstance(m, UserMessage) and isinstance(m.content, list):
                    for b in m.content:
                        if type(b).__name__ == "ToolResultBlock":
                            text = b.content if isinstance(b.content, str) else json.dumps(b.content)
                            log.write(f"[{step}]   -> {text[:160]!r}\n")
                elif isinstance(m, RateLimitEvent):
                    rl = m.rate_limit_info
                    note = (f"usage {rl.rate_limit_type}: {rl.status}, utilization {rl.utilization}, "
                            f"resets at {rl.resets_at}")
                    log.write(f"[{step}] {note}\n")
                    with open(S.RUNS / "usage_events.log", "a") as f:
                        f.write(f"{time.strftime('%H:%M:%S')} {out.relative_to(S.RUNS)} {note}\n")
                    if rl.status == "rejected":
                        status = "rate_limited"
                    if rl.status != "allowed" or (rl.utilization or 0) >= STOP_AT:
                        SOFT_STOP.set()
                elif isinstance(m, ResultMessage):
                    session_id = m.session_id
                    settle()
                    cur_id = None
                    reconcile(m.usage)
                    (out / "sdk_result.json").write_text(json.dumps(
                        {"subtype": m.subtype, "num_turns": m.num_turns, "usage": m.usage,
                         "errors": m.errors, "api_error_status": m.api_error_status,
                         "terminal_reason": m.terminal_reason}, indent=1, default=str))
                    if m.api_error_status == 429:
                        status = "rate_limited"
                    elif m.is_error and status == "done" and m.subtype != "error_during_execution":
                        status = f"error:{m.subtype}"
            settle()
    finally:
        log.close()

    passed, oracle_out = S.oracle(task, workspace)
    (out / "oracle.txt").write_text(oracle_out)
    result = {"task": task, "model": model, "backend": "pro", "serial_tools": S.SERIAL_TOOLS, "effort": S.EFFORT.get(model), "status": status, "passed": passed,
              "first_step": first_step, "last_step": step, "tokens": tokens,
              "session_id": session_id}
    (out / "result.json").write_text(json.dumps(result, indent=1))
    S.clone_dir(workspace, out / "final")
    if session_id:
        _save_transcript(out, session_id)
    return result


def _save_transcript(out: Path, session_id: str) -> None:
    msgs = get_session_messages(session_id, directory=str(S.CC_CWD))
    (out / "transcript.json").write_text(json.dumps(
        [{"type": x.type, "uuid": x.uuid, "message": x.message} for x in msgs], indent=1, default=str))


def _index_steps(task: str, out: Path, session_id: str) -> None:
    """From a fresh run's transcript, write steps/k/{resume.json,workspace} for every step."""
    msgs = get_session_messages(session_id, directory=str(S.CC_CWD))
    writes = out / "writes"
    last_write: str | None = None
    prev_uuid: str | None = None
    seen: set[str] = set()
    step = 0
    for x in msgs:
        msg = x.message or {}
        if x.type == "assistant" and msg.get("id") not in seen:
            seen.add(msg.get("id"))
            step += 1
            sdir = out / "steps" / str(step)
            sdir.mkdir(parents=True, exist_ok=True)
            # Step 1 replays as a fresh start (no nudge), the same as the API backend.
            resume_at = prev_uuid if step > 1 else None
            (sdir / "resume.json").write_text(json.dumps(
                {"session_id": session_id, "resume_at": resume_at, "after_write": last_write}))
            src = writes / last_write if last_write else S.TASKS / task / "repo"
            S.clone_dir(src, sdir / "workspace")
        if x.type == "assistant":
            for b in msg.get("content") or []:
                if b.get("type") == "tool_use" and b.get("name", "").endswith("__write_file") \
                        and (writes / b["id"]).exists():
                    last_write = b["id"]
        prev_uuid = x.uuid


def fresh_run(task: str, model: str) -> dict:
    import tempfile
    import uuid
    out = S.RUNS / task / f"run-{uuid.uuid4().hex[:6]}"
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        S.clone_dir(S.TASKS / task / "repo", ws)
        r = asyncio.run(_agent(task, ws, out, model, 1, None))
    if r["session_id"]:
        _index_steps(task, out, r["session_id"])
    shutil.rmtree(out / "writes", ignore_errors=True)  # folded into steps/k/workspace
    return r


def replay(run_dir: Path, step: int, model: str) -> dict:
    import tempfile
    import uuid
    run_dir = Path(run_dir).resolve()
    task = json.loads((run_dir / "result.json").read_text())["task"]
    sdir = run_dir / "steps" / str(step)
    resume = json.loads((sdir / "resume.json").read_text())
    out = run_dir / "replays" / f"step{step}-{model}-{uuid.uuid4().hex[:6]}"
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        S.clone_dir(sdir / "workspace", ws)
        r = asyncio.run(_agent(task, ws, out, model, step,
                               resume if resume["resume_at"] else None))
    shutil.rmtree(out / "writes", ignore_errors=True)
    return r

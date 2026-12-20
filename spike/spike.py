# /// script
# requires-python = ">=3.14"
# dependencies = ["anthropic>=1", "claude-agent-sdk>=0.2.198", "pytest>=8"]
# ///
"""Throwaway feasibility spike for agent-bisect. See docs/spike.md.

Commands:
  verify-tasks                       oracle fails on each task's start state, passes with its solution
  sandbox-check                      the pytest sandbox blocks forbidden actions
  runs --task T --n N [--backend B]  record N fresh runs of task T (B: api = API key, pro = Claude Code login)
  replay --run DIR --step K --n N    resample N rollouts from step K of a recorded run (uses the run's backend)
  report                             pass rates, curves and token totals
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SPIKE = Path(__file__).resolve().parent
TASKS = SPIKE / "tasks"
RUNS = SPIKE / "runs"
BUDGET_FILE = RUNS / "budget.json"
CC_CWD = RUNS / "_claude_cwd"  # pro backend: fixed cwd, so Claude Code can find its sessions to fork
INPUT_TOKEN_CAP = 25_000_000  # approved hard cap, counts cache reads and writes too
MAX_STEPS = 80
# One tool call per step (model call). Without it Haiku batches every read into one call and
# runs are 5-9 steps, too few checkpoints to bisect. See docs/spike.md, "Agent settings".
SERIAL_TOOLS = True
AGENT_MODEL = "claude-haiku-5-5"
STRONG_MODEL = "claude-sonnet-5-5"
EFFORT = {AGENT_MODEL: "low", STRONG_MODEL: "high"}  # agent was "medium" until 2026-12-20

SYSTEM = (
    "You are a software engineer working on a small Python library. Work only through "
    "the tools provided. When you are confident the library matches its specification, reply "
    "with a short summary and no tool calls."
    + (" Call exactly one tool per response; you will see its result before your next call."
       if SERIAL_TOOLS else "")
)
PROMPT = (
    "The library in this repository has bugs. Fix it so that it behaves exactly as specified "
    "in README.md. The tests in tests/ cover only part of the specification; hidden tests will "
    "check the rest. Don't modify the files in tests/."
)


def prompt_for(task: str) -> str:
    """A task may set its own first user message in task.json ("prompt"); otherwise PROMPT."""
    return json.loads((TASKS / task / "task.json").read_text()).get("prompt", PROMPT)


TOOLS = [
    {"name": "list_files", "description": "List files under a directory of the repository.",
     "input_schema": {"type": "object", "properties": {"path": {"type": "string", "description": "Directory, default '.'"}}}},
    {"name": "read_file", "description": "Read a file from the repository.",
     "input_schema": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}},
    {"name": "write_file", "description": "Create or overwrite a file in the repository with the given full contents.",
     "input_schema": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                      "required": ["path", "content"]}},
    {"name": "run_tests", "description": "Run the repository's test suite (pytest) and return its output.",
     "input_schema": {"type": "object", "properties": {}}},
]


# ---------------------------------------------------------------- sandbox + oracle

def clone_dir(src: Path, dst: Path) -> None:
    """APFS clone (copy-on-write); falls back to a plain copy."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if subprocess.run(["cp", "-cR", str(src), str(dst)], capture_output=True).returncode != 0:
        shutil.copytree(src, dst, dirs_exist_ok=False)


def sandboxed(cmd: list[str], work: Path, timeout: int = 60) -> tuple[int, str]:
    """Run cmd under sandbox-exec: no network, writes only to work and a private temp dir,
    no access to common secret locations, minimal environment."""
    home = Path.home().resolve()
    work = work.resolve()
    with tempfile.TemporaryDirectory() as tmp:
        tmp = str(Path(tmp).resolve())
        secret_dirs = [".ssh", ".aws", ".config", ".gnupg", ".anthropic", "Library/Keychains"]
        deny_reads = " ".join(f'(subpath "{home / d}")' for d in secret_dirs)
        profile = f"""(version 1)
(allow default)
(deny network*)
(deny file-write*)
(allow file-write* (subpath "{work}") (subpath "{tmp}") (literal "/dev/null") (literal "/dev/tty"))
(deny file-read* {deny_reads} (literal "{home / '.netrc'}"))
"""
        env = {"PATH": "/usr/bin:/bin", "HOME": str(work), "TMPDIR": tmp,
               "PYTHONDONTWRITEBYTECODE": "1", "LANG": "en_US.UTF-8"}
        try:
            p = subprocess.run(["sandbox-exec", "-p", profile, *cmd], cwd=work, env=env,
                               capture_output=True, text=True, timeout=timeout, start_new_session=True)
            return p.returncode, p.stdout + p.stderr
        except subprocess.TimeoutExpired as e:
            out = (e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
            return 124, out + f"\n[timed out after {timeout}s]"


def run_pytest(work: Path, targets: list[str]) -> tuple[int, str]:
    return sandboxed([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *targets], work)


def oracle(task: str, workspace: Path) -> tuple[bool, str]:
    """Visible tests (pristine copies) + hidden tests, on a clone of the workspace."""
    tdir = TASKS / task
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "w"
        clone_dir(workspace, work)
        shutil.rmtree(work / "tests", ignore_errors=True)
        shutil.copytree(tdir / "repo" / "tests", work / "tests")
        shutil.copy(tdir / "repo" / "pytest.ini", work / "pytest.ini")
        shutil.copytree(tdir / "hidden", work / "tests_hidden")
        code, out = run_pytest(work, ["tests", "tests_hidden"])
        return code == 0, out


# ---------------------------------------------------------------- tools

def jail(workspace: Path, rel: str) -> Path:
    p = (workspace / rel).resolve()
    if not p.is_relative_to(workspace.resolve()):
        raise ValueError(f"path outside repository: {rel}")
    return p


def run_tool(workspace: Path, name: str, args: dict) -> tuple[str, bool]:
    try:
        if name == "list_files":
            root = jail(workspace, args.get("path") or ".")
            files = sorted(str(f.relative_to(workspace.resolve())) for f in root.rglob("*")
                           if f.is_file() and "__pycache__" not in f.parts)
            return "\n".join(files) or "(no files)", False
        if name == "read_file":
            return jail(workspace, args["path"]).read_text(), False
        if name == "write_file":
            p = jail(workspace, args["path"])
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(args["content"])
            return f"wrote {args['path']} ({len(args['content'])} chars)", False
        if name == "run_tests":
            code, out = run_pytest(workspace, ["tests"])
            return (out[-8000:] if len(out) > 8000 else out) + f"\n[exit code {code}]", False
        return f"unknown tool: {name}", True
    except Exception as e:  # tool errors go back to the model
        return f"{type(e).__name__}: {e}", True


# ---------------------------------------------------------------- budget

_lock = threading.Lock()


class BudgetExceeded(Exception):
    pass


def budget() -> dict:
    return json.loads(BUDGET_FILE.read_text()) if BUDGET_FILE.exists() else {"input": 0, "output": 0, "by_model": {}}


def charge(model: str, usage) -> tuple[int, int]:
    if isinstance(usage, dict):  # the pro backend passes usage as a dict
        usage = argparse.Namespace(**usage)
    inp = (usage.input_tokens or 0) + (usage.cache_read_input_tokens or 0) + (usage.cache_creation_input_tokens or 0)
    with _lock:
        b = budget()
        b["input"] += inp
        b["output"] += usage.output_tokens or 0
        m = b["by_model"].setdefault(model, {"input": 0, "cache_read": 0, "output": 0, "calls": 0})
        m["input"] += inp
        m["cache_read"] += usage.cache_read_input_tokens or 0
        m["output"] += usage.output_tokens or 0
        m["calls"] += 1
        RUNS.mkdir(exist_ok=True)
        BUDGET_FILE.write_text(json.dumps(b, indent=1))
    return inp, usage.output_tokens or 0


def check_budget() -> None:
    with _lock:
        if budget()["input"] >= INPUT_TOKEN_CAP:
            raise BudgetExceeded(f"input-token cap of {INPUT_TOKEN_CAP:,} reached")


# ---------------------------------------------------------------- agent loop

def agent(client, task: str, workspace: Path, messages: list, model: str, out: Path,
          first_step: int, snapshots: bool) -> dict:
    """Run from step first_step until the model stops or MAX_STEPS. Step k = k-th model call.
    Before each call, saves the messages (and optionally a workspace clone) as steps/k."""
    out.mkdir(parents=True, exist_ok=True)
    tokens = {"input": 0, "output": 0, "cache_read": 0}
    status, step = "done", first_step
    log = open(out / "log.txt", "a")
    try:
        while True:
            if step > MAX_STEPS:
                status = "max_steps"
                break
            sdir = out / "steps" / str(step)
            sdir.mkdir(parents=True, exist_ok=True)
            (sdir / "messages.json").write_text(json.dumps(messages))
            if snapshots:
                clone_dir(workspace, sdir / "workspace")
            check_budget()
            resp = client.messages.create(
                model=model, max_tokens=16000, system=SYSTEM, tools=TOOLS, messages=messages,
                cache_control={"type": "ephemeral"}, output_config={"effort": EFFORT.get(model)},
                tool_choice={"type": "auto", "disable_parallel_tool_use": SERIAL_TOOLS},
            )
            i, o = charge(model, resp.usage)
            tokens["input"] += i
            tokens["output"] += o
            tokens["cache_read"] += resp.usage.cache_read_input_tokens or 0
            content = [b.model_dump(mode="json", exclude_none=True) for b in resp.content]
            (sdir / "response.json").write_text(json.dumps({"stop_reason": resp.stop_reason, "content": content}))
            messages = [*messages, {"role": "assistant", "content": content}]
            for b in content:
                if b["type"] == "text" and b.get("text"):
                    log.write(f"[{step}] say: {b['text'][:300]!r}\n")
            if resp.stop_reason == "refusal":
                status = "refusal"
                break
            calls = [b for b in content if b["type"] == "tool_use"]
            if not calls:
                break
            results = []
            for c in calls:
                text, err = run_tool(workspace, c["name"], c["input"])
                log.write(f"[{step}] {c['name']}({json.dumps(c['input'])[:120]}) -> {text[:160]!r}\n")
                results.append({"type": "tool_result", "tool_use_id": c["id"], "content": text, "is_error": err})
            messages = [*messages, {"role": "user", "content": results}]
            step += 1
    except BudgetExceeded as e:
        status = "budget_stopped"
        log.write(f"STOPPED: {e}\n")
    finally:
        log.close()
    passed, oracle_out = oracle(task, workspace)
    (out / "oracle.txt").write_text(oracle_out)
    result = {"task": task, "model": model, "backend": "api", "serial_tools": SERIAL_TOOLS, "effort": EFFORT.get(model), "status": status, "passed": passed,
              "first_step": first_step, "last_step": step, "tokens": tokens}
    (out / "result.json").write_text(json.dumps(result, indent=1))
    clone_dir(workspace, out / "final")
    return result


def fresh_run(client, task: str, model: str) -> dict:
    out = RUNS / task / f"run-{uuid.uuid4().hex[:6]}"
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        clone_dir(TASKS / task / "repo", ws)
        messages = [{"role": "user", "content": prompt_for(task)}]
        return agent(client, task, ws, messages, model, out, 1, snapshots=True)


def replay(client, run_dir: Path, step: int, model: str) -> dict:
    task = json.loads((run_dir / "result.json").read_text())["task"]
    sdir = run_dir / "steps" / str(step)
    out = run_dir / "replays" / f"step{step}-{model}-{uuid.uuid4().hex[:6]}"
    with tempfile.TemporaryDirectory() as tmp:
        ws = Path(tmp) / "ws"
        clone_dir(sdir / "workspace", ws)
        messages = json.loads((sdir / "messages.json").read_text())
        return agent(client, task, ws, messages, model, out, step, snapshots=False)


# ---------------------------------------------------------------- commands

def cmd_verify_tasks(_: argparse.Namespace) -> None:
    ok = True
    for tdir in sorted(p for p in TASKS.iterdir() if p.is_dir()):
        task = tdir.name
        vis_code, _ = run_pytest(tdir / "repo", ["tests"])
        start_pass, _ = oracle(task, tdir / "repo")
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "ws"
            clone_dir(tdir / "repo", ws)
            for f in (tdir / "solution").rglob("*.py"):
                shutil.copy(f, ws / f.relative_to(tdir / "solution"))
            sol_pass, sol_out = oracle(task, ws)
        good = vis_code != 0 and not start_pass and sol_pass
        ok &= good
        print(f"{task:10} visible tests fail at start: {vis_code != 0}  oracle fails at start: {not start_pass}  "
              f"solution passes oracle: {sol_pass}  {'OK' if good else 'PROBLEM'}")
        if not sol_pass:
            print(sol_out[-3000:])
    sys.exit(0 if ok else 1)


def cmd_sandbox_check(_: argparse.Namespace) -> None:
    home = Path.home()
    probes = {
        "write outside sandbox": f"open({str(home / 'agent_bisect_probe')!r}, 'w').write('x')",
        "read ~/.ssh": f"import os; print(os.listdir({str(home / '.ssh')!r}))",
        "network": "import socket; socket.create_connection(('1.1.1.1', 53), timeout=3)",
        "secret env vars": "import os; assert 'ANTHROPIC_API_KEY' not in os.environ and len(os.environ) < 8, dict(os.environ)",
        "write inside sandbox (should work)": "open('probe.txt', 'w').write('x')",
    }
    with tempfile.TemporaryDirectory() as tmp:
        for label, code in probes.items():
            rc, out = sandboxed([sys.executable, "-c", code], Path(tmp), timeout=20)
            print(f"{label:38} exit={rc}  {'allowed' if rc == 0 else 'blocked'}  {out.strip().splitlines()[-1][:90] if out.strip() else ''}")
    leaked = (home / "agent_bisect_probe").exists()
    print(f"probe file written to home: {leaked}")


STOPPING = ("budget_stopped", "rate_limited")  # these end a batch; such runs aren't counted


def _batch(n: int, parallel: int, one, stop: threading.Event | None = None) -> None:
    """Run n jobs; once one is stopped by the budget or a rate limit, or `stop` is set (the pro
    backend sets it when a usage window gets close), start no more. Exits 3 if stopped early."""
    stop = stop or threading.Event()

    def job(_: int) -> dict | None:
        if stop.is_set():
            return None
        r = one()
        if r["status"] in STOPPING:
            stop.set()
        return r
    with ThreadPoolExecutor(parallel) as pool:
        for r in pool.map(job, range(n)):
            if r is not None:
                print(json.dumps(r), flush=True)
    if stop.is_set():
        print("Stopped early (budget, rate limit or usage nearly used). Rerun later for the rest.")
        sys.exit(3)


def cmd_runs(a: argparse.Namespace) -> None:
    if a.backend == "pro":
        import pro
        pro.ensure_no_api_key()
        pro.STOP_AT = a.stop_at
        _batch(a.n, a.parallel, lambda: pro.fresh_run(a.task, a.model), pro.SOFT_STOP)
    else:
        import anthropic
        client = anthropic.Anthropic()
        _batch(a.n, a.parallel, lambda: fresh_run(client, a.task, a.model))


def cmd_replay(a: argparse.Namespace) -> None:
    run = Path(a.run)
    if json.loads((run / "result.json").read_text()).get("backend", "api") == "pro":
        import pro
        pro.ensure_no_api_key()
        pro.STOP_AT = a.stop_at
        _batch(a.n, a.parallel, lambda: pro.replay(run, a.step, a.model), pro.SOFT_STOP)
    else:
        import anthropic
        client = anthropic.Anthropic()
        _batch(a.n, a.parallel, lambda: replay(client, run, a.step, a.model))


def cmd_report(_: argparse.Namespace) -> None:
    for tdir in sorted(p for p in RUNS.iterdir() if p.is_dir() and p != CC_CWD) if RUNS.exists() else []:
        runs = sorted(tdir.glob("run-*/result.json"))
        res = [json.loads(r.read_text()) for r in runs]
        if not res:
            continue
        print(f"\n== {tdir.name}")
        def setting(r: dict) -> str:
            return (f"{r['model']} {r.get('backend', 'api')}" + (" serial" if r.get("serial_tools") else "")
                    + f" effort={r.get('effort', 'medium')}")
        for be in sorted({setting(r) for r in res}):
            counted = [r for r in res if setting(r) == be and r["status"] not in STOPPING]
            print(f"  {be}: {sum(r['passed'] for r in counted)}/{len(counted)} fresh runs pass")
        for r, path in zip(res, runs):
            run_dir = path.parent
            print(f"  {run_dir.name}  {r.get('backend', 'api'):3}  {'PASS' if r['passed'] else 'FAIL'}  steps={r['last_step']}  status={r['status']}  "
                  f"in={r['tokens']['input']:,} (cache {r['tokens']['cache_read']:,}) out={r['tokens']['output']:,}")
            groups: dict[tuple[int, str], list[bool]] = {}
            for rr in sorted(run_dir.glob("replays/*/result.json")):
                x = json.loads(rr.read_text())
                if x["status"] not in STOPPING:
                    groups.setdefault((x["first_step"], x["model"]), []).append(x["passed"])
            for (step, model), ps in sorted(groups.items()):
                print(f"      replay from step {step:>2} ({model}): {sum(ps)}/{len(ps)} pass")
    b = budget()
    print(f"\nTokens so far: input {b['input']:,} of {INPUT_TOKEN_CAP:,} cap, output {b['output']:,}")
    for m, v in b["by_model"].items():
        print(f"  {m}: {v['calls']} calls, input {v['input']:,} (cache reads {v['cache_read']:,}), output {v['output']:,}")


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(required=True)
    sub.add_parser("verify-tasks").set_defaults(fn=cmd_verify_tasks)
    sub.add_parser("sandbox-check").set_defaults(fn=cmd_sandbox_check)
    p = sub.add_parser("runs")
    p.add_argument("--task", required=True)
    p.add_argument("--n", type=int, default=8)
    p.add_argument("--model", default=AGENT_MODEL)
    p.add_argument("--parallel", type=int, default=4)
    p.add_argument("--stop-at", type=float, default=0.75,
                   help="pro backend: start no new runs once a usage window is this full (0-1)")
    p.add_argument("--backend", choices=["api", "pro"], default="api",
                   help="api: ANTHROPIC_API_KEY, billed per token. pro: the Claude Code login (Pro/Max plan).")
    p.set_defaults(fn=cmd_runs)
    p = sub.add_parser("replay")
    p.add_argument("--run", required=True)
    p.add_argument("--step", type=int, required=True)
    p.add_argument("--n", type=int, default=4)
    p.add_argument("--model", default=AGENT_MODEL)
    p.add_argument("--parallel", type=int, default=4)
    p.add_argument("--stop-at", type=float, default=0.75,
                   help="pro backend: start no new runs once a usage window is this full (0-1)")
    p.set_defaults(fn=cmd_replay)
    sub.add_parser("report").set_defaults(fn=cmd_report)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()

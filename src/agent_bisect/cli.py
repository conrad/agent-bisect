"""Command-line entry point."""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import get_args

from agent_bisect.gitcheck import GitError, require_git
from agent_bisect.interfaces import RunStatus
from agent_bisect.recorder import (
    HARNESS_ERRORS,
    ModelFactory,
    NotJudgedError,
    open_stores,
    record,
    task_id,
)
from agent_bisect.repository import list_runs
from agent_bisect.task_file import TaskFile, TaskFileError, find_tasks, load_task

DATA_DIR = ".agent-bisect"
"""In the current directory."""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-bisect",
        description=(
            "Find the step where a failed LLM agent run became unrecoverable, "
            "by replaying it from saved checkpoints."
        ),
    )
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")

    run_parser = commands.add_parser("run", help="record a run of a task, and judge it")
    source = run_parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--task", type=Path, metavar="FILE", help="a task file")
    source.add_argument("--suite", type=Path, metavar="DIR", help="a directory of task files")
    run_parser.add_argument(
        "--oracle-cmd", metavar="COMMAND", help="the oracle, in place of the task file's command"
    )

    list_parser = commands.add_parser("list", help="list recorded runs, newest first")
    list_parser.add_argument(
        "--status", choices=get_args(RunStatus.__value__), help="only runs with this status"
    )
    return parser


def main(argv: Sequence[str] | None = None, *, new_model: ModelFactory | None = None) -> int:
    """Run the command line. `new_model` gives the model that `run` calls for a task."""
    args = build_parser().parse_args(argv)
    try:
        require_git()
    except GitError as e:
        _error(e)
        return 2
    if args.command == "run":
        return _run(args.task, args.suite, args.oracle_cmd, new_model)
    if args.command == "list":
        return _list(args.status)
    return 0


def run() -> None:
    """Console-script entry point."""
    sys.exit(main())


def _run(
    task_path: Path | None,
    suite: Path | None,
    oracle_cmd: str | None,
    new_model: ModelFactory | None,
) -> int:
    try:
        paths = [task_path] if suite is None else find_tasks(suite)
    except TaskFileError as e:
        _error(e)
        return 2
    # All of them first, so that a bad file is found before any tokens are spent.
    tasks: list[TaskFile] = []
    invalid = False
    for path in paths:
        assert path is not None  # the parser requires --task or --suite
        try:
            tasks.append(load_task(path, oracle_cmd))
        except TaskFileError as e:
            _error(e)
            invalid = True
    if invalid:
        return 2
    if new_model is None:
        _error("can't call a model yet: this version has no model adapter, so nothing was run")
        return 2

    exit_code = 0
    try:
        with open_stores(Path.cwd() / DATA_DIR) as stores:
            for task in tasks:
                try:
                    recorded = record(task, new_model(task), stores)
                except (NotJudgedError, *HARNESS_ERRORS) as e:
                    _error(f"task {task.id}: {e}")
                    exit_code = 2
                    continue
                print(recorded.run_id, recorded.final_status, task.id, flush=True)
    except HARNESS_ERRORS as e:
        _error(e)
        return 2
    return exit_code


def _list(status: RunStatus | None) -> int:
    data = Path.cwd() / DATA_DIR
    # Looked for first, as opening the stores would create it.
    if not (data / "traces.db").exists():
        print(f"No runs: there's no database at {DATA_DIR}/traces.db here.")
        return 0
    rows = [("RUN", "STATUS", "TASK", "TOKENS", "CREATED (UTC)")]
    try:
        with open_stores(data) as stores:
            for recorded in list_runs(stores.conn, status):
                rows.append(
                    (
                        recorded.run_id,
                        recorded.final_status,
                        task_id(stores.blobs, recorded) or "?",
                        str(recorded.total_input_tokens + recorded.total_output_tokens),
                        recorded.created_at,
                    )
                )
    except HARNESS_ERRORS as e:
        _error(e)
        return 2
    widths = [max(map(len, column)) for column in zip(*rows, strict=True)]
    for row in rows:
        print(
            "  ".join(cell.ljust(width) for cell, width in zip(row, widths, strict=True)).rstrip()
        )
    return 0


def _error(message: object) -> None:
    print(f"agent-bisect: error: {message}", file=sys.stderr)

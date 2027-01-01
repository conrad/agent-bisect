"""Task files: one task for the built-in harness, as JSON (`schemas/task.schema.json`).

A file is checked in full before anything runs, as a run costs tokens. That includes what
the schema lets through and would only fail later, such as an oracle that can't be started.
"""

import json
import math
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_bisect.interfaces import JsonObject
from agent_bisect.oracle import DEFAULT_TIMEOUT_S, OracleSpec
from agent_bisect.schema import validate

DEFAULT_MAX_STEPS = 80
"""The task schema's default."""
DEFAULT_SYSTEM = (
    "You are a coding agent working in a project directory. Use the tools to read, change "
    "and test the code. Paths are relative to that directory. Nobody can answer questions, "
    "so make reasonable decisions yourself. When the task is done, reply without calling a "
    "tool."
)


class TaskFileError(ValueError):
    """A task file or suite can't be used. The message starts with its path."""


@dataclass(frozen=True, slots=True, kw_only=True)
class TaskFile:
    id: str
    prompt: str
    system: str
    workspace: Path
    """Absolute."""
    max_steps: int
    max_total_tokens: int | None
    network: bool
    """For the `bash` tool. The oracle's network stays off."""
    oracle: OracleSpec
    document: JsonObject
    """What is stored: the file with the defaults filled in and `--oracle-cmd` applied.
    `workspace` stays as written, so it doesn't depend on the machine."""


def load_task(path: Path, oracle_cmd: str | None = None) -> TaskFile:
    """Read the task file at `path`. `oracle_cmd` replaces its `oracle.command`."""
    try:
        return _load(path, oracle_cmd)
    except OSError as error:
        problem = f"can't be read: {error.strerror}"
    except UnicodeDecodeError as error:
        problem = f"not UTF-8: {error}"
    except json.JSONDecodeError as error:
        problem = f"not JSON: {error}"
    except (ValueError, OverflowError) as error:
        problem = str(error)
    raise TaskFileError(f"{path}: {problem}")


def find_tasks(directory: Path) -> list[Path]:
    """The task files of a suite: the `*.json` files directly in `directory`, by name."""
    if not directory.is_dir():
        raise TaskFileError(f"{directory}: not a directory")
    try:
        entries = list(directory.iterdir())
    except OSError as error:
        raise TaskFileError(f"{directory}: can't be read: {error.strerror}") from None
    found = sorted(p for p in entries if p.name.endswith(".json") and not p.is_dir())
    if not found:
        raise TaskFileError(f"{directory}: holds no *.json file")
    return found


def _load(path: Path, oracle_cmd: str | None) -> TaskFile:
    document: Any = json.loads(path.read_bytes().decode())
    validate("task", document)
    task_id: str = document["id"]
    # The schema's `$` also matches just before a final newline.
    if task_id.endswith("\n"):
        raise ValueError(f"the id ends in a newline: {task_id!r}")
    workspace = path.parent / document["workspace"]
    if not workspace.is_dir():
        raise ValueError(f"the workspace isn't a directory: {str(workspace)!r}")

    oracle: dict[str, Any] = dict(document.get("oracle", {}))
    if oracle_cmd is not None:
        oracle["command"] = _split(oracle_cmd)
    if "command" not in oracle:
        raise ValueError("there's no oracle: add one to the file, or use --oracle-cmd")
    for argument in oracle["command"]:
        if "\0" in argument:
            raise ValueError(f"the oracle command holds a NUL: {argument!r}")
        # Raises `UnicodeEncodeError`, a `ValueError`, for a lone surrogate.
        argument.encode()
    oracle.setdefault("timeout_s", DEFAULT_TIMEOUT_S)
    if not math.isfinite(oracle["timeout_s"]):
        raise ValueError(f"the oracle's timeout_s must be finite: {oracle['timeout_s']}")

    # The schema counts `5.0` as an integer, and `range` doesn't.
    limits = {name: int(value) for name, value in document.get("limits", {}).items()}
    limits.setdefault("max_steps", DEFAULT_MAX_STEPS)
    document.setdefault("system", DEFAULT_SYSTEM)
    document.setdefault("network", False)
    document["oracle"] = oracle
    document["limits"] = limits
    return TaskFile(
        id=task_id,
        prompt=document["prompt"],
        system=document["system"],
        workspace=workspace.resolve(),
        max_steps=limits["max_steps"],
        max_total_tokens=limits.get("max_tokens"),
        network=document["network"],
        oracle=OracleSpec(
            command=tuple(oracle["command"]),
            timeout_s=oracle["timeout_s"],
            junit_xml=oracle.get("junit_xml"),
        ),
        document=document,
    )


def _split(oracle_cmd: str) -> list[str]:
    """`--oracle-cmd` as an argv. It isn't run through a shell."""
    try:
        command = shlex.split(oracle_cmd)
    except ValueError as error:
        raise ValueError(f"--oracle-cmd can't be split: {error}") from None
    if not command:
        raise ValueError("--oracle-cmd is empty")
    return command

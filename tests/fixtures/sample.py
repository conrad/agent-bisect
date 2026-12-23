"""The sample task: a small Python project whose tests fail until wordstats.py is fixed."""

import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

SAMPLE_TASK_DIR = Path(__file__).parent / "sample_task"
TASK_FILE = SAMPLE_TASK_DIR / "task.json"


def load_task() -> dict[str, Any]:
    task: dict[str, Any] = json.loads(TASK_FILE.read_text())
    return task


def copy_workspace(dest: Path, *, fixed: bool = False) -> Path:
    """Copy the starting workspace to `dest`, optionally with the known fix applied."""
    shutil.copytree(SAMPLE_TASK_DIR / "workspace", dest)
    if fixed:
        shutil.copytree(SAMPLE_TASK_DIR / "fix", dest, dirs_exist_ok=True)
    return dest


def run_oracle(workspace: Path) -> subprocess.CompletedProcess[str]:
    """Run the task's oracle command in `workspace`, with this interpreter as `python`.

    The command comes from our own fixture, not from a model, so it runs directly.
    """
    command: list[str] = list(load_task()["oracle"]["command"])
    if command[0] == "python":
        command[0] = sys.executable
    return subprocess.run(
        command, cwd=workspace, capture_output=True, text=True, timeout=60, check=False
    )

"""Where a run's sandbox goes, and its cleanup.

Sandboxes go in the temp folder, which `TMPDIR` sets. It mustn't be under the user's
project, `.agent-bisect/` included, or under a folder holding a file that pytest reads its
settings from: pytest looks in every parent folder, and in the command sandbox it can see
such a file but not read it (design.md, command sandbox decision). A bad temp folder is an
error, with no fallback to another place.
"""

import os
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from agent_bisect.sandbox import SandboxError, delete_tree

_PYTEST_SETTINGS = (
    "pytest.toml",
    ".pytest.toml",
    "pytest.ini",
    ".pytest.ini",
    "pyproject.toml",
    "tox.ini",
    "setup.cfg",
)


@contextmanager
def sandbox_dir(workspace: Path) -> Generator[Path]:
    """A new, empty directory for a sandbox of `workspace`, deleted on the way out.

    Raises `SandboxError`, before creating anything, if the temp folder can't hold one.
    """
    temp = Path(tempfile.gettempdir()).resolve()
    _check_location(temp, workspace)
    path = Path(tempfile.mkdtemp(prefix="agent-bisect-run-", dir=temp)).resolve()
    try:
        yield path
    finally:
        delete_tree(path)


def _check_location(temp: Path, workspace: Path) -> None:
    for folder in (temp, *temp.parents):
        # By identity, not by name: the filesystem ignores case.
        if folder.samefile(workspace):
            problem = f"it's inside the workspace {workspace}"
        else:
            # `.agent-bisect` marks the user's project.
            names = (".agent-bisect", *_PYTEST_SETTINGS)
            found = next((n for n in names if os.path.lexists(folder / n)), None)
            if found is None:
                continue
            problem = f"{folder} holds {found}"
        raise SandboxError(
            f"can't put a sandbox in the temp folder {temp}: {problem}. "
            "Set TMPDIR to a folder elsewhere."
        )

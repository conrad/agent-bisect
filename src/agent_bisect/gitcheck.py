"""Check that the installed git is new enough."""

import re
import shutil
import subprocess

MIN_GIT = (2, 40)


class GitError(Exception):
    """git is missing, unreadable or too old."""


def parse_git_version(text: str) -> tuple[int, int]:
    """Parse `git --version` output, e.g. "git version 2.56.1 (Apple Git-150)"."""
    match = re.search(r"git version (\d+)\.(\d+)", text)
    if match is None:
        raise GitError(f"can't read the git version from {text.strip()!r}")
    return int(match.group(1)), int(match.group(2))


def require_git(minimum: tuple[int, int] = MIN_GIT) -> tuple[int, int]:
    """Return git's (major, minor) version, or raise GitError if it's too old."""
    git = shutil.which("git")
    if git is None:
        raise GitError("git isn't installed or isn't on PATH")
    out = subprocess.run([git, "--version"], capture_output=True, text=True, check=False)
    version = parse_git_version(out.stdout)
    if version < minimum:
        have = ".".join(map(str, version))
        need = ".".join(map(str, minimum))
        raise GitError(f"git {have} is too old; agent-bisect needs git {need} or newer")
    return version

import os
from pathlib import Path

import pytest

from agent_bisect.cli import main
from agent_bisect.gitcheck import GitError, parse_git_version, require_git


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("git version 2.56.1\n", (2, 56)),
        ("git version 2.39.5 (Apple Git-154)\n", (2, 39)),
        ("git version 2.40.0.windows.1\n", (2, 40)),
    ],
)
def test_parse_git_version(text: str, expected: tuple[int, int]) -> None:
    assert parse_git_version(text) == expected


def test_parse_git_version_rejects_garbage() -> None:
    with pytest.raises(GitError, match="can't read the git version"):
        parse_git_version("not git")


def fake_git(tmp_path: Path, version_line: str) -> Path:
    """A stand-in `git` on PATH that prints a fixed version."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    git = bin_dir / "git"
    git.write_text(f"#!/bin/sh\necho '{version_line}'\n")
    git.chmod(0o755)
    return bin_dir


def test_old_git_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(fake_git(tmp_path, "git version 2.39.5")))
    with pytest.raises(GitError, match=r"git 2\.39 is too old; agent-bisect needs git 2\.40"):
        require_git()


def test_minimum_git_is_accepted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(fake_git(tmp_path, "git version 2.40.0")))
    assert require_git() == (2, 40)


def test_missing_git_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(GitError, match="isn't installed"):
        require_git()


def test_cli_exits_with_clear_error_on_old_git(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PATH", str(fake_git(tmp_path, "git version 2.30.1")) + os.pathsep)
    assert main([]) == 2
    err = capsys.readouterr().err
    assert "git 2.30 is too old" in err
    assert "2.40 or newer" in err

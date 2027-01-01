"""Step 10: where a run's sandbox goes, and its cleanup."""

import stat
import tempfile
from pathlib import Path

import pytest

from agent_bisect.sandbox import SandboxError
from agent_bisect.workdir import sandbox_dir

SETTINGS_FILES = (
    "pytest.toml",
    ".pytest.toml",
    "pytest.ini",
    ".pytest.ini",
    "pyproject.toml",
    "tox.ini",
    "setup.cfg",
)


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    path = tmp_path / "project" / "ws"
    path.mkdir(parents=True)
    return path


def use_temp(monkeypatch: pytest.MonkeyPatch, temp: Path) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(temp))


def assert_refused(workspace: Path, temp: Path, *, match: str) -> None:
    before = sorted(temp.iterdir())
    with pytest.raises(SandboxError, match=match), sandbox_dir(workspace):
        pytest.fail("a sandbox was made")
    assert sorted(temp.iterdir()) == before


@pytest.mark.parametrize(
    "where",
    ["workspace", "in-workspace", "in-data", "beside-data", "link-into-workspace"],
)
def test_a_temp_folder_in_the_users_project_is_refused(
    tmp_path: Path, workspace: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    project = workspace.parent
    if where == "workspace":
        temp = workspace
    elif where == "in-workspace":
        temp = workspace / "tmp"
    elif where == "in-data":
        temp = project / ".agent-bisect" / "tmp"
    elif where == "beside-data":
        (project / ".agent-bisect").mkdir()
        temp = project / "tmp"
    else:
        (workspace / "sub").mkdir()
        temp = tmp_path / "link"
        temp.symlink_to(workspace / "sub")
    temp.mkdir(parents=True, exist_ok=True)
    use_temp(monkeypatch, temp)

    assert_refused(workspace, temp, match="TMPDIR")


@pytest.mark.parametrize("name", SETTINGS_FILES)
@pytest.mark.parametrize("levels_up", [0, 2])
def test_a_temp_folder_under_pytest_settings_is_refused(
    tmp_path: Path, workspace: Path, monkeypatch: pytest.MonkeyPatch, name: str, levels_up: int
) -> None:
    temp = tmp_path / "a" / "b" / "temp"
    temp.mkdir(parents=True)
    ((temp, *temp.parents)[levels_up] / name).write_text("")
    use_temp(monkeypatch, temp)

    assert_refused(workspace, temp, match=rf"{name.replace('.', '[.]')}.*TMPDIR")


@pytest.mark.parametrize("crash", [False, True], ids=["normal", "exception"])
def test_the_sandbox_is_private_and_deleted(
    tmp_path: Path, workspace: Path, monkeypatch: pytest.MonkeyPatch, crash: bool
) -> None:
    temp = tmp_path / "temp"
    temp.mkdir()
    link = tmp_path / "link"
    link.symlink_to(temp)
    use_temp(monkeypatch, link)
    made: list[Path] = []

    def use() -> None:
        with sandbox_dir(workspace) as path:
            made.append(path)
            assert path == path.resolve()
            assert path.parent == temp.resolve()
            assert stat.S_IMODE(path.stat().st_mode) == 0o700
            (path / "locked").mkdir()
            (path / "locked" / "file").write_text("x")
            (path / "locked").chmod(0)
            if crash:
                raise RuntimeError("boom")

    if crash:
        with pytest.raises(RuntimeError, match="boom"):
            use()
    else:
        use()

    assert len(made) == 1
    assert list(temp.iterdir()) == []

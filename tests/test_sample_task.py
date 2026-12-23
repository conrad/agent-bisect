from pathlib import Path

from fixtures.sample import copy_workspace, load_task, run_oracle


def test_oracle_fails_on_the_starting_state(tmp_path: Path) -> None:
    result = run_oracle(copy_workspace(tmp_path / "ws"))
    assert result.returncode == 1, result.stdout + result.stderr
    assert "4 failed" in result.stdout


def test_oracle_passes_with_the_known_fix(tmp_path: Path) -> None:
    result = run_oracle(copy_workspace(tmp_path / "ws", fixed=True))
    assert result.returncode == 0, result.stdout + result.stderr
    assert "4 passed" in result.stdout


def test_fix_changes_only_the_source_file(tmp_path: Path) -> None:
    start = copy_workspace(tmp_path / "start")
    fixed = copy_workspace(tmp_path / "fixed", fixed=True)
    changed = {
        p.relative_to(start).as_posix()
        for p in start.rglob("*")
        if p.is_file() and p.read_bytes() != (fixed / p.relative_to(start)).read_bytes()
    }
    assert changed == {"wordstats.py"}


def test_task_points_at_the_workspace() -> None:
    task = load_task()
    assert task["workspace"] == "workspace"

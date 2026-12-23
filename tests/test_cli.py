import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from agent_bisect.cli import main


def test_help_exits_zero_in_process(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
    assert "agent-bisect" in capsys.readouterr().out


def test_console_script_help_exits_zero() -> None:
    script = Path(sys.executable).parent / "agent-bisect"
    assert script.exists(), "the agent-bisect console script isn't installed"
    out = subprocess.run([script, "--help"], capture_output=True, text=True, check=False)
    assert out.returncode == 0
    assert "usage: agent-bisect" in out.stdout


def test_no_arguments_succeeds_with_current_git() -> None:
    assert shutil.which("git") is not None
    assert main([]) == 0


def test_module_entry_point_help_exits_zero() -> None:
    out = subprocess.run(
        [sys.executable, "-m", "agent_bisect", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert out.returncode == 0
    assert "usage: agent-bisect" in out.stdout

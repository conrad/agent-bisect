"""Step 9: what the command sandbox does around `sandbox-exec`.

These tests don't need the sandbox to start, so they run anywhere on macOS. What the
profile really blocks is in `test_sandbox_i9.py`.
"""

import os
import stat
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from agent_bisect import sandbox
from agent_bisect.process import ProcessResult
from agent_bisect.sandbox import CommandSandbox, SandboxError
from fixtures.sandbox import is_nested_refusal

OK = ProcessResult(exit_code=0, head=b"", tail=b"", output_bytes=0, timed_out=False)


@dataclass
class Call:
    argv: list[str]
    cwd: Path
    env: dict[str, str]

    @property
    def profile(self) -> str:
        return self.argv[self.argv.index("-p") + 1]

    @property
    def params(self) -> dict[str, str]:
        pairs = [self.argv[i + 1] for i, word in enumerate(self.argv) if word == "-D"]
        return dict(pair.split("=", 1) for pair in pairs)


@dataclass
class Recorder:
    """Stands in for `run_process`, so that nothing is run."""

    calls: list[Call] = field(default_factory=lambda: [])
    check_result: ProcessResult = OK
    command: Callable[[Call], ProcessResult] = lambda _: OK

    def __call__(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        env: Mapping[str, str],
        timeout_s: float,
        max_output_bytes: int,
    ) -> ProcessResult:
        call = Call(list(argv), cwd, dict(env))
        self.calls.append(call)
        if call.argv[-1] == "/usr/bin/true":
            return self.check_result
        return self.command(call)


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> Recorder:
    recorder = Recorder()
    monkeypatch.setattr(sandbox, "run_process", recorder)
    return recorder


@pytest.fixture
def root(tmp_path: Path) -> Path:
    path = tmp_path / "root"
    path.mkdir()
    return path


@pytest.fixture
def home(tmp_path: Path) -> Path:
    path = tmp_path / "home" / "me"
    path.mkdir(parents=True)
    return path


# --- The sandbox-exec call -------------------------------------------------------


def test_runs_under_a_deny_by_default_profile(recorder: Recorder, root: Path, home: Path) -> None:
    CommandSandbox(home=home).run(["/bin/ls", "-l"], root)

    check, command = recorder.calls
    assert command.argv[0] == "/usr/bin/sandbox-exec"
    assert command.argv[-2:] == ["/bin/ls", "-l"]
    assert check.argv[:-1] == command.argv[:-2]
    assert check.env == command.env
    assert "(deny default)" in command.profile
    assert "(allow default)" not in command.profile
    assert command.cwd == root.resolve()


def test_paths_are_passed_as_parameters(recorder: Recorder, tmp_path: Path, home: Path) -> None:
    root = tmp_path / 'it\'s "my") work'
    root.mkdir()

    CommandSandbox(home=home).run(["/bin/ls"], root)

    command = recorder.calls[-1]
    assert command.params == {
        "WORKSPACE": str(root.resolve()),
        "TEMP_DIR": command.env["TMPDIR"],
        "PYTHON_PREFIX": str(Path(sys.prefix).resolve()),
        "PYTHON_BASE_PREFIX": str(Path(sys.base_prefix).resolve()),
        "HOME_SSH": str(home.resolve() / ".ssh"),
        "HOME_AWS": str(home.resolve() / ".aws"),
    }
    assert 'my")' not in command.profile
    for path in command.params.values():
        assert path not in command.profile
    for name in command.params:
        assert f'(param "{name}")' in command.profile


def test_links_in_the_home_folder_are_resolved(
    recorder: Recorder, root: Path, home: Path, tmp_path: Path
) -> None:
    (tmp_path / "keys").mkdir()
    (home / ".ssh").symlink_to(tmp_path / "keys")

    CommandSandbox(home=home).run(["/bin/ls"], root)

    assert recorder.calls[-1].params["HOME_SSH"] == str((tmp_path / "keys").resolve())


@pytest.mark.parametrize("network", [False, True])
def test_network_rules_only_when_allowed(
    recorder: Recorder, root: Path, home: Path, network: bool
) -> None:
    CommandSandbox(network=network, home=home).run(["/bin/ls"], root)

    for call in recorder.calls:
        for rule in ("(system-network)", "network-outbound", "network-inbound", "mDNSResponder"):
            assert (rule in call.profile) is network, rule


@pytest.mark.parametrize("network", [False, True])
def test_the_profile_compiles(
    monkeypatch: pytest.MonkeyPatch, root: Path, home: Path, network: bool
) -> None:
    # `sandbox-exec` compiles a profile before applying it, so a mistake in the syntax
    # shows (exit 65) even where applying it is refused (exit 71).
    recorder = Recorder()
    with monkeypatch.context() as patch:
        patch.setattr(sandbox, "run_process", recorder)
        CommandSandbox(network=network, home=home).run(["/usr/bin/true"], root)
    argv = recorder.calls[0].argv

    result = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)

    assert result.returncode == 0 or is_nested_refusal(result.returncode, result.stderr), (
        result.stderr
    )


def test_a_sandbox_that_will_not_start_raises(recorder: Recorder, root: Path, home: Path) -> None:
    message = b"sandbox-exec: sandbox_apply: Operation not permitted\n"
    recorder.check_result = ProcessResult(71, message, b"", len(message), False)

    with pytest.raises(SandboxError, match="Operation not permitted"):
        CommandSandbox(home=home).run(["/bin/ls"], root)

    assert [call.argv[-1] for call in recorder.calls] == ["/usr/bin/true"]


def test_a_command_may_exit_71(recorder: Recorder, root: Path, home: Path) -> None:
    recorder.command = lambda _: ProcessResult(71, b"", b"", 0, False)
    assert CommandSandbox(home=home).run(["/bin/ls"], root).process.exit_code == 71


# --- The environment and the temp directory --------------------------------------


def test_the_environment_is_an_allowlist(
    recorder: Recorder, root: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-fake-1234")

    result = CommandSandbox(home=home).run(["/bin/ls"], root)

    temp = str(result.temp_dir)
    assert recorder.calls[-1].env == {
        "PATH": f"{Path(sys.prefix).resolve()}/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": temp,
        "TMPDIR": temp,
        "LANG": "en_US.UTF-8",
        "TERM": "dumb",
        "PYTHONDONTWRITEBYTECODE": "1",
    }


def test_each_command_gets_a_new_private_temp_directory(
    recorder: Recorder, root: Path, home: Path
) -> None:
    modes: list[int] = []

    def command(call: Call) -> ProcessResult:
        modes.append(stat.S_IMODE(os.stat(call.env["TMPDIR"]).st_mode))
        return OK

    recorder.command = command
    commands = CommandSandbox(home=home)
    first = commands.run(["/bin/ls"], root).temp_dir
    second = commands.run(["/bin/ls"], root).temp_dir

    assert modes == [0o700, 0o700]
    assert first != second
    assert first == first.resolve()
    assert not first.exists()
    assert not second.exists()


@pytest.mark.parametrize("ending", ["success", "error", "timeout", "failed_start"])
def test_the_temp_directory_is_deleted(
    recorder: Recorder, root: Path, home: Path, ending: str
) -> None:
    def command(call: Call) -> ProcessResult:
        Path(call.env["TMPDIR"], "file").write_text("x")
        if ending == "error":
            raise KeyboardInterrupt
        return ProcessResult(None, b"", b"", 0, True) if ending == "timeout" else OK

    recorder.command = command
    if ending == "failed_start":
        recorder.check_result = ProcessResult(71, b"", b"", 0, False)

    if ending in ("error", "failed_start"):
        with pytest.raises((KeyboardInterrupt, SandboxError)):
            CommandSandbox(home=home).run(["/bin/ls"], root)
    else:
        CommandSandbox(home=home).run(["/bin/ls"], root)

    assert not Path(recorder.calls[0].env["TMPDIR"]).exists()


def test_the_temp_directory_is_deleted_after_a_command_locked_parts_of_it(
    recorder: Recorder, root: Path, home: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "kept").write_text("x")
    outside.chmod(0o500)

    def command(call: Call) -> ProcessResult:
        temp = Path(call.env["TMPDIR"])
        (temp / "readonly" / "deeper").mkdir(parents=True)
        (temp / "readonly" / "deeper" / "file").write_text("x")
        (temp / "locked").write_text("x")
        os.chflags(temp / "locked", stat.UF_IMMUTABLE)
        (temp / "link").symlink_to(outside)
        (temp / "readonly" / "deeper").chmod(0)
        (temp / "readonly").chmod(0o500)
        temp.chmod(0o500)
        return OK

    recorder.command = command
    try:
        result = CommandSandbox(home=home).run(["/bin/ls"], root)

        assert not result.temp_dir.exists()
        assert stat.S_IMODE(outside.stat().st_mode) == 0o500
        assert (outside / "kept").exists()
    finally:
        outside.chmod(0o700)


# --- What is refused -------------------------------------------------------------


@pytest.mark.parametrize("where", ["home", "parent", "root", "file", "missing", "link"])
def test_refused_workspaces(
    recorder: Recorder, root: Path, home: Path, tmp_path: Path, where: str
) -> None:
    (tmp_path / "file").write_text("x")
    (tmp_path / "link").symlink_to(root)
    workspace = {
        "home": home,
        "parent": home.parent,
        "root": Path("/"),
        "file": tmp_path / "file",
        "missing": tmp_path / "missing",
        "link": tmp_path / "link",
    }[where]

    with pytest.raises(SandboxError):
        CommandSandbox(home=home).run(["/bin/ls"], workspace)

    assert recorder.calls == []


def test_the_home_folder_is_refused_in_any_letter_case(
    recorder: Recorder, home: Path, tmp_path: Path
) -> None:
    other = tmp_path / "HOME" / "ME"
    if not other.exists():
        pytest.skip("this filesystem is case-sensitive")

    with pytest.raises(SandboxError):
        CommandSandbox(home=home).run(["/bin/ls"], other)


def test_the_users_home_is_protected_by_default(recorder: Recorder) -> None:
    with pytest.raises(SandboxError):
        CommandSandbox().run(["/bin/ls"], Path.home())


@pytest.mark.parametrize("name", ["prefix", "base_prefix"])
def test_a_python_prefix_holding_the_home_folder_is_refused(
    recorder: Recorder, root: Path, home: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(sys, name, str(home.parent))
        with pytest.raises(SandboxError, match="Python"):
            CommandSandbox(home=home).run(["/bin/ls"], root)

    assert recorder.calls == []


# --- Skipping the tests that need the sandbox ------------------------------------


@pytest.mark.parametrize(
    ("exit_code", "stderr", "nested"),
    [
        (71, "sandbox-exec: sandbox_apply: Operation not permitted\n", True),
        (71, "sandbox-exec: execvp() of 'x' failed\n", False),
        (65, "sandbox-exec: sandbox_apply: Operation not permitted\n", False),
        (65, "sandbox-exec: unbound variable: x\n", False),
        (0, "", False),
    ],
)
def test_only_the_nested_refusal_skips(exit_code: int, stderr: str, nested: bool) -> None:
    assert is_nested_refusal(exit_code, stderr) is nested

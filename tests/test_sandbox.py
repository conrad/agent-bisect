"""Step 9: what the command sandbox does around `sandbox-exec`.

These tests don't need the sandbox to start, so they run anywhere on macOS. What the
profile really blocks is in `test_sandbox_i9.py`.
"""

import logging
import os
import shutil
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from agent_bisect import sandbox
from agent_bisect.process import ProcessResult
from agent_bisect.sandbox import CommandSandbox, SandboxError
from agent_bisect.snapshots import SnapshotStore
from fixtures.sandbox import is_nested_refusal

OK = ProcessResult(exit_code=0, head=b"", tail=b"", output_bytes=0, timed_out=False)


@dataclass
class Call:
    argv: list[str]
    cwd: Path
    env: dict[str, str]
    stderr_only: bool = False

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
        stderr_only: bool = False,
    ) -> ProcessResult:
        call = Call(list(argv), cwd, dict(env), stderr_only)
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


def test_the_profile_allows_semaphores(recorder: Recorder, root: Path, home: Path) -> None:
    # `multiprocessing` makes its locks, queues and pools from them.
    CommandSandbox(home=home).run(["/bin/ls"], root)

    assert "(allow ipc-posix-sem)" in recorder.calls[-1].profile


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


@pytest.mark.parametrize("stderr_only", [False, True])
def test_stderr_only_is_for_the_command_and_not_the_start_check(
    recorder: Recorder, root: Path, home: Path, stderr_only: bool
) -> None:
    CommandSandbox(home=home, stderr_only=stderr_only).run(["/bin/ls"], root)

    assert [call.stderr_only for call in recorder.calls] == [False, stderr_only]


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


def test_the_temp_directory_is_deleted_however_deep_a_command_nests_it(
    recorder: Recorder, root: Path, home: Path
) -> None:
    def command(call: Call) -> ProcessResult:
        # Past the longest path the system takes, so each level is made from the last.
        folder = os.open(call.env["TMPDIR"], os.O_RDONLY)
        for _ in range(12):
            os.mkdir("d" * 100, dir_fd=folder)
            inner = os.open("d" * 100, os.O_RDONLY, dir_fd=folder)
            os.close(folder)
            folder = inner
        os.close(os.open("file", os.O_WRONLY | os.O_CREAT, dir_fd=folder))
        os.close(folder)
        return OK

    recorder.command = command

    result = CommandSandbox(home=home).run(["/bin/ls"], root)

    assert result.process == OK
    assert not result.temp_dir.exists()


def test_the_temp_directory_is_deleted_after_a_command_locked_nested_directories(
    recorder: Recorder, root: Path, home: Path
) -> None:
    def command(call: Call) -> ProcessResult:
        folders = [Path(call.env["TMPDIR"])]
        for name in ("a", "b", "c"):
            folders.append(folders[-1] / name)
            folders[-1].mkdir()
            (folders[-1] / "file").write_text("x")
        for folder in reversed(folders[1:]):
            os.chflags(folder, stat.UF_IMMUTABLE)
        return OK

    recorder.command = command

    result = CommandSandbox(home=home).run(["/bin/ls"], root)

    assert not result.temp_dir.exists()


@pytest.mark.parametrize("ending", ["success", "error"])
def test_what_cannot_be_deleted_is_logged_and_the_outcome_kept(
    recorder: Recorder, root: Path, home: Path, caplog: pytest.LogCaptureFixture, ending: str
) -> None:
    def command(call: Call) -> ProcessResult:
        temp = Path(call.env["TMPDIR"])
        (temp / "folder").mkdir()
        (temp / "folder" / "stuck").write_text("x")
        (temp / "other").write_text("x")
        # An access list that stops even the owner, and that the cleanup doesn't remove.
        deny = ["/bin/chmod", "+a", "everyone deny delete", str(temp / "folder" / "stuck")]
        subprocess.run(deny, check=True, timeout=30)
        if ending == "error":
            raise KeyboardInterrupt
        return OK

    recorder.command = command
    try:
        if ending == "error":
            with pytest.raises(KeyboardInterrupt):
                CommandSandbox(home=home).run(["/bin/ls"], root)
        else:
            assert CommandSandbox(home=home).run(["/bin/ls"], root).process == OK

        temp = Path(recorder.calls[0].env["TMPDIR"])
        assert [p.name for p in temp.rglob("*") if p.is_file()] == ["stuck"]
        assert [record.levelno for record in caplog.records] == [logging.WARNING]
        assert str(temp) in caplog.text
    finally:
        left = recorder.calls[0].env["TMPDIR"]
        subprocess.run(["/bin/chmod", "-R", "-N", left], check=False, timeout=30)
        shutil.rmtree(left, ignore_errors=True)


@pytest.mark.parametrize("times", [1, 1000])
def test_files_that_appear_while_the_temp_directory_is_deleted(
    recorder: Recorder,
    root: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    times: int,
) -> None:
    rmdir = os.rmdir
    made: list[Path] = []

    # Stands in for a process that left the group, and writes just before the last step.
    def busy_rmdir(path: str | Path, *, dir_fd: int | None = None) -> None:
        if str(path) == recorder.calls[0].env["TMPDIR"] and len(made) < times:
            made.append(Path(path, f"late{len(made)}"))
            made[-1].write_text("x")
        rmdir(path, dir_fd=dir_fd)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(os, "rmdir", busy_rmdir)
            result = CommandSandbox(home=home).run(["/bin/ls"], root)

        assert result.process == OK
        assert result.temp_dir.exists() is (times > 1)
        assert bool(caplog.records) is (times > 1)
        assert len(made) < 10
    finally:
        shutil.rmtree(recorder.calls[0].env["TMPDIR"], ignore_errors=True)


def test_files_that_vanish_while_the_temp_directory_is_deleted(
    recorder: Recorder, root: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unlink = os.unlink

    def late_unlink(path: str, *, dir_fd: int | None = None) -> None:
        unlink(path, dir_fd=dir_fd)
        unlink(path, dir_fd=dir_fd)  # as if someone else had just deleted it

    def command(call: Call) -> ProcessResult:
        Path(call.env["TMPDIR"], "file").write_text("x")
        return OK

    recorder.command = command
    with monkeypatch.context() as patch:
        patch.setattr(os, "unlink", late_unlink)
        result = CommandSandbox(home=home).run(["/bin/ls"], root)

    assert not result.temp_dir.exists()


@pytest.mark.parametrize("shape", ["ever_deeper", "many_files"])
def test_deleting_the_temp_directory_has_a_time_limit(
    recorder: Recorder,
    root: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    shape: str,
) -> None:
    listdir, unlink = os.listdir, os.unlink
    # Without a limit, the cleanup goes on until here and deletes everything.
    stop = time.monotonic() + 5

    # Stands in for a process that left the group, and nests another folder in each one.
    def nesting_listdir(folder: int) -> list[str]:
        if time.monotonic() < stop:
            time.sleep(0.01)
            os.mkdir("d", dir_fd=folder)
        return listdir(folder)

    def slow_unlink(path: str, *, dir_fd: int | None = None) -> None:
        time.sleep(0.01)
        unlink(path, dir_fd=dir_fd)

    def command(call: Call) -> ProcessResult:
        for number in range(500):
            Path(call.env["TMPDIR"], f"file{number}").write_text("x")
        return OK

    if shape == "many_files":
        recorder.command = command
    try:
        with monkeypatch.context() as patch:
            patch.setattr(sandbox, "_DELETE_TIMEOUT_S", 0.2, raising=False)
            if shape == "ever_deeper":
                patch.setattr(os, "listdir", nesting_listdir)
            else:
                patch.setattr(os, "unlink", slow_unlink)
            result = CommandSandbox(home=home).run(["/bin/ls"], root)

        assert result.process == OK
        assert result.temp_dir.exists()
        assert [record.levelno for record in caplog.records] == [logging.WARNING]
        assert "gave up after 0.2 s" in caplog.text
    finally:
        shutil.rmtree(recorder.calls[0].env["TMPDIR"], ignore_errors=True)


# --- What is refused -------------------------------------------------------------


# --- Access to the workspace -----------------------------------------------------


@pytest.mark.parametrize("locked", [False, True], ids=["unlocked", "locked"])
@pytest.mark.parametrize("mode", [0o000, 0o644, 0o500, 0o250])
def test_the_owner_gets_the_workspace_back(
    recorder: Recorder, root: Path, home: Path, mode: int, locked: bool
) -> None:
    def command(call: Call) -> ProcessResult:
        root.chmod(mode)
        if locked:
            os.chflags(root, stat.UF_IMMUTABLE)
        return OK

    recorder.command = command

    CommandSandbox(home=home).run(["/bin/ls"], root)

    info = root.stat()
    assert stat.S_IMODE(info.st_mode) == mode | stat.S_IRWXU
    assert not info.st_flags & stat.UF_IMMUTABLE


def test_the_owner_gets_the_workspace_back_after_an_interrupt(
    recorder: Recorder, root: Path, home: Path
) -> None:
    def command(call: Call) -> ProcessResult:
        root.chmod(0)
        raise KeyboardInterrupt

    recorder.command = command

    with pytest.raises(KeyboardInterrupt):
        CommandSandbox(home=home).run(["/bin/ls"], root)
    assert stat.S_IMODE(root.stat().st_mode) == stat.S_IRWXU


def test_a_workspace_that_cannot_be_given_back_keeps_the_result(
    recorder: Recorder, root: Path, home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    def command(call: Call) -> ProcessResult:
        root.rmdir()
        return OK

    recorder.command = command

    assert CommandSandbox(home=home).run(["/bin/ls"], root).process == OK
    assert "workspace" in caplog.text


def test_a_workspace_that_cannot_be_entered_raises(root: Path, home: Path) -> None:
    # Nothing is run: starting a process there fails first.
    root.chmod(0o600)
    try:
        with pytest.raises(SandboxError, match="Permission denied"):
            CommandSandbox(home=home).run(["/bin/ls"], root)
    finally:
        root.chmod(0o700)


@pytest.mark.parametrize(
    "shut",
    [
        {"sub": 0o644},
        {"sub": 0o000},
        {"sub/deeper": 0o000, "sub": 0o000},
        {"sub/deeper/file": 0o000},
        {"sub/run.sh": 0o100, "sub": 0o644},
        {"sub/link": 0o000},
    ],
    ids=["no-enter", "folder", "nested", "file", "executable", "link"],
)
def test_the_workspace_can_be_snapshotted_after_a_command_shuts_parts_of_it(
    recorder: Recorder, root: Path, home: Path, tmp_path: Path, shut: dict[str, int]
) -> None:
    (root / "sub" / "deeper").mkdir(parents=True)
    (root / "sub" / "deeper" / "file").write_text("x")
    (root / "sub" / "run.sh").write_text("#!/bin/sh\n")
    (root / "sub" / "run.sh").chmod(0o755)
    (root / "sub" / "link").symlink_to("run.sh")
    store = SnapshotStore(tmp_path / "store")
    before = store.snapshot(root)

    def command(call: Call) -> ProcessResult:
        for name, mode in shut.items():
            os.chmod(root / name, mode, follow_symlinks=False)
        return OK

    recorder.command = command

    CommandSandbox(home=home).run(["/bin/ls"], root)

    assert store.snapshot(root) == before


def test_only_the_missing_access_is_given_back_inside_the_workspace(
    recorder: Recorder, root: Path, home: Path
) -> None:
    def command(call: Call) -> ProcessResult:
        (root / "sub").mkdir()
        (root / "sub" / "file").write_text("x")
        (root / "sub" / "file").chmod(0o444)
        os.chflags(root / "sub" / "file", stat.UF_IMMUTABLE)
        (root / "sub" / "locked").write_text("x")
        (root / "sub" / "locked").chmod(0)
        os.chflags(root / "sub" / "locked", stat.UF_IMMUTABLE)
        (root / "sub").chmod(0o050)
        return OK

    recorder.command = command
    try:
        CommandSandbox(home=home).run(["/bin/ls"], root)

        modes = {p.name: stat.S_IMODE(p.stat().st_mode) for p in (root / "sub").iterdir()}
        assert modes == {"file": 0o444, "locked": stat.S_IRUSR}
        assert stat.S_IMODE((root / "sub").stat().st_mode) == 0o750
        # A lock doesn't stop a snapshot, so it stays unless the access has to change.
        assert (root / "sub" / "file").stat().st_flags & stat.UF_IMMUTABLE
        assert not (root / "sub" / "locked").stat().st_flags & stat.UF_IMMUTABLE
    finally:
        os.chflags(root / "sub" / "file", 0)


def test_giving_the_workspace_back_follows_no_link(
    recorder: Recorder, root: Path, home: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "file").write_text("x")
    (outside / "file").chmod(0)
    (outside / "folder").mkdir(mode=0)

    def command(call: Call) -> ProcessResult:
        (root / "to-folder").symlink_to(outside)
        (root / "to-file").symlink_to(outside / "file")
        (root / "to-shut-folder").symlink_to(outside / "folder")
        return OK

    recorder.command = command

    CommandSandbox(home=home).run(["/bin/ls"], root)

    assert stat.S_IMODE((outside / "file").stat().st_mode) == 0
    assert stat.S_IMODE((outside / "folder").stat().st_mode) == 0


# Without `list` the folder can't be opened; without `search` its entries can't be looked at.
@pytest.mark.parametrize("denied", ["list", "search"])
def test_a_folder_that_cannot_be_given_back_is_logged(
    recorder: Recorder, root: Path, home: Path, caplog: pytest.LogCaptureFixture, denied: str
) -> None:
    def command(call: Call) -> ProcessResult:
        (root / "stuck").mkdir()
        (root / "stuck" / "file").write_text("x")
        deny = ["/bin/chmod", "+a", f"everyone deny {denied}", str(root / "stuck")]
        subprocess.run(deny, check=True, timeout=30)
        (root / "shut").mkdir(mode=0)
        return OK

    recorder.command = command
    try:
        assert CommandSandbox(home=home).run(["/bin/ls"], root).process == OK

        assert stat.S_IMODE((root / "shut").stat().st_mode) == stat.S_IRWXU
        assert [record.levelno for record in caplog.records] == [logging.WARNING]
        assert "Permission denied" in caplog.text
    finally:
        subprocess.run(["/bin/chmod", "-N", root / "stuck"], check=False, timeout=30)


def test_giving_the_workspace_back_gives_up_in_time(
    recorder: Recorder,
    root: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def command(call: Call) -> ProcessResult:
        (root / "shut").mkdir(mode=0)
        return OK

    recorder.command = command
    monkeypatch.setattr(sandbox, "_RESTORE_TIMEOUT_S", 0.0)
    try:
        assert CommandSandbox(home=home).run(["/bin/ls"], root).process == OK

        assert "gave up" in caplog.text
    finally:
        (root / "shut").chmod(0o700)


# --- Refused folders -------------------------------------------------------------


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

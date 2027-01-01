"""Step 9: the `bash` tool's input checks and observations.

`run_process` is replaced, so nothing is run. Real commands are in `test_sandbox_i9.py`.
"""

import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from agent_bisect import sandbox
from agent_bisect.bash_tool import MAX_COMMAND_CHARS, bash_tool
from agent_bisect.interfaces import JsonObject, Observation, Tool
from agent_bisect.process import ProcessResult
from agent_bisect.sandbox import SandboxError


def finished(output: bytes = b"", exit_code: int | None = 0) -> ProcessResult:
    return ProcessResult(exit_code, output, b"", len(output), timed_out=False)


def quiet(cwd: Path, temp: str) -> ProcessResult:
    return finished()


def answering(result: ProcessResult) -> Callable[[Path, str], ProcessResult]:
    return lambda cwd, temp: result


@dataclass
class Fake:
    """Stands in for `run_process`. `command` makes the result from cwd and temp dir."""

    calls: list[list[str]] = field(default_factory=lambda: [])
    cwds: list[Path] = field(default_factory=lambda: [])
    command: Callable[[Path, str], ProcessResult] = quiet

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
        if argv[-1] == "/usr/bin/true":
            return finished()
        self.calls.append(list(argv))
        self.cwds.append(cwd)
        return self.command(cwd, env["TMPDIR"])


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Fake:
    fake = Fake()
    monkeypatch.setattr(sandbox, "run_process", fake)
    return fake


@pytest.fixture
def root(tmp_path: Path) -> Path:
    path = tmp_path.resolve() / "root"
    path.mkdir()
    return path


def run(root: Path, command: str = "true", tool: Tool | None = None) -> Observation:
    return (tool or bash_tool()).run({"command": command}, root)


# --- The protocol ----------------------------------------------------------------


def test_is_a_tool_that_changes_files() -> None:
    tool: Tool = bash_tool()

    assert tool.spec.name == "bash"
    assert tool.changes_files is True
    assert tool.spec.input_schema["additionalProperties"] is False
    Draft202012Validator.check_schema(tool.spec.input_schema)


def test_the_description_states_the_limits() -> None:
    description = bash_tool().spec.description
    assert "120 s" in description
    assert "30000 bytes" in description
    assert "no network" in description
    assert "Background processes" in description
    assert "$TMPDIR" in description

    networked = bash_tool(network=True, timeout_s=5, max_output_bytes=77).spec.description
    assert "5 s" in networked
    assert "77 bytes" in networked
    assert "no network" not in networked
    assert "network access" in networked


@pytest.mark.parametrize("command", ["echo hi", "-x", "--version"])
def test_runs_the_command_with_bash_in_the_workspace(fake: Fake, root: Path, command: str) -> None:
    run(root, command)

    (argv,) = fake.calls
    assert argv[0] == "/usr/bin/sandbox-exec"
    # `--`, so that bash can't take the command for its own options.
    assert argv[-4:] == ["/bin/bash", "-c", "--", command]
    assert fake.cwds == [root]


@pytest.mark.parametrize("network", [False, True])
def test_passes_on_whether_network_is_allowed(fake: Fake, root: Path, network: bool) -> None:
    run(root, tool=bash_tool(network=network))

    argv = fake.calls[0]
    assert ("(system-network)" in argv[argv.index("-p") + 1]) is network


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"command": ""},
        {"command": 1},
        {"command": "ls", "timeout": 1},
        {"command": "ls\0"},
        {"command": "echo \ud800"},
        {"command": "x" * (MAX_COMMAND_CHARS + 1)},
    ],
    ids=["missing", "empty", "number", "extra", "nul", "surrogate", "too_long"],
)
def test_invalid_input(fake: Fake, root: Path, arguments: JsonObject) -> None:
    observation = bash_tool().run(arguments, root)

    assert observation.is_error
    assert observation.data["error"] == "invalid_input"
    assert 0 < len(observation.content) < 600
    assert fake.calls == []


def test_the_longest_command_is_accepted(fake: Fake, root: Path) -> None:
    assert not run(root, "x" * MAX_COMMAND_CHARS).is_error


def test_a_missing_workspace_raises(fake: Fake, root: Path) -> None:
    with pytest.raises(SandboxError):
        run(root / "missing")
    assert fake.calls == []


# --- What the model sees ---------------------------------------------------------


@pytest.mark.parametrize(
    ("output", "exit_code", "content"),
    [
        (b"hi\n", 0, "hi\n[exit code: 0]"),
        (b"no newline", 0, "no newline\n[exit code: 0]"),
        (b"failed\n", 1, "failed\n[exit code: 1]"),
        (b"", -9, "[exit code: -9]"),
        (b"", 0, "[exit code: 0]"),
        (b"bad \xff byte\n", 0, "bad \ufffd byte\n[exit code: 0]"),
    ],
)
def test_a_finished_command(
    fake: Fake, root: Path, output: bytes, exit_code: int, content: str
) -> None:
    fake.command = answering(finished(output, exit_code))

    assert run(root) == Observation(
        content=content,
        data={
            "exit_code": exit_code,
            "timed_out": False,
            "truncated": False,
            "output_bytes": len(output),
        },
    )


def test_a_timeout_is_an_error(fake: Fake, root: Path) -> None:
    fake.command = answering(ProcessResult(None, b"started\n", b"", 8, timed_out=True))

    assert run(root, tool=bash_tool(timeout_s=2.5)) == Observation(
        content="started\n[timed out after 2.5 s; the command and its child processes were killed]",
        is_error=True,
        data={
            "exit_code": None,
            "timed_out": True,
            "truncated": False,
            "output_bytes": 8,
            "error": "timeout",
        },
    )


def test_truncated_output_keeps_both_ends(fake: Fake, root: Path) -> None:
    fake.command = answering(ProcessResult(1, b"start", b"end\n", 1000, timed_out=False))

    observation = run(root)

    assert observation.content == (
        "start\n[truncated: showing the first 5 and last 4 of 1000 bytes]\nend\n[exit code: 1]"
    )
    assert observation.data["truncated"] is True
    assert observation.data["output_bytes"] == 1000


def test_a_character_split_by_the_cut(fake: Fake, root: Path) -> None:
    euro = "€".encode()
    fake.command = answering(ProcessResult(0, euro[:2], euro[2:], 100, timed_out=False))

    assert run(root).content.startswith("\ufffd\n[truncated: ")


# --- Paths -----------------------------------------------------------------------


def test_the_workspace_and_temp_paths_are_replaced(fake: Fake, root: Path) -> None:
    def command(cwd: Path, temp: str) -> ProcessResult:
        lines = [
            f"{cwd}",
            f"{cwd}/a/b.py:3: error",
            f"rootdir: {cwd}, tmp '{temp}' and {temp}/x",
            f"PATH={cwd}:/usr/bin",
            f"cd {cwd}.",
        ]
        return finished("\n".join(lines).encode())

    fake.command = command

    assert run(root).content == (
        ".\n./a/b.py:3: error\nrootdir: ., tmp '$TMPDIR' and $TMPDIR/x\n"
        "PATH=.:/usr/bin\ncd ..\n[exit code: 0]"
    )


def test_only_whole_path_components_are_replaced(fake: Fake, root: Path) -> None:
    text = f"{root}2 {root}.bak {root}-old {root}_x/y {root}~ /backup{root}\n"
    fake.command = answering(finished(text.encode()))

    assert run(root).content == f"{text}[exit code: 0]"


@pytest.mark.parametrize(
    "before",
    [
        "-I",
        "cc -L",
        "--sysroot",
        "cc\\n-I",
        "'first\\n",
        "see a/b\\t",
        "b'\\x00",
        "\x1b[1m",
        "src/\x1b[38;5;1m",
        "\\033[1m",
        "\\x1b[0;31m",
        "\\u001b[1m",
    ],
)
def test_a_path_right_after_a_flag_or_an_escape_is_replaced(
    fake: Fake, root: Path, before: str
) -> None:
    fake.command = lambda cwd, temp: finished(f"{before}{cwd}/a {before}{temp}/x\n".encode())

    assert run(root).content == f"{before}./a {before}$TMPDIR/x\n[exit code: 0]"


@pytest.mark.parametrize(
    "before", ["backup", "dist/m", "/backup-I", "my-I", "/a/-I", "C:\\new", "[1m"]
)
def test_a_path_that_ends_a_longer_one_is_kept(fake: Fake, root: Path, before: str) -> None:
    text = f"{before}{root}/a\n"
    fake.command = answering(finished(text.encode()))

    assert run(root).content == f"{text}[exit code: 0]"


def test_both_ends_of_truncated_output_are_cleaned(fake: Fake, root: Path) -> None:
    fake.command = lambda cwd, _: ProcessResult(
        0, f"{cwd}/a\n".encode(), f"{cwd}/z\n".encode(), 10_000, timed_out=False
    )

    content = run(root).content

    assert content.startswith("./a\n")
    assert "\n./z\n" in content


def test_a_workspace_reached_through_a_link(fake: Fake, root: Path, tmp_path: Path) -> None:
    (tmp_path / "alias").symlink_to(root.parent)
    given = tmp_path / "alias" / "root"
    fake.command = lambda cwd, _: finished(f"{cwd}/a {given}/b\n".encode())

    assert run(given).content == "./a ./b\n[exit code: 0]"


def test_the_python_prefix_is_not_replaced(fake: Fake, root: Path) -> None:
    fake.command = answering(finished(f"{sys.prefix}/lib\n".encode()))

    assert run(root).content == f"{sys.prefix}/lib\n[exit code: 0]"

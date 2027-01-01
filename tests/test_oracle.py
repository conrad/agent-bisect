"""Step 11: the oracle runner.

`run_process` is replaced, so nothing is run, except by the last test, which uses the real
sandbox.
"""

import logging
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from agent_bisect import oracle, sandbox
from agent_bisect.interfaces import OracleResult, OracleStatus
from agent_bisect.oracle import DEFAULT_TIMEOUT_S, OracleSpec, run_oracle
from agent_bisect.process import ProcessResult
from agent_bisect.sandbox import SandboxError
from agent_bisect.schema import load_schema
from fixtures.sample import copy_workspace
from fixtures.sandbox import nested_sandbox_reason

FIXTURES = Path(__file__).parent / "fixtures" / "junit"
PASSED = (FIXTURES / "passed.xml").read_bytes()
FAILURES = (FIXTURES / "failures.xml").read_bytes()
COLLECTION_ERROR = (FIXTURES / "collection_error.xml").read_bytes()
FAILING = (
    "tests.test_auth.TestAccount::test_locked",
    "tests.test_auth.TestLogin::test_expired[utc::z one]",
    "tests.test_auth::test_cleanup",
)
EMPTY = b'<testsuites><testsuite tests="0"/></testsuites>'
SKIPS = b'<testsuite><testcase classname="t" name="a"><skipped/></testcase></testsuite>'
CUT_SHORT = b'<testsuite><testcase classname="t" name="a"/><testcase/></testsuite>'
COMMAND = ("python", "-m", "pytest", "--junit-xml=report.xml")


@dataclass
class Fake:
    """Stands in for `run_process`. `command` gets the cwd and can write a report there."""

    command: Callable[[Path], None] = lambda cwd: None
    exit_code: int | None = 0
    stderr: bytes = b""
    check_exit_code: int = 0
    argvs: list[list[str]] = field(default_factory=lambda: [])
    cwds: list[Path] = field(default_factory=lambda: [])
    timeouts: list[float] = field(default_factory=lambda: [])
    stderr_only: list[bool] = field(default_factory=lambda: [])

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
            return ProcessResult(self.check_exit_code, b"", b"", 0, timed_out=False)
        self.argvs.append(list(argv))
        self.cwds.append(cwd)
        self.timeouts.append(timeout_s)
        self.stderr_only.append(stderr_only)
        self.command(cwd)
        timed_out = self.exit_code is None
        return ProcessResult(self.exit_code, self.stderr, b"", len(self.stderr), timed_out)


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


def writes(data: bytes, path: str = "report.xml") -> Callable[[Path], None]:
    def command(cwd: Path) -> None:
        report = cwd / path
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_bytes(data)

    return command


def judge(
    root: Path, junit_xml: str | None = "report.xml", *, network: bool = False
) -> OracleResult:
    return run_oracle(OracleSpec(command=COMMAND, junit_xml=junit_xml, network=network), root)


# --- The command -------------------------------------------------------------------


def test_the_command_runs_in_the_sandbox(fake: Fake, root: Path) -> None:
    judge(root)

    [argv] = fake.argvs
    assert argv[0] == "/usr/bin/sandbox-exec"
    assert tuple(argv[-len(COMMAND) :]) == COMMAND
    assert fake.cwds == [root]
    assert fake.stderr_only == [True]


@pytest.mark.parametrize("network", [False, True])
def test_network_only_when_asked(fake: Fake, root: Path, network: bool) -> None:
    judge(root, network=network)

    profile = fake.argvs[0][fake.argvs[0].index("-p") + 1]
    assert ("(system-network)" in profile) is network


def test_the_timeout_reaches_the_process(fake: Fake, root: Path) -> None:
    run_oracle(OracleSpec(command=COMMAND, timeout_s=7.5), root)
    run_oracle(OracleSpec(command=COMMAND), root)

    assert fake.timeouts == [7.5, DEFAULT_TIMEOUT_S]


def test_the_default_timeout_is_the_task_schemas() -> None:
    schema = load_schema("task")["properties"]["oracle"]["properties"]["timeout_s"]
    assert DEFAULT_TIMEOUT_S == schema["default"] == 300


@pytest.mark.parametrize(("exit_code", "status"), [(0, "PASS"), (1, "FAIL"), (-9, "FAIL")])
def test_without_a_report_the_exit_code_decides(
    fake: Fake, root: Path, exit_code: int, status: OracleStatus
) -> None:
    fake.exit_code = exit_code

    assert judge(root, None) == OracleResult(status, exit_code, "")


def test_stderr_is_captured_without_the_sandbox_paths(fake: Fake, root: Path) -> None:
    def command(cwd: Path) -> None:
        temp = fake.argvs[-1][fake.argvs[-1].index("-D") + 1 :]
        temp_dir = next(p for p in temp if p.startswith("TEMP_DIR=")).removeprefix("TEMP_DIR=")
        fake.stderr = f"error in {cwd}/a.py, see {temp_dir}/log\n".encode()

    fake.command = command
    fake.exit_code = 3

    assert judge(root, None).stderr == "error in ./a.py, see $TMPDIR/log\n"


def test_truncated_stderr_is_marked(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    def run_process(argv: Sequence[str], **_: object) -> ProcessResult:
        if argv[-1] == "/usr/bin/true":
            return ProcessResult(0, b"", b"", 0, timed_out=False)
        return ProcessResult(1, b"start", b"end\n", 1000, timed_out=False)

    monkeypatch.setattr(sandbox, "run_process", run_process)

    assert judge(root, None).stderr == (
        "start\n[truncated: showing the first 5 and last 4 of 1000 bytes]\nend\n"
    )


# --- The status ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("report", "exit_code", "status", "failing"),
    [
        (PASSED, 0, "PASS", ()),
        (FAILURES, 1, "FAIL", FAILING),
        (FAILURES, 0, "FAIL", FAILING),
        (COLLECTION_ERROR, 2, "FAIL", ("tests.test_broken",)),
        (PASSED, 1, "FAIL", ()),
        (PASSED, -9, "FAIL", ()),
        (FAILURES, -9, "FAIL", FAILING),
        (EMPTY, 4, "FAIL", ()),
        (EMPTY, 5, "FAIL", ()),
        (None, 4, "FAIL", ()),
        (b"<testsuites>", 1, "FAIL", ()),
        (None, 0, "ERROR", ()),
        (b"<testsuites>", 0, "ERROR", ()),
        (EMPTY, 0, "ERROR", ()),
        (SKIPS, 0, "ERROR", ()),
        (CUT_SHORT, 0, "ERROR", ()),
    ],
)
def test_the_status(
    fake: Fake,
    root: Path,
    report: bytes | None,
    exit_code: int,
    status: OracleStatus,
    failing: tuple[str, ...],
) -> None:
    if report is not None:
        fake.command = writes(report)
    fake.exit_code = exit_code

    assert judge(root) == OracleResult(status, exit_code, "", failing)


@pytest.mark.parametrize("report", [None, FAILURES], ids=["no-report", "report-written"])
def test_a_timeout(fake: Fake, root: Path, report: bytes | None) -> None:
    if report is not None:
        fake.command = writes(report)
    fake.exit_code = None
    fake.stderr = b"started\n"

    assert judge(root) == OracleResult("TIMEOUT", None, "started\n")


def test_a_report_in_a_new_folder(fake: Fake, root: Path) -> None:
    fake.command = writes(PASSED, "out/reports/r.xml")

    assert judge(root, "out/reports/r.xml").status == "PASS"


def test_an_oversized_report_is_unusable(
    fake: Fake, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake.command = writes(PASSED)
    monkeypatch.setattr(oracle, "MAX_REPORT_BYTES", len(PASSED))
    assert judge(root).status == "PASS"

    monkeypatch.setattr(oracle, "MAX_REPORT_BYTES", len(PASSED) - 1)
    assert judge(root).status == "ERROR"


def _link(cwd: Path) -> None:
    (cwd / "real.xml").write_bytes(PASSED)
    (cwd / "report.xml").symlink_to("real.xml")


def _fifo(cwd: Path) -> None:
    os.mkfifo(cwd / "report.xml")


def _folder(cwd: Path) -> None:
    (cwd / "report.xml").mkdir()


@pytest.mark.parametrize("command", [_link, _fifo, _folder], ids=["link", "fifo", "folder"])
def test_what_is_not_a_regular_file_is_unusable(
    fake: Fake, root: Path, command: Callable[[Path], None]
) -> None:
    fake.command = command

    assert judge(root) == OracleResult("ERROR", 0, "")


def test_a_parent_folder_swapped_for_a_link_is_not_followed(
    fake: Fake, root: Path, tmp_path: Path
) -> None:
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "r.xml").write_bytes(PASSED)
    fake.command = lambda cwd: (cwd / "out").symlink_to(tmp_path / "outside")

    assert judge(root, "out/r.xml").status == "ERROR"


@pytest.mark.parametrize(
    ("report", "reason"),
    [
        (None, "No such file"),
        (b"<html/>", "html"),
        (b"<!DOCTYPE x><testsuite/>", "DOCTYPE"),
    ],
)
def test_an_unusable_report_logs_why(
    fake: Fake, root: Path, caplog: pytest.LogCaptureFixture, report: bytes | None, reason: str
) -> None:
    if report is not None:
        fake.command = writes(report)

    with caplog.at_level(logging.WARNING, logger="agent_bisect.oracle"):
        judge(root)

    [record] = caplog.records
    assert record.levelno == logging.WARNING
    assert reason in record.getMessage()


def test_artifacts_lose_the_workspace_path(fake: Fake, root: Path) -> None:
    case = '<testcase classname="t" name="test_in[{}/a]"><failure/></testcase>'
    # Two names that only the path told apart become one.
    report = f"<testsuite>{case.format(root)}{case.format('.')}</testsuite>"
    fake.command = writes(report.encode())
    fake.exit_code = 1

    assert judge(root).failing_artifacts == ("t::test_in[./a]",)


# --- An old report -------------------------------------------------------------------


@pytest.mark.parametrize(("exit_code", "status"), [(0, "ERROR"), (None, "TIMEOUT")])
def test_an_old_report_is_deleted(
    fake: Fake, root: Path, exit_code: int | None, status: OracleStatus
) -> None:
    (root / "report.xml").write_bytes(PASSED)
    fake.exit_code = exit_code

    assert judge(root).status == status
    assert not (root / "report.xml").exists()


def test_an_old_report_that_is_a_link_is_removed_and_not_its_target(fake: Fake, root: Path) -> None:
    (root / "kept.xml").write_bytes(PASSED)
    (root / "report.xml").symlink_to("kept.xml")

    assert judge(root).status == "ERROR"
    assert not os.path.lexists(root / "report.xml")
    assert (root / "kept.xml").read_bytes() == PASSED


def test_an_old_report_behind_a_folder_link_inside_the_workspace_is_deleted(
    fake: Fake, root: Path
) -> None:
    (root / "real").mkdir()
    (root / "real" / "r.xml").write_bytes(PASSED)
    (root / "out").symlink_to("real")

    assert judge(root, "out/r.xml").status == "ERROR"
    assert not (root / "real" / "r.xml").exists()


def test_a_report_behind_a_folder_link_leading_outside_is_never_used(
    fake: Fake, root: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "r.xml").write_bytes(PASSED)
    (root / "out").symlink_to(tmp_path / "outside")

    assert judge(root, "out/r.xml").status == "ERROR"
    assert (tmp_path / "outside" / "r.xml").read_bytes() == PASSED
    assert "leads" in caplog.text or "absolute" in caplog.text
    assert len(fake.argvs) == 1


def test_a_folder_at_the_report_path_makes_it_unusable(fake: Fake, root: Path) -> None:
    (root / "report.xml").mkdir()

    def command(cwd: Path) -> None:
        (cwd / "report.xml").rmdir()
        (cwd / "report.xml").write_bytes(PASSED)

    fake.command = command

    assert judge(root).status == "ERROR"


def test_only_the_new_report_counts(fake: Fake, root: Path) -> None:
    (root / "report.xml").write_bytes(PASSED)
    fake.command = writes(FAILURES)
    fake.exit_code = 1

    assert judge(root).failing_artifacts == FAILING


# --- What can't be run ---------------------------------------------------------------


def test_a_sandbox_that_will_not_start_raises(fake: Fake, root: Path) -> None:
    fake.check_exit_code = 71

    with pytest.raises(SandboxError):
        judge(root)

    assert fake.argvs == []


def test_a_workspace_that_is_not_there_raises(fake: Fake, root: Path) -> None:
    with pytest.raises(SandboxError):
        judge(root / "nothing")

    assert fake.argvs == []


def test_a_linked_workspace_is_left_untouched(fake: Fake, root: Path, tmp_path: Path) -> None:
    (root / "report.xml").write_bytes(PASSED)
    (tmp_path / "link").symlink_to(root)

    with pytest.raises(SandboxError):
        judge(tmp_path / "link")

    assert (root / "report.xml").read_bytes() == PASSED
    assert fake.argvs == []


def test_a_workspace_holding_the_home_folder_is_left_untouched(
    fake: Fake, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (root / "report.xml").write_bytes(PASSED)
    monkeypatch.setenv("HOME", str(root / "home"))
    (root / "home").mkdir()

    with pytest.raises(SandboxError):
        judge(root)

    assert (root / "report.xml").read_bytes() == PASSED
    assert fake.argvs == []


@pytest.mark.parametrize(
    "junit_xml",
    [
        "",
        "/tmp/report.xml",
        "../report.xml",
        "a/../report.xml",
        "re\0port.xml",
        "\ud800.xml",
        ".git/report.xml",
        "a/.Agent-Bisect/report.xml",
        ".git",
        "reports/",
        ".",
    ],
)
def test_a_bad_junit_path_is_refused(junit_xml: str) -> None:
    with pytest.raises(ValueError, match="junit_xml"):
        OracleSpec(command=COMMAND, junit_xml=junit_xml)


def test_an_empty_command_is_refused() -> None:
    with pytest.raises(ValueError, match="command"):
        OracleSpec(command=())


@pytest.mark.parametrize("timeout_s", [0, -1])
def test_a_timeout_that_is_not_positive_is_refused(timeout_s: float) -> None:
    with pytest.raises(ValueError, match="timeout_s"):
        OracleSpec(command=COMMAND, timeout_s=timeout_s)


# --- The real sandbox ------------------------------------------------------------------


def test_the_sample_task_in_the_real_sandbox(tmp_path: Path) -> None:
    if reason := nested_sandbox_reason():
        pytest.skip(reason)
    command = ("python", "-m", "pytest", "-q", "-p", "no:cacheprovider")
    spec = OracleSpec(
        command=(*command, "--junit-xml=report.xml"), junit_xml="report.xml", timeout_s=60
    )

    broken = run_oracle(spec, copy_workspace(tmp_path / "broken"))
    fixed = run_oracle(spec, copy_workspace(tmp_path / "fixed", fixed=True))

    assert (broken.status, broken.exit_code) == ("FAIL", 1), broken.stderr
    assert broken.failing_artifacts
    assert (fixed.status, fixed.exit_code, fixed.failing_artifacts) == ("PASS", 0, ()), fixed.stderr

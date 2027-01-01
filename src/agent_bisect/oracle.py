"""The oracle: a task's test command, run in the command sandbox, decides how a run did.

The exit code alone decides when the task names no JUnit report. With a report, exit 0 is
`PASS` only if the report shows that tests passed, none failed and it has no sign of a
session cut short. If it lists failures it's `FAIL`, and otherwise `ERROR`, as model-written
code can exit 0 early. Any other exit is `FAIL`, and a timeout is `TIMEOUT`.

A report that was in the workspace before the command ran is deleted, so it's never read as
this run's.

Two limits. Code under test runs in the same process as the tests, so it can forge a report
or an exit code. And `pytest.exit(returncode=0)` in a fixture's setup or teardown leaves a
report that doesn't show that later tests never ran, so that run is a `PASS`.
"""

import logging
from dataclasses import dataclass
from pathlib import Path

from agent_bisect.command_output import clean_paths, output_text
from agent_bisect.interfaces import OracleResult, OracleStatus
from agent_bisect.jail import Jail, NotAFileError, Parts, PathRejectedError
from agent_bisect.junit import JUnitError, JUnitReport, parse_junit
from agent_bisect.sandbox import CommandSandbox
from agent_bisect.snapshots import EXCLUDED_NAMES

DEFAULT_TIMEOUT_S = 300.0
"""The task schema's default."""
MAX_REPORT_BYTES = 20_000_000

_log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True, kw_only=True)
class OracleSpec:
    """A task's oracle. A value that can't work raises ValueError."""

    command: tuple[str, ...]
    timeout_s: float = DEFAULT_TIMEOUT_S
    junit_xml: str | None = None
    """Where the command writes its JUnit XML report, relative to the workspace."""
    network: bool = False

    def __post_init__(self) -> None:
        if not self.command:
            raise ValueError("the oracle command is empty")
        if not self.timeout_s > 0:
            raise ValueError(f"the oracle's timeout_s must be positive: {self.timeout_s}")
        if self.junit_xml is not None:
            _check_report_path(self.junit_xml)


def _check_report_path(path: str) -> None:
    names = path.split("/")
    if path.startswith("/") or ".." in names or "\0" in path:
        problem = "must be a relative path without '..' or NUL"
    elif names[-1] in ("", "."):
        problem = "must name a file"
    elif any(name.casefold() in EXCLUDED_NAMES for name in names):
        problem = "can't go through .git or .agent-bisect"
    else:
        try:
            path.encode()
            return
        except UnicodeEncodeError:
            problem = "can't be encoded as UTF-8"
    raise ValueError(f"junit_xml {problem}: {path!r}")


def run_oracle(spec: OracleSpec, root: Path) -> OracleResult:
    """Run the oracle in the workspace `root` and judge what it did.

    `root` is a throwaway copy of the workspace: the command may change it, and an old
    report in it is deleted. Raises `SandboxError` if the sandbox can't be used.
    """
    sandbox = CommandSandbox(network=spec.network, timeout_s=spec.timeout_s, stderr_only=True)
    # Before anything is deleted: a workspace the sandbox refuses is left as it is.
    sandbox.check_workspace(root)
    # Resolved before the run, so that the command can't redirect the read.
    report_parts = None if spec.junit_xml is None else _delete_old_report(spec.junit_xml, root)
    result = sandbox.run(spec.command, root)
    process = result.process

    report = None
    if report_parts is not None and not process.timed_out:
        report = _read_report(report_parts, root)
    status: OracleStatus
    if process.timed_out:
        status = "TIMEOUT"
    elif process.exit_code != 0:
        status = "FAIL"
    elif spec.junit_xml is None or (report is not None and report.passed):
        status = "PASS"
    elif report is not None and report.failing:
        status = "FAIL"
    else:
        status = "ERROR"
    failing = () if report is None else report.failing
    return OracleResult(
        status,
        process.exit_code,
        output_text(result, root),
        # A parametrized test's ID can hold a path.
        tuple(sorted({clean_paths(test, result, root) for test in failing})),
    )


def _delete_old_report(junit_xml: str, root: Path) -> Parts | None:
    """Delete any report already there. Returns its names, or None if it can't be used."""
    folder, _, name = junit_xml.rpartition("/")
    try:
        with Jail(root) as jail:
            parts = (*jail.resolve(folder), name)
            jail.remove(parts)
    except (PathRejectedError, OSError) as error:
        _log.warning("can't use the JUnit report %s: %s", junit_xml, error)
        return None
    return parts


def _read_report(parts: Parts, root: Path) -> JUnitReport | None:
    """The report the command wrote, or None if there's no usable one."""
    try:
        with Jail(root) as jail, jail.open_file(parts) as file:
            data = file.read(MAX_REPORT_BYTES + 1)
        if len(data) > MAX_REPORT_BYTES:
            raise JUnitError(f"it's over {MAX_REPORT_BYTES} bytes")
        return parse_junit(data)
    except (NotAFileError, OSError, JUnitError) as error:
        _log.warning("can't use the JUnit report %s: %s", "/".join(parts), error)
        return None

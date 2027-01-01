"""Step 12: the `run` and `list` commands (with invariants I1 and I7).

The tests call `main` in process and give it a `ScriptedModel`, as there's no real model
yet. Where the sandbox can't start, `Fake` stands in for the command it would run.
"""

import json
import os
import signal
import tempfile
from collections.abc import Sequence
from contextlib import closing
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import pytest
from test_oracle import FAILING, FAILURES, Fake
from test_snapshots import assert_i1, git

from agent_bisect import repository, sandbox
from agent_bisect.cli import main
from agent_bisect.interfaces import ModelResponse, Run, Step
from agent_bisect.recorder import MAX_OUTPUT_TOKENS, Model
from agent_bisect.task_file import DEFAULT_SYSTEM, TaskFile
from fixtures.builders import make_run
from fixtures.recording import (
    Project,
    RecordingClient,
    call,
    done,
    make_project,
    open_stores,
    respond,
    scripted,
)
from fixtures.sample import SAMPLE_TASK_DIR, copy_workspace
from fixtures.sandbox import nested_sandbox_reason
from fixtures.trees import describe

FIX = (SAMPLE_TASK_DIR / "fix" / "wordstats.py").read_text()
WRONG = "def words(text):\n    return []\n"
PYTEST = ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"]


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Project:
    project = make_project(tmp_path)
    monkeypatch.setattr(tempfile, "tempdir", str(project.temp))
    monkeypatch.chdir(project.root)
    # The commands make the data directory themselves.
    project.data.rmdir()
    (project.workspace / "README.md").unlink()
    project.workspace.rmdir()
    copy_workspace(project.workspace)
    return project


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Fake:
    """An oracle that passes only if `wordstats.py` holds the known fix. Runs nothing."""
    fake = Fake()

    def command(cwd: Path) -> None:
        source = cwd / "wordstats.py"
        fake.exit_code = 0 if source.is_file() and source.read_text() == FIX else 1

    fake.command = command
    monkeypatch.setattr(sandbox, "run_process", fake)
    return fake


@dataclass
class Models:
    """The `new_model` given to `main`: a script for each task id, and its client after."""

    scripts: dict[str, Sequence[ModelResponse]]
    clients: dict[str, RecordingClient] = field(default_factory=lambda: {})

    def __call__(self, task: TaskFile) -> Model:
        client = self.clients[task.id] = scripted(self.scripts[task.id])
        return Model("requested-model", client)


def writes(*contents: str) -> list[ModelResponse]:
    """A step that writes `wordstats.py` for each of `contents`, then the reply that ends it."""
    calls = [call("write_file", path="wordstats.py", content=content) for content in contents]
    return [*(respond(one) for one in calls), done()]


def write_task(project: Project, task_id: str, name: str | None = None, **fields: Any) -> str:
    """Write `tasks/<name>.json`, and return its path relative to the project."""
    document: dict[str, Any] = {
        "id": task_id,
        "prompt": f"Fix wordstats.py ({task_id}).",
        "workspace": "../ws",
        "oracle": {"command": PYTEST, "timeout_s": 60},
    } | fields
    path = Path("tasks") / f"{name or task_id}.json"
    (project.root / path).parent.mkdir(exist_ok=True)
    (project.root / path).write_text(
        json.dumps({key: value for key, value in document.items() if value is not None})
    )
    return str(path)


def run_task(path: str, models: Models, *extra: str) -> int:
    return main(["run", "--task", path, *extra], new_model=models)


def runs_of(project: Project) -> list[Run]:
    with closing(repository.connect(project.data / "traces.db")) as conn:
        return repository.list_runs(conn)


def only(project: Project) -> Run:
    [run] = runs_of(project)
    return run


def steps_of(project: Project, run: Run) -> list[Step]:
    with closing(repository.connect(project.data / "traces.db")) as conn:
        return repository.get_steps(conn, run.run_id)


def lines(capsys: pytest.CaptureFixture[str]) -> list[list[str]]:
    return [line.split() for line in capsys.readouterr().out.splitlines()]


# --- run ----------------------------------------------------------------------------


def test_run_task_records_a_run_with_its_steps(
    project: Project, fake: Fake, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_task(project, "good")

    assert run_task(path, Models({"good": writes(FIX)})) == 0

    run = only(project)
    assert lines(capsys) == [[run.run_id, "PASS", "good"]]
    assert len(steps_of(project, run)) == 2
    assert run.agent_version == "agent-bisect-0.1.0"
    assert project.data.stat().st_mode & 0o777 == 0o700
    assert {p.name for p in project.data.iterdir()} >= {"traces.db", "git", "blobs", "trees"}
    assert list(project.temp.iterdir()) == []


def test_the_stored_task_document_is_the_one_that_was_used(project: Project, fake: Fake) -> None:
    path = write_task(project, "good")

    run_task(path, Models({"good": writes(FIX)}), "--oracle-cmd", "check it")

    with open_stores(project) as stores:
        document = json.loads(stores.blobs.get(only(project).task_spec_hash))
    assert document == {
        "id": "good",
        "prompt": "Fix wordstats.py (good).",
        "workspace": "../ws",
        "system": DEFAULT_SYSTEM,
        "oracle": {"command": ["check", "it"], "timeout_s": 60},
        "limits": {"max_steps": 80},
        "network": False,
    }


def test_run_suite_records_its_tasks_in_name_order(
    project: Project, fake: Fake, capsys: pytest.CaptureFixture[str]
) -> None:
    write_task(project, "second", "b")
    write_task(project, "first", "a")
    (project.root / "tasks" / "notes.txt").write_text("not a task")
    (project.root / "tasks" / "sub").mkdir()
    (project.root / "tasks" / "sub" / "c.json").write_text("not a task either")
    models = Models({"first": writes(FIX), "second": writes(WRONG)})

    assert main(["run", "--suite", "tasks"], new_model=models) == 0

    assert [line[1:] for line in lines(capsys)] == [["PASS", "first"], ["FAIL", "second"]]
    assert len(runs_of(project)) == 2


@pytest.mark.parametrize("suite", ["empty", "ws/wordstats.py", "missing"])
def test_a_suite_with_no_tasks_is_an_error(
    project: Project, capsys: pytest.CaptureFixture[str], suite: str
) -> None:
    (project.root / "empty").mkdir()

    assert main(["run", "--suite", suite], new_model=Models({})) == 2

    assert capsys.readouterr().err.startswith(f"agent-bisect: error: {suite}: ")
    assert not project.data.exists()


def test_an_invalid_task_file_is_a_readable_error(
    project: Project, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_task(project, "bad", prompt=None)

    assert run_task(path, Models({})) == 2

    out = capsys.readouterr()
    assert out.err.startswith(f"agent-bisect: error: {path}: invalid task document")
    assert "prompt" in out.err
    assert "Traceback" not in out.err
    assert out.out == ""
    assert not project.data.exists()


def test_a_suite_with_invalid_files_names_them_all_and_runs_nothing(
    project: Project, capsys: pytest.CaptureFixture[str]
) -> None:
    write_task(project, "good", "a")
    write_task(project, "bad", "b", workspace="nowhere")
    (project.root / "tasks" / "c.json").write_text("{")
    models = Models({"good": writes(FIX)})

    assert main(["run", "--suite", "tasks"], new_model=models) == 2

    error = capsys.readouterr().err
    assert "agent-bisect: error: tasks/b.json: " in error
    assert "agent-bisect: error: tasks/c.json: " in error
    assert "a.json" not in error
    assert models.clients == {}
    assert not project.data.exists()


def test_without_a_model_run_checks_the_task_and_records_nothing(
    project: Project, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_task(project, "good")

    assert main(["run", "--task", path]) == 2

    assert "can't call a model yet" in capsys.readouterr().err
    assert not project.data.exists()


def test_a_suite_goes_on_after_a_harness_error(
    project: Project, fake: Fake, capsys: pytest.CaptureFixture[str]
) -> None:
    (project.root / "odd").mkdir()
    os.mkfifo(project.root / "odd" / "pipe")
    write_task(project, "broken", "a", workspace="../odd")
    write_task(project, "good", "b")
    models = Models({"broken": [done()], "good": writes(FIX)})

    assert main(["run", "--suite", "tasks"], new_model=models) == 2

    out = capsys.readouterr()
    assert out.err.startswith("agent-bisect: error: task broken: ")
    assert [line.split()[1:] for line in out.out.splitlines()] == [["PASS", "good"]]
    assert only(project).final_status == "PASS"


def test_a_data_directory_that_cant_be_made_is_an_error(
    project: Project, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_task(project, "good")
    project.data.write_text("a file in the way")

    assert run_task(path, Models({"good": writes(FIX)})) == 2

    assert capsys.readouterr().err.startswith("agent-bisect: error: ")


@pytest.mark.parametrize(
    "arguments",
    [
        ["run"],
        ["run", "--task", "a.json", "--suite", "tasks"],
        ["list", "--status", "ERROR"],
    ],
)
def test_usage_errors_exit_2(project: Project, arguments: list[str]) -> None:
    with pytest.raises(SystemExit) as exit_:
        main(arguments)

    assert exit_.value.code == 2
    assert not project.data.exists()


# --- Judging ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("exit_code", "status", "failing"),
    [(0, "PASS", ()), (1, "FAIL", FAILING), (None, "TIMEOUT", ())],
)
def test_a_finished_run_gets_the_oracles_verdict(
    project: Project,
    fake: Fake,
    capsys: pytest.CaptureFixture[str],
    exit_code: int | None,
    status: str,
    failing: tuple[str, ...],
) -> None:
    def command(cwd: Path) -> None:
        # The final state, in a copy.
        assert (cwd / "wordstats.py").read_text() == FIX
        assert cwd != project.workspace
        if status == "FAIL":
            (cwd / "report.xml").write_bytes(FAILURES)

    fake.command = command
    fake.exit_code = exit_code
    fake.stderr = b"what went wrong\n"
    junit = "report.xml" if status == "FAIL" else None
    oracle = {"command": PYTEST} | ({"junit_xml": junit} if junit else {})
    path = write_task(project, "t", oracle=oracle)
    extra = () if junit else ("--oracle-cmd", "judge")

    assert run_task(path, Models({"t": writes(FIX)}), *extra) == 0

    run = only(project)
    assert lines(capsys) == [[run.run_id, status, "t"]]
    assert (run.final_status, run.oracle_exit_code) == (status, exit_code)
    assert run.oracle_stderr == "what went wrong\n"
    assert run.failing_artifacts == failing
    [cwd] = fake.cwds
    assert not cwd.exists()


def test_the_oracle_judges_the_state_after_the_last_step(project: Project, fake: Fake) -> None:
    path = write_task(project, "t")

    assert run_task(path, Models({"t": writes(WRONG, FIX)})) == 0

    assert only(project).final_status == "PASS"


def test_an_oracle_error_leaves_the_run_unjudged(
    project: Project, fake: Fake, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.command = lambda cwd: None
    fake.stderr = b"no report\n"
    path = write_task(project, "t", oracle={"command": PYTEST, "junit_xml": "report.xml"})

    assert run_task(path, Models({"t": writes(FIX)})) == 2

    run = only(project)
    assert (run.final_status, run.oracle_exit_code, run.oracle_stderr) == (
        "INTERRUPTED",
        0,
        "no report\n",
    )
    out = capsys.readouterr()
    assert out.out == ""
    assert out.err.startswith("agent-bisect: error: task t: ")
    assert run.run_id in out.err


def test_a_sandbox_failure_while_judging_leaves_the_run_unjudged(
    project: Project, fake: Fake, capsys: pytest.CaptureFixture[str]
) -> None:
    fake.check_exit_code = 71
    path = write_task(project, "t")

    assert run_task(path, Models({"t": writes(FIX)})) == 2

    run = only(project)
    assert (run.final_status, run.oracle_exit_code, run.oracle_stderr) == (
        "INTERRUPTED",
        None,
        None,
    )
    assert run.run_id in capsys.readouterr().err
    assert list(project.temp.iterdir()) == []


def test_sigterm_while_judging_cleans_up(project: Project, fake: Fake) -> None:
    def command(cwd: Path) -> None:
        # Checked first: with the default handler the signal would kill pytest.
        assert signal.getsignal(signal.SIGTERM) != signal.SIG_DFL
        signal.raise_signal(signal.SIGTERM)

    fake.command = command
    path = write_task(project, "t")

    with pytest.raises(SystemExit) as exit_:
        run_task(path, Models({"t": writes(FIX)}))

    assert exit_.value.code == 143
    run = only(project)
    assert (run.final_status, run.oracle_exit_code) == ("INTERRUPTED", None)
    assert len(steps_of(project, run)) == 2
    assert list(project.temp.iterdir()) == []
    assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL


@pytest.mark.parametrize(
    ("limits", "status"),
    [({"max_steps": 1}, "TIMEOUT"), ({"max_tokens": 10}, "BUDGET_EXCEEDED")],
)
def test_a_run_ended_by_a_limit_isnt_judged(
    project: Project,
    fake: Fake,
    capsys: pytest.CaptureFixture[str],
    limits: dict[str, int],
    status: str,
) -> None:
    path = write_task(project, "t", limits=limits)

    assert run_task(path, Models({"t": writes(FIX)})) == 0
    assert main(["list"]) == 0

    run = only(project)
    assert (run.final_status, run.oracle_exit_code, run.oracle_stderr) == (status, None, None)
    assert fake.argvs == []
    assert status in capsys.readouterr().out.splitlines()[-1]


# --- Settings -----------------------------------------------------------------------


def test_oracle_cmd_overrides_the_command(project: Project, fake: Fake) -> None:
    path = write_task(project, "t", oracle={"command": ["make"], "timeout_s": 9})

    run_task(path, Models({"t": [done()]}), "--oracle-cmd", "pytest -k 'a or b'")

    assert fake.argvs[0][-3:] == ["pytest", "-k", "a or b"]
    assert "make" not in fake.argvs[0]
    assert fake.timeouts == [9]


def test_oracle_cmd_works_for_a_task_with_no_oracle(project: Project, fake: Fake) -> None:
    path = write_task(project, "t", oracle=None)

    assert run_task(path, Models({"t": [done()]}), "--oracle-cmd", "judge") == 0

    assert fake.argvs[0][-1] == "judge"


def test_paths_are_relative_to_the_task_file(project: Project, fake: Fake) -> None:
    # Where "../ws" would lead from the current directory.
    decoy = project.base / "ws"
    decoy.mkdir()
    (decoy / "decoy.txt").write_text("wrong one\n")
    path = write_task(project, "t")

    run_task(path, Models({"t": [done()]}))

    mounted = project.base / "mounted"
    with open_stores(project) as stores:
        stores.mounter.mount(only(project).initial_tree_sha, mounted)
    assert describe(mounted) == describe(project.workspace)


def test_the_system_prompt_and_output_limit_reach_the_model(project: Project, fake: Fake) -> None:
    write_task(project, "own", "a", system="Be brief.")
    write_task(project, "default", "b")
    models = Models({"own": [done()], "default": [done()]})

    main(["run", "--suite", "tasks"], new_model=models)

    [own], [default] = models.clients["own"].requests, models.clients["default"].requests
    assert (own.system, default.system) == ("Be brief.", DEFAULT_SYSTEM)
    assert (own.model, own.max_tokens) == ("requested-model", MAX_OUTPUT_TOKENS)
    assert {tool.name for tool in own.tools} == {
        "read_file",
        "write_file",
        "apply_patch",
        "search",
        "bash",
    }


def test_network_is_for_the_bash_tool_only(project: Project, fake: Fake) -> None:
    path = write_task(project, "t", network=True)

    run_task(path, Models({"t": [respond(call("bash", command="ls")), done()]}))

    profiles = [argv[argv.index("-p") + 1] for argv in fake.argvs]
    assert ["(system-network)" in profile for profile in profiles] == [True, False]


def test_a_run_leaves_the_users_repository_untouched(
    project: Project, fake: Fake, monkeypatch: pytest.MonkeyPatch
) -> None:
    git("init", "--quiet", cwd=project.workspace)
    git("add", "--all", cwd=project.workspace)
    git("commit", "--quiet", "-m", "start", cwd=project.workspace)
    # The usual case: the command is run from the workspace itself.
    monkeypatch.chdir(project.workspace)
    outside = project.base / "task.json"
    outside.write_text(
        json.dumps(
            {
                "id": "t",
                "prompt": "Fix it.",
                "workspace": str(project.workspace),
                "oracle": {"command": ["judge"]},
            }
        )
    )
    before = assert_i1(project.workspace)

    assert run_task(str(outside), Models({"t": writes(FIX)})) == 0

    assert assert_i1(project.workspace) == before
    assert (project.workspace / "wordstats.py").read_text() != FIX


# --- list ---------------------------------------------------------------------------


def test_list_shows_the_newest_first(project: Project, capsys: pytest.CaptureFixture[str]) -> None:
    project.data.mkdir()
    with open_stores(project) as stores:
        named = stores.blobs.put_json({"id": "named"})
        repository.save_run(
            stores.conn,
            make_run(
                "run_old",
                task_spec_hash=named,
                created_at="2026-01-01 00:00:00",
                total_input_tokens=100,
                total_output_tokens=23,
            ),
        )
        for run_id, spec_hash in [
            ("run_missing", "0" * 64),
            ("run_not_json", stores.blobs.put(b"{")),
            ("run_no_id", stores.blobs.put_json([])),
        ]:
            repository.save_run(
                stores.conn,
                make_run(
                    run_id,
                    task_spec_hash=spec_hash,
                    final_status="PASS",
                    created_at="2026-02-01 12:30:00",
                ),
            )

    assert main(["list"]) == 0

    header, *rows = capsys.readouterr().out.splitlines()
    assert header.split() == ["RUN", "STATUS", "TASK", "TOKENS", "CREATED", "(UTC)"]
    assert [row.split() for row in rows] == [
        ["run_not_json", "PASS", "?", "0", "2026-02-01", "12:30:00"],
        ["run_no_id", "PASS", "?", "0", "2026-02-01", "12:30:00"],
        ["run_missing", "PASS", "?", "0", "2026-02-01", "12:30:00"],
        ["run_old", "FAIL", "named", "123", "2026-01-01", "00:00:00"],
    ]


def test_list_without_a_database_creates_nothing(
    project: Project, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["list", "--status", "FAIL"]) == 0

    assert "No runs" in capsys.readouterr().out
    assert not project.data.exists()


def test_list_of_a_damaged_database_is_an_error(
    project: Project, capsys: pytest.CaptureFixture[str]
) -> None:
    project.data.mkdir()
    (project.data / "traces.db").write_bytes(b"not a database, but long enough " * 10)

    assert main(["list"]) == 2

    assert capsys.readouterr().err.startswith("agent-bisect: error: ")


# --- End to end ---------------------------------------------------------------------


@pytest.mark.e2e
@pytest.mark.parametrize("oracle", ["fake", "real"])
def test_list_status_fail_shows_only_the_failing_task(
    project: Project,
    request: pytest.FixtureRequest,
    capsys: pytest.CaptureFixture[str],
    oracle: str,
) -> None:
    if oracle == "fake":
        request.getfixturevalue("fake")
    elif reason := nested_sandbox_reason():
        pytest.skip(reason)
    write_task(project, "passing", "a")
    write_task(project, "failing", "b")
    # Each run changes the file twice, so that its steps leave different states.
    written = {"passing": (WRONG, FIX), "failing": (FIX, WRONG)}
    models = Models({task_id: writes(*contents) for task_id, contents in written.items()})

    assert main(["run", "--suite", "tasks"], new_model=models) == 0
    capsys.readouterr()

    assert main(["list"]) == 0
    assert [row[1:3] for row in lines(capsys)[1:]] == [["FAIL", "failing"], ["PASS", "passing"]]
    assert main(["list", "--status", "FAIL"]) == 0
    assert [row[1:3] for row in lines(capsys)[1:]] == [["FAIL", "failing"]]

    # Milestone 2: every step has the prompt that was sent and the state it left.
    start = (SAMPLE_TASK_DIR / "workspace" / "wordstats.py").read_text()
    with open_stores(project) as stores:
        runs = {
            json.loads(stores.blobs.get(run.task_spec_hash))["id"]: run
            for run in repository.list_runs(stores.conn)
        }
        assert set(runs) == set(written)
        for task_id, run in runs.items():
            steps = repository.get_steps(stores.conn, run.run_id)
            requests = models.clients[task_id].requests
            assert len(steps) == len(requests) == 3
            # The last step is the reply, which writes nothing.
            left = [*written[task_id], written[task_id][-1]]
            for step, sent, content in zip(steps, requests, left, strict=True):
                messages = [asdict(message) for message in sent.messages]
                stored = json.loads(stores.blobs.get(step.prompt_messages_hash))
                assert stored == json.loads(json.dumps(messages))
                mounted = project.base / f"mounted-{step.step_id}"
                stores.mounter.mount(step.post_state_sha, mounted)
                assert (mounted / "wordstats.py").read_text() == content
            initial = project.base / f"initial-{run.run_id}"
            stores.mounter.mount(run.initial_tree_sha, initial)
            assert (initial / "wordstats.py").read_text() == start
            assert run.total_input_tokens == sum(step.input_tokens for step in steps)
            assert run.total_output_tokens == sum(step.output_tokens for step in steps)

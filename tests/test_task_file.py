"""Step 12: loading task files and suites."""

import json
import math
from pathlib import Path
from typing import Any

import pytest

from agent_bisect.schema import load_schema, validate
from agent_bisect.task_file import (
    DEFAULT_MAX_STEPS,
    DEFAULT_SYSTEM,
    TaskFileError,
    find_tasks,
    load_task,
)
from fixtures.sample import SAMPLE_TASK_DIR, TASK_FILE

MINIMAL: dict[str, Any] = {"id": "t1", "prompt": "Do it.", "workspace": "ws"}
ORACLE: dict[str, Any] = {"command": ["true"]}


def write_task(folder: Path, document: object) -> Path:
    (folder / "ws").mkdir(exist_ok=True)
    path = folder / "task.json"
    path.write_text(json.dumps(document))
    return path


def test_the_sample_task_loads() -> None:
    task = load_task(TASK_FILE)

    assert task.id == "sample-wordstats"
    assert task.prompt.startswith("The tests in tests/test_wordstats.py fail.")
    assert task.system == DEFAULT_SYSTEM
    assert task.workspace == (SAMPLE_TASK_DIR / "workspace").resolve()
    assert (task.max_steps, task.max_total_tokens, task.network) == (20, 200_000, False)
    assert task.oracle.command == ("python", "-m", "pytest", "-q", "-p", "no:cacheprovider")
    assert (task.oracle.timeout_s, task.oracle.junit_xml, task.oracle.network) == (60, None, False)
    # As written, so that the stored document doesn't depend on the machine.
    assert task.document["workspace"] == "workspace"
    validate("task", task.document)


def test_a_minimal_file_gets_the_defaults(tmp_path: Path) -> None:
    task = load_task(write_task(tmp_path, MINIMAL), "pytest -q 'a b'")

    assert task.system == DEFAULT_SYSTEM
    assert (task.max_steps, task.max_total_tokens, task.network) == (DEFAULT_MAX_STEPS, None, False)
    assert task.oracle.command == ("pytest", "-q", "a b")
    assert (task.oracle.timeout_s, task.oracle.junit_xml) == (300, None)
    assert task.document == MINIMAL | {
        "system": DEFAULT_SYSTEM,
        "limits": {"max_steps": DEFAULT_MAX_STEPS},
        "oracle": {"command": ["pytest", "-q", "a b"], "timeout_s": 300},
        "network": False,
    }
    validate("task", task.document)


def test_the_default_step_cap_is_the_schemas() -> None:
    schema = load_schema("task")["properties"]["limits"]["properties"]["max_steps"]
    assert schema["default"] == DEFAULT_MAX_STEPS


def test_every_setting_is_read(tmp_path: Path) -> None:
    document = MINIMAL | {
        "system": "Be brief.",
        "oracle": {"command": ["make"], "timeout_s": 1.5, "junit_xml": "out/report.xml"},
        "limits": {"max_steps": 3, "max_tokens": 100},
        "network": True,
    }

    task = load_task(write_task(tmp_path, document))

    assert (task.system, task.max_steps, task.max_total_tokens) == ("Be brief.", 3, 100)
    assert (task.oracle.timeout_s, task.oracle.junit_xml) == (1.5, "out/report.xml")
    # The task's network setting is for the bash tool only.
    assert (task.network, task.oracle.network) == (True, False)
    assert task.document == document


def test_oracle_cmd_replaces_only_the_command(tmp_path: Path) -> None:
    oracle = {"command": ["make"], "timeout_s": 7, "junit_xml": "r.xml"}

    task = load_task(write_task(tmp_path, MINIMAL | {"oracle": oracle}), "pytest x.py")

    assert task.oracle.command == ("pytest", "x.py")
    assert (task.oracle.timeout_s, task.oracle.junit_xml) == (7, "r.xml")
    assert task.document["oracle"] == oracle | {"command": ["pytest", "x.py"]}


def test_integer_valued_floats_become_ints(tmp_path: Path) -> None:
    document = MINIMAL | {"oracle": ORACLE, "limits": {"max_steps": 5.0, "max_tokens": 100.0}}

    task = load_task(write_task(tmp_path, document))

    assert (task.max_steps, task.max_total_tokens) == (5, 100)
    assert type(task.max_steps) is int and type(task.max_total_tokens) is int
    assert json.dumps(task.document["limits"]) == '{"max_steps": 5, "max_tokens": 100}'


def test_an_absolute_workspace_is_kept(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    document = MINIMAL | {"oracle": ORACLE, "workspace": str(elsewhere)}

    assert load_task(write_task(tmp_path, document)).workspace == elsewhere.resolve()


# --- Refusals -----------------------------------------------------------------------


def with_oracle(**fields: object) -> dict[str, Any]:
    return MINIMAL | {"oracle": ORACLE | fields}


@pytest.mark.parametrize(
    ("document", "oracle_cmd", "problem"),
    [
        pytest.param({"id": "t1"}, None, "invalid task document", id="schema"),
        pytest.param([], None, "invalid task document", id="not-an-object"),
        pytest.param(MINIMAL | {"oracle": ORACLE, "extra": 1}, None, "extra", id="unknown-key"),
        pytest.param(
            MINIMAL | {"oracle": ORACLE, "workspace": "missing"},
            None,
            "workspace isn't a directory",
            id="missing-workspace",
        ),
        pytest.param(
            MINIMAL | {"oracle": ORACLE, "workspace": "task.json"},
            None,
            "workspace isn't a directory",
            id="workspace-is-a-file",
        ),
        pytest.param(
            MINIMAL | {"oracle": ORACLE, "workspace": "w\0s"},
            None,
            "workspace isn't a directory",
            id="nul-in-workspace",
        ),
        pytest.param(MINIMAL, None, "no oracle", id="no-oracle"),
        pytest.param(MINIMAL, "", "--oracle-cmd is empty", id="empty-oracle-cmd"),
        pytest.param(with_oracle(), "  ", "--oracle-cmd is empty", id="blank-oracle-cmd"),
        pytest.param(MINIMAL, "pytest 'x", "--oracle-cmd", id="unbalanced-quotes"),
        pytest.param(with_oracle(timeout_s=math.inf), None, "timeout_s", id="infinite-timeout"),
        pytest.param(with_oracle(timeout_s=math.nan), None, "timeout_s", id="nan-timeout"),
        pytest.param(with_oracle(timeout_s=10**400), None, "too large", id="huge-timeout"),
        pytest.param(with_oracle(junit_xml="/etc/x"), None, "junit_xml", id="junit-path"),
        pytest.param(with_oracle(command=["a\0b"]), None, "NUL", id="nul-in-command"),
        pytest.param(with_oracle(command=["a\ud800"]), None, "encode", id="surrogate-in-command"),
        pytest.param(MINIMAL, "a\0b", "NUL", id="nul-in-oracle-cmd"),
        pytest.param(MINIMAL, "a\udcff", "encode", id="surrogate-in-oracle-cmd"),
        pytest.param(
            MINIMAL | {"oracle": ORACLE, "id": "t1\n"}, None, "newline", id="newline-in-id"
        ),
    ],
)
def test_a_bad_task_is_refused_naming_the_file(
    tmp_path: Path, document: object, oracle_cmd: str | None, problem: str
) -> None:
    path = write_task(tmp_path, document)

    with pytest.raises(TaskFileError) as error:
        load_task(path, oracle_cmd)

    assert str(error.value).startswith(f"{path}: ")
    assert problem in str(error.value)


@pytest.mark.parametrize(
    ("data", "problem"),
    [
        pytest.param(b"{", "not JSON", id="not-json"),
        pytest.param(b'{"id": "\xff"}', "not UTF-8", id="not-utf-8"),
        pytest.param(None, "can't be read", id="missing"),
    ],
)
def test_an_unreadable_file_is_refused_naming_it(
    tmp_path: Path, data: bytes | None, problem: str
) -> None:
    path = tmp_path / "task.json"
    if data is not None:
        path.write_bytes(data)

    with pytest.raises(TaskFileError) as error:
        load_task(path)

    assert str(error.value).startswith(f"{path}: ")
    assert problem in str(error.value)


# --- Suites -------------------------------------------------------------------------


def test_a_suite_is_the_json_files_directly_in_it_by_name(tmp_path: Path) -> None:
    for name in ("b.json", "a.json", "notes.txt", "sub/c.json", "folder.json/d.json"):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("{}")

    assert find_tasks(tmp_path) == [tmp_path / "a.json", tmp_path / "b.json"]


@pytest.mark.parametrize(
    ("name", "problem"),
    [("empty", "no *.json file"), ("file.json", "not a directory"), ("none", "not a directory")],
)
def test_a_suite_with_nothing_to_run_is_refused(tmp_path: Path, name: str, problem: str) -> None:
    (tmp_path / "empty").mkdir()
    (tmp_path / "file.json").write_text("{}")

    with pytest.raises(TaskFileError) as error:
        find_tasks(tmp_path / name)

    assert str(error.value).startswith(f"{tmp_path / name}: ")
    assert problem in str(error.value)


def test_a_suite_that_cant_be_listed_is_refused(tmp_path: Path) -> None:
    locked = tmp_path / "locked"
    locked.mkdir(mode=0o000)
    try:
        with pytest.raises(TaskFileError, match="can't be read"):
            find_tasks(locked)
    finally:
        locked.chmod(0o700)

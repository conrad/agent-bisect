"""Step 6: the repository layer for `Run` and `Step` records."""

import re
import sqlite3
import tempfile
from collections.abc import Generator, Iterator
from contextlib import closing, contextmanager
from dataclasses import MISSING, fields, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any, get_args

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

import agent_bisect
from agent_bisect.interfaces import JsonValue, OracleResult, Run, RunStatus, Step
from agent_bisect.repository import (
    RunNotFoundError,
    connect,
    get_run,
    get_steps,
    list_runs,
    migrate,
    record_step,
    save_run,
    save_step,
    set_final_status,
    set_verdict,
)
from fixtures.builders import make_run, make_step

# Surrogates can't be stored in a plain TEXT column.
texts = st.text(alphabet=st.characters(exclude_categories=["Cs"]))
json_values = st.recursive(
    st.none()
    | st.booleans()
    | st.integers()
    | st.floats(allow_nan=False, allow_infinity=False)
    | st.text(),
    lambda children: st.lists(children) | st.dictionaries(st.text(), children),
)
json_objects = st.dictionaries(st.text(), json_values)

PAYLOAD_FIELDS = ("action_payload", "observation_payload")


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "traces.db"


@pytest.fixture
def conn(db_path: Path) -> Iterator[sqlite3.Connection]:
    c = connect(db_path)
    migrate(c)
    yield c
    c.close()


@contextmanager
def fresh_database(directory: str) -> Generator[sqlite3.Connection]:
    """For Hypothesis tests, which need a new database for each example."""
    with closing(connect(Path(directory) / "traces.db")) as c:
        migrate(c)
        yield c


def assert_no_field_at_default(record: Run | Step) -> None:
    for field in fields(record):
        if field.default is not MISSING:
            assert getattr(record, field.name) != field.default, field.name


# --- Runs -------------------------------------------------------------------------


def test_every_run_field_round_trips(conn: sqlite3.Connection, db_path: Path) -> None:
    parent = make_run("parent")
    run = make_run(
        "child",
        parent_run_id="parent",
        replay_from_step=3,
        oracle_exit_code=-9,
        oracle_stderr="Traceback:\n  assert naïve == 'café' ✗ 🐍\n",
        failing_artifacts=("tests/test_a.py", "out/report.json", "données.csv"),
        total_input_tokens=1234,
        total_output_tokens=567,
        created_at="2020-02-03 04:05:06",
    )
    assert_no_field_at_default(run)

    save_run(conn, parent)
    save_run(conn, run)

    with closing(connect(db_path)) as other:
        loaded = get_run(other, "child")
    assert loaded == run
    assert isinstance(loaded.failing_artifacts, tuple)


def test_run_with_default_optional_fields_round_trips(conn: sqlite3.Connection) -> None:
    run = make_run()
    save_run(conn, run)
    assert get_run(conn, run.run_id) == run


@settings(deadline=None)
@given(
    run_id=texts,
    trace_id=texts,
    agent_version=texts,
    task_spec_hash=texts,
    initial_tree_sha=texts,
    created_at=texts,
    oracle_stderr=st.none() | texts,
    failing_artifacts=st.lists(texts).map(tuple),
    final_status=st.sampled_from(get_args(RunStatus.__value__)),
)
def test_any_run_text_round_trips(
    run_id: str,
    trace_id: str,
    agent_version: str,
    task_spec_hash: str,
    initial_tree_sha: str,
    created_at: str,
    oracle_stderr: str | None,
    failing_artifacts: tuple[str, ...],
    final_status: RunStatus,
) -> None:
    run = Run(
        run_id=run_id,
        trace_id=trace_id,
        agent_version=agent_version,
        task_spec_hash=task_spec_hash,
        initial_tree_sha=initial_tree_sha,
        final_status=final_status,
        created_at=created_at,
        oracle_stderr=oracle_stderr,
        failing_artifacts=failing_artifacts,
    )
    with tempfile.TemporaryDirectory() as directory, fresh_database(directory) as c:
        save_run(c, run)
        assert get_run(c, run_id) == run


def test_null_failing_artifacts_reads_as_empty(conn: sqlite3.Connection) -> None:
    save_run(conn, make_run("r1", failing_artifacts=("a",)))
    conn.execute("UPDATE runs SET failing_artifacts = NULL")
    assert get_run(conn, "r1").failing_artifacts == ()


def test_unknown_run_raises(conn: sqlite3.Connection) -> None:
    save_run(conn, make_run("r1"))
    with pytest.raises(RunNotFoundError, match="nope"):
        get_run(conn, "nope")


def test_saving_a_run_twice_keeps_the_first_and_its_steps(conn: sqlite3.Connection) -> None:
    run = make_run("r1")
    step = make_step("r1", 1)
    save_run(conn, run)
    save_step(conn, step)

    with pytest.raises(sqlite3.IntegrityError):
        save_run(conn, replace(run, trace_id="other", agent_version="other"))

    assert get_run(conn, "r1") == run
    assert get_steps(conn, "r1") == [step]


# --- Steps ------------------------------------------------------------------------


def test_every_step_field_round_trips(conn: sqlite3.Connection, db_path: Path) -> None:
    step = make_step("r1", 1)
    assert_no_field_at_default(step)

    save_run(conn, make_run("r1"))
    save_step(conn, step)

    with closing(connect(db_path)) as other:
        assert get_steps(other, "r1") == [step]


def test_step_none_fields_round_trip(conn: sqlite3.Connection) -> None:
    step = make_step("r1", 1, model_name=None, tool_name=None, observation_payload=None)
    save_run(conn, make_run("r1"))
    save_step(conn, step)
    assert get_steps(conn, "r1") == [step]


def test_empty_observation_is_not_none(conn: sqlite3.Connection) -> None:
    save_run(conn, make_run("r1"))
    save_step(conn, make_step("r1", 1, observation_payload={}))
    assert get_steps(conn, "r1")[0].observation_payload == {}


@settings(deadline=None)
@given(action=json_objects, observation=st.none() | json_objects)
def test_any_payload_round_trips(
    action: dict[str, JsonValue], observation: dict[str, JsonValue] | None
) -> None:
    step = make_step("r1", 1, action_payload=action, observation_payload=observation)
    with tempfile.TemporaryDirectory() as directory, fresh_database(directory) as c:
        save_run(c, make_run("r1"))
        save_step(c, step)
        assert get_steps(c, "r1") == [step]


def test_payload_key_order_is_preserved(conn: sqlite3.Connection) -> None:
    payload = {"z": 1, "a": {"y": 2, "b": 3}}
    save_run(conn, make_run("r1"))
    save_step(conn, make_step("r1", 1, action_payload=payload, observation_payload=payload))

    loaded = get_steps(conn, "r1")[0]

    for name in PAYLOAD_FIELDS:
        value: Any = getattr(loaded, name)
        assert list(value) == ["z", "a"]
        assert list(value["a"]) == ["y", "b"]


@pytest.mark.parametrize("field", PAYLOAD_FIELDS)
@pytest.mark.parametrize(
    ("payload", "error"),
    [
        ({"a": [(1, 2)]}, ValueError),
        ({"a": float("nan")}, ValueError),
        ({"a": float("inf")}, ValueError),
        ({"a": {1: "one"}}, ValueError),
        (MappingProxyType({"a": 1}), TypeError),
        ({"a": MappingProxyType({"b": 1})}, TypeError),
    ],
    ids=["tuple", "nan", "inf", "non-str-key", "mapping-proxy", "nested-mapping-proxy"],
)
def test_payload_that_would_change_is_refused(
    conn: sqlite3.Connection, field: str, payload: object, error: type[Exception]
) -> None:
    save_run(conn, make_run("r1"))
    with pytest.raises(error):
        save_step(conn, make_step("r1", 1, **{field: payload}))
    assert get_steps(conn, "r1") == []


def test_duplicate_step_index_is_rejected(conn: sqlite3.Connection) -> None:
    step = make_step("r1", 1)
    save_run(conn, make_run("r1"))
    save_step(conn, step)

    with pytest.raises(sqlite3.IntegrityError):
        save_step(conn, replace(step, step_id="other", latency_ms=1))

    assert get_steps(conn, "r1") == [step]


def test_step_for_a_missing_run_is_rejected(conn: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError):
        save_step(conn, make_step("nope", 1))


def test_steps_come_back_ordered_by_step_index(conn: sqlite3.Connection) -> None:
    save_run(conn, make_run("r1"))
    save_run(conn, make_run("r2"))
    for index in (10, 2, 11, 1, 3):
        save_step(conn, make_step("r1", index))
        save_step(conn, make_step("r2", index))

    # Without this the index returns the rows sorted even if the query doesn't ask.
    conn.execute("PRAGMA reverse_unordered_selects = ON")
    assert get_steps(conn, "r1") == [make_step("r1", i) for i in (1, 2, 3, 10, 11)]


def test_unknown_run_has_no_steps(conn: sqlite3.Connection) -> None:
    assert get_steps(conn, "nope") == []


# --- Recording a step and ending a run ---------------------------------------------


def test_record_step_adds_the_steps_tokens_to_the_run(conn: sqlite3.Connection) -> None:
    run = make_run("r1")
    save_run(conn, run)
    steps = [make_step("r1", k, input_tokens=100 * k, output_tokens=k) for k in (1, 2, 3)]

    for step in steps:
        record_step(conn, step)

    assert get_steps(conn, "r1") == steps
    assert get_run(conn, "r1") == replace(run, total_input_tokens=600, total_output_tokens=6)


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"step_id": "another"}, sqlite3.IntegrityError),
        ({"step_index": 2, "step_id": "r1-s0002", "action_payload": {"a": (1,)}}, ValueError),
    ],
    ids=["duplicate-index", "bad-payload"],
)
def test_a_step_that_cant_be_saved_adds_no_tokens(
    conn: sqlite3.Connection, changes: dict[str, Any], error: type[Exception]
) -> None:
    save_run(conn, make_run("r1"))
    record_step(conn, make_step("r1", 1))
    before = get_run(conn, "r1"), get_steps(conn, "r1")

    with pytest.raises(error):
        record_step(conn, replace(make_step("r1", 1), **changes))

    assert (get_run(conn, "r1"), get_steps(conn, "r1")) == before


def test_a_step_is_not_kept_if_the_totals_cant_be_updated(conn: sqlite3.Connection) -> None:
    save_run(conn, make_run("r1"))
    conn.execute("CREATE TRIGGER refuse BEFORE UPDATE ON runs BEGIN SELECT RAISE(ABORT, 'no'); END")

    with pytest.raises(sqlite3.IntegrityError, match="no"):
        record_step(conn, make_step("r1", 1))

    assert get_steps(conn, "r1") == []
    assert not conn.in_transaction


def test_set_final_status_changes_only_the_status(conn: sqlite3.Connection) -> None:
    run = make_run("r1", final_status="INTERRUPTED")
    save_run(conn, run)
    save_run(conn, make_run("r2", final_status="INTERRUPTED"))

    set_final_status(conn, "r1", "TIMEOUT")

    assert get_run(conn, "r1") == replace(run, final_status="TIMEOUT")
    assert get_run(conn, "r2").final_status == "INTERRUPTED"


def test_set_final_status_of_an_unknown_run_raises(conn: sqlite3.Connection) -> None:
    with pytest.raises(RunNotFoundError):
        set_final_status(conn, "nope", "TIMEOUT")


def test_set_verdict_changes_only_the_verdict_of_that_run(conn: sqlite3.Connection) -> None:
    run = make_run("r1", final_status="INTERRUPTED", total_input_tokens=7)
    other = make_run("r2", final_status="INTERRUPTED")
    save_run(conn, run)
    save_run(conn, other)
    failing = ("t::a", "t::b")

    set_verdict(conn, "r1", "FAIL", OracleResult("FAIL", 1, "boom\n", failing))

    assert get_run(conn, "r1") == replace(
        run,
        final_status="FAIL",
        oracle_exit_code=1,
        oracle_stderr="boom\n",
        failing_artifacts=failing,
    )
    assert get_run(conn, "r2") == other


def test_set_verdict_of_an_unknown_run_raises(conn: sqlite3.Connection) -> None:
    with pytest.raises(RunNotFoundError):
        set_verdict(conn, "nope", "PASS", OracleResult("PASS", 0, ""))


def test_list_runs_is_newest_first_and_filters_by_status(conn: sqlite3.Connection) -> None:
    assert list_runs(conn) == []
    runs = [
        make_run("b", created_at="2026-01-02 00:00:00", final_status="PASS"),
        make_run("a", created_at="2026-01-03 00:00:00"),
        make_run("c", created_at="2026-01-02 00:00:00", failing_artifacts=("t::a",)),
    ]
    for run in runs:
        save_run(conn, run)
    b, a, c = runs

    assert list_runs(conn) == [a, c, b]
    assert list_runs(conn, "FAIL") == [a, c]
    assert list_runs(conn, "PASS") == [b]
    assert list_runs(conn, "TIMEOUT") == []


# --- No SQL outside the repository module -----------------------------------------

SQL_PATTERNS = (
    re.compile(r"\.execute(many|script)?\("),
    re.compile(
        r"\b(insert\s+(or\s+\w+\s+)?into"
        r"|delete\s+from"
        r"|update\s+\w+\s+set"
        r"|(create|drop|alter)\s+(table|index|view|trigger))\b",
        re.IGNORECASE,
    ),
    # Upper case only: in lower case these are ordinary English words.
    re.compile(r"\b(SELECT|PRAGMA)\b"),
)
PACKAGE = Path(agent_bisect.__file__).parent
REPOSITORY = PACKAGE / "repository.py"


def sql_matches(text: str) -> list[str]:
    return [m.group(0) for pattern in SQL_PATTERNS for m in pattern.finditer(text)]


def test_no_sql_outside_the_repository_module() -> None:
    files = [
        p
        for p in sorted(PACKAGE.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts and p != REPOSITORY
    ]
    assert files

    found = {
        str(p.relative_to(PACKAGE)): matches
        for p in files
        if (matches := sql_matches(p.read_text(encoding="utf-8", errors="replace")))
    }

    assert found == {}


def test_sql_matcher_finds_the_repository_module() -> None:
    assert sql_matches(REPOSITORY.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "text",
    [
        "conn.execute(query)",
        "cur.executemany(query, rows)",
        "conn.executescript(script)",
        "INSERT INTO runs VALUES (?)",
        "insert or replace into runs values (?)",
        "delete from steps",
        'query = """\n    update runs\n    set final_status = ?\n"""',
        "Create Table t (x)",
        "drop index idx_runs_parent",
        "SELECT * FROM runs",
        "PRAGMA foreign_keys = ON",
    ],
)
def test_sql_matcher_matches_statements(text: str) -> None:
    assert sql_matches(text)


@pytest.mark.parametrize(
    "text",
    ['"update-index"', "drop the cache", "select a model", "delete the file", "create a tree"],
)
def test_sql_matcher_ignores_ordinary_strings(text: str) -> None:
    assert sql_matches(text) == []

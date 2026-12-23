"""Step 2: SQLite schema and migrations."""

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from agent_bisect import repository
from agent_bisect.repository import SCHEMA_VERSION, connect, migrate, schema_version

TABLES = {
    "schema_version",
    "runs",
    "steps",
    "provenance_edges",
    "replay_experiments",
    "triage_results",
}
INDEXES = {
    "idx_steps_run_idx",
    "idx_prov_consumer",
    "idx_replay_run",
    "idx_runs_parent",
    "idx_triage_run",
}


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "traces.db"


@pytest.fixture
def conn(db_path: Path) -> Iterator[sqlite3.Connection]:
    c = connect(db_path)
    migrate(c)
    yield c
    c.close()


def schema_rows(c: sqlite3.Connection) -> list[tuple[str, str, str]]:
    return c.execute(
        "SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()


def add_run(c: sqlite3.Connection, run_id: str = "r1", /, **cols: object) -> None:
    values: dict[str, object] = {
        "run_id": run_id,
        "trace_id": f"trace-{run_id}",
        "agent_version": "v1",
        "task_spec_hash": "h",
        "initial_tree_sha": "t",
        "final_status": "FAIL",
        **cols,
    }
    names = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    c.execute(f"INSERT INTO runs ({names}) VALUES ({marks})", tuple(values.values()))


def add_step(c: sqlite3.Connection, run_id: str = "r1", index: int = 1, /, **cols: object) -> None:
    values: dict[str, object] = {
        "step_id": f"{run_id}-{index}",
        "run_id": run_id,
        "step_index": index,
        "span_id": "s",
        "operation_name": "chat",
        "prompt_messages_hash": "p",
        "action_payload": "{}",
        "post_state_sha": "t",
        "latency_ms": 1,
        **cols,
    }
    names = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    c.execute(f"INSERT INTO steps ({names}) VALUES ({marks})", tuple(values.values()))


def add_experiment(c: sqlite3.Connection, run_id: str = "r1", /, **cols: object) -> None:
    values: dict[str, object] = {
        "experiment_id": f"e-{run_id}",
        "source_run_id": run_id,
        "intervened_step": 1,
        "operator": "resample",
        "intervention_diff": "{}",
        **cols,
    }
    names = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    c.execute(f"INSERT INTO replay_experiments ({names}) VALUES ({marks})", tuple(values.values()))


def add_triage(c: sqlite3.Connection, run_id: str = "r1", /, **cols: object) -> None:
    values: dict[str, object] = {
        "triage_id": f"t-{run_id}",
        "run_id": run_id,
        "rerun_count": 8,
        "pass_count": 3,
        **cols,
    }
    names = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    c.execute(f"INSERT INTO triage_results ({names}) VALUES ({marks})", tuple(values.values()))


def count(c: sqlite3.Connection, table: str) -> int:
    return int(c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


# --- Migrating ----------------------------------------------------------------


def test_new_db_gets_every_table_and_index(conn: sqlite3.Connection) -> None:
    rows = schema_rows(conn)
    assert {name for kind, name, _ in rows if kind == "table"} == TABLES
    assert {name for kind, name, _ in rows if kind == "index"} == INDEXES
    assert schema_version(conn) == SCHEMA_VERSION == 1


def test_migrating_again_changes_nothing(db_path: Path, conn: sqlite3.Connection) -> None:
    add_run(conn)
    before = schema_rows(conn)
    assert migrate(conn) == SCHEMA_VERSION
    with closing(connect(db_path)) as other:
        assert migrate(other) == SCHEMA_VERSION
    assert schema_rows(conn) == before
    assert count(conn, "schema_version") == SCHEMA_VERSION
    assert count(conn, "runs") == 1


@pytest.mark.parametrize("trial", range(20))
def test_concurrent_migrations_apply_once(db_path: Path, trial: int) -> None:
    errors: list[BaseException] = []

    def worker() -> None:
        try:
            c = connect(db_path)
            migrate(c)
            c.close()
        except BaseException as e:  # pragma: no cover - only on failure
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    with closing(connect(db_path)) as c:
        assert count(c, "schema_version") == SCHEMA_VERSION


def test_failed_migration_rolls_back(db_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    broken = (*repository.MIGRATIONS, ("CREATE TABLE extra (x INTEGER)", "NOT VALID SQL"))
    monkeypatch.setattr(repository, "MIGRATIONS", broken)
    monkeypatch.setattr(repository, "SCHEMA_VERSION", len(broken))
    with closing(connect(db_path)) as c:
        with pytest.raises(sqlite3.OperationalError):
            migrate(c)
        assert schema_version(c) == 1
        assert "extra" not in {name for _, name, _ in schema_rows(c)}
        assert not c.in_transaction


def test_returning_early_commits(db_path: Path) -> None:
    with closing(connect(db_path)) as c:
        migrate(c)
        assert not c.in_transaction


def test_version_of_an_empty_db_is_zero(db_path: Path) -> None:
    with closing(connect(db_path)) as c:
        assert schema_version(c) == 0


# --- Connection settings --------------------------------------------------------


def test_pragmas(conn: sqlite3.Connection) -> None:
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == repository.BUSY_TIMEOUT_MS


# --- Constraints ----------------------------------------------------------------


def test_step_for_a_missing_run_fails(conn: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        add_step(conn, "nope")


def test_deleting_a_run_cascades(conn: sqlite3.Connection) -> None:
    add_run(conn, "r1")
    add_run(conn, "r2")
    add_run(conn, "child", parent_run_id="r1", replay_from_step=1)
    for run_id in ("r1", "r2"):
        add_step(conn, run_id, 1)
        add_step(conn, run_id, 2)
        add_experiment(conn, run_id)
        add_triage(conn, run_id)
    add_step(conn, "child", 1)
    conn.execute(
        "INSERT INTO provenance_edges (run_id, producer_step_idx, consumer_step_idx,"
        " resource_type, resource_key, edge_type) VALUES ('r1', 1, 2, 'FILE', 'a', 'OVERWRITE')"
    )

    conn.execute("DELETE FROM runs WHERE run_id = 'r1'")

    assert [r[0] for r in conn.execute("SELECT run_id FROM runs")] == ["r2"]
    for table, column in (
        ("steps", "run_id"),
        ("replay_experiments", "source_run_id"),
        ("triage_results", "run_id"),
    ):
        left = {r[0] for r in conn.execute(f"SELECT {column} FROM {table}")}
        assert left == {"r2"}, table
    assert count(conn, "provenance_edges") == 0


@pytest.mark.parametrize("status", ["PASS", "FAIL", "TIMEOUT", "BUDGET_EXCEEDED", "INTERRUPTED"])
def test_valid_statuses_are_accepted(conn: sqlite3.Connection, status: str) -> None:
    add_run(conn, final_status=status)


@pytest.mark.parametrize("status", ["RUNNING", "pass", ""])
def test_bad_status_is_rejected(conn: sqlite3.Connection, status: str) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        add_run(conn, final_status=status)


@pytest.mark.parametrize("operator", ["resample", "policy", "context"])
def test_valid_operators_are_accepted(conn: sqlite3.Connection, operator: str) -> None:
    add_run(conn)
    add_experiment(conn, operator=operator)


@pytest.mark.parametrize("operator", ["do_resample", "do_action", "shapley"])
def test_bad_operator_is_rejected(conn: sqlite3.Connection, operator: str) -> None:
    add_run(conn)
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        add_experiment(conn, operator=operator)


def test_dropped_columns_are_gone(conn: sqlite3.Connection) -> None:
    cols = {r[1] for r in conn.execute("PRAGMA table_info(replay_experiments)")}
    assert "shapley_estimate" not in cols
    assert "root_cause_tag" not in cols


@pytest.mark.parametrize(
    "cols",
    [
        {"parent_run_id": "r1"},  # a replay needs its start step
        {"replay_from_step": 3},  # and a start step needs a parent
        {"parent_run_id": "r1", "replay_from_step": 0},
    ],
)
def test_replay_link_must_be_complete(conn: sqlite3.Connection, cols: dict[str, object]) -> None:
    add_run(conn, "r1")
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        add_run(conn, "child", **cols)


def test_replay_parent_must_exist(conn: sqlite3.Connection) -> None:
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        add_run(conn, "child", parent_run_id="nope", replay_from_step=1)


def test_step_index_is_unique_per_run_and_one_based(conn: sqlite3.Connection) -> None:
    add_run(conn)
    add_step(conn, "r1", 1)
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        add_step(conn, "r1", 1, step_id="other")
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        add_step(conn, "r1", 0)


def test_bad_operation_name_is_rejected(conn: sqlite3.Connection) -> None:
    add_run(conn)
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        add_step(conn, operation_name="think")


@pytest.mark.parametrize(
    "cols",
    [
        {"pass_count": 9},
        {"pass_count": -1},
        {"fidelity_replays": 8},  # without fidelity_passes
        {"fidelity_replays": 8, "fidelity_passes": 9},
        {"fidelity_replays": 8, "fidelity_passes": 2, "fidelity_p_value": 1.5},
    ],
)
def test_bad_triage_counts_are_rejected(conn: sqlite3.Connection, cols: dict[str, object]) -> None:
    add_run(conn)
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        add_triage(conn, **cols)


def test_triage_with_fidelity_is_accepted(conn: sqlite3.Connection) -> None:
    add_run(conn)
    add_triage(conn, fidelity_replays=8, fidelity_passes=1, fidelity_p_value=0.04)


def test_experiment_passes_cannot_exceed_rollouts(conn: sqlite3.Connection) -> None:
    add_run(conn)
    with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
        add_experiment(conn, rollout_count=2, pass_count=3)


def test_wal_retry_gives_up_on_other_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    class Broken:
        def execute(self, sql: str) -> sqlite3.Cursor:
            raise sqlite3.OperationalError("disk I/O error")

    with pytest.raises(sqlite3.OperationalError, match="disk I/O"):
        repository._enable_wal(Broken())  # type: ignore[arg-type]  # pyright: ignore[reportPrivateUsage]


def test_wal_retry_waits_out_a_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    class WalRow:
        def fetchone(self) -> tuple[str]:
            return ("wal",)

    class LockedTwice:
        calls = 0

        def execute(self, sql: str) -> WalRow:
            self.calls += 1
            if self.calls <= 2:
                raise sqlite3.OperationalError("database is locked")
            return WalRow()

    fake = LockedTwice()
    repository._enable_wal(fake)  # type: ignore[arg-type]  # pyright: ignore[reportPrivateUsage]
    assert fake.calls == 3


def test_wal_retry_stops_at_the_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    class AlwaysLocked:
        def execute(self, sql: str) -> sqlite3.Cursor:
            raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(repository, "BUSY_TIMEOUT_MS", 30)
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        repository._enable_wal(AlwaysLocked())  # type: ignore[arg-type]  # pyright: ignore[reportPrivateUsage]

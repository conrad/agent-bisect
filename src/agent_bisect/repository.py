"""The SQLite database: connection settings, schema and migrations.

All SQL in agent-bisect lives in this module.
"""

import json
import sqlite3
import time
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from agent_bisect.interfaces import OracleResult, Run, RunStatus, Step

BUSY_TIMEOUT_MS = 30_000

# Each migration is a list of statements, applied in one transaction. Never edit
# a migration once released; add a new one instead.
MIGRATIONS: tuple[tuple[str, ...], ...] = (
    # 1: the spec §3 schema, with the v1 changes from plan.md Step 2.
    (
        """
        CREATE TABLE runs (
            run_id              TEXT PRIMARY KEY,
            trace_id            TEXT NOT NULL UNIQUE,
            agent_version       TEXT NOT NULL,
            task_spec_hash      TEXT NOT NULL,
            initial_tree_sha    TEXT NOT NULL,
            final_status        TEXT NOT NULL CHECK (final_status IN
                                    ('PASS', 'FAIL', 'TIMEOUT', 'BUDGET_EXCEEDED', 'INTERRUPTED')),
            parent_run_id       TEXT REFERENCES runs(run_id) ON DELETE CASCADE,
            replay_from_step    INTEGER CHECK (replay_from_step IS NULL OR replay_from_step >= 1),
            oracle_exit_code    INTEGER,
            oracle_stderr       TEXT,
            failing_artifacts   TEXT,
            total_input_tokens  INTEGER NOT NULL DEFAULT 0,
            total_output_tokens INTEGER NOT NULL DEFAULT 0,
            created_at          TEXT NOT NULL DEFAULT (datetime('now')),
            CHECK ((parent_run_id IS NULL) = (replay_from_step IS NULL))
        )
        """,
        """
        CREATE TABLE steps (
            step_id              TEXT PRIMARY KEY,
            run_id               TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
            step_index           INTEGER NOT NULL CHECK (step_index >= 1),
            span_id              TEXT NOT NULL,
            operation_name       TEXT NOT NULL CHECK (operation_name IN
                                     ('chat', 'execute_tool', 'retrieval', 'plan')),
            model_name           TEXT,
            tool_name            TEXT,
            prompt_messages_hash TEXT NOT NULL,
            action_payload       TEXT NOT NULL,
            observation_payload  TEXT,
            post_state_sha       TEXT NOT NULL,
            input_tokens         INTEGER NOT NULL DEFAULT 0,
            output_tokens        INTEGER NOT NULL DEFAULT 0,
            latency_ms           INTEGER NOT NULL,
            UNIQUE (run_id, step_index)
        )
        """,
        """
        CREATE TABLE provenance_edges (
            edge_id           INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id            TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
            producer_step_idx INTEGER NOT NULL,
            consumer_step_idx INTEGER NOT NULL,
            resource_type     TEXT NOT NULL CHECK (resource_type IN
                                  ('FILE', 'DB_ROW', 'TOOL_CALL_ID', 'RETRIEVAL_DOC')),
            resource_key      TEXT NOT NULL,
            edge_type         TEXT NOT NULL CHECK (edge_type IN
                                  ('READ_AFTER_WRITE', 'OVERWRITE', 'INVALIDATE')),
            FOREIGN KEY (run_id, producer_step_idx)
                REFERENCES steps(run_id, step_index) ON DELETE CASCADE,
            FOREIGN KEY (run_id, consumer_step_idx)
                REFERENCES steps(run_id, step_index) ON DELETE CASCADE
        )
        """,
        """
        CREATE TABLE replay_experiments (
            experiment_id     TEXT PRIMARY KEY,
            source_run_id     TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
            intervened_step   INTEGER NOT NULL CHECK (intervened_step >= 1),
            operator          TEXT NOT NULL CHECK (operator IN ('resample', 'policy', 'context')),
            intervention_diff TEXT NOT NULL,
            rollout_count     INTEGER NOT NULL DEFAULT 1 CHECK (rollout_count >= 0),
            pass_count        INTEGER NOT NULL DEFAULT 0
                                  CHECK (pass_count >= 0 AND pass_count <= rollout_count),
            replay_tokens     INTEGER NOT NULL DEFAULT 0,
            created_at        TEXT NOT NULL DEFAULT (datetime('now'))
        )
        """,
        """
        CREATE TABLE triage_results (
            triage_id         TEXT PRIMARY KEY,
            run_id            TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
            rerun_count       INTEGER NOT NULL CHECK (rerun_count >= 0),
            pass_count        INTEGER NOT NULL
                                  CHECK (pass_count >= 0 AND pass_count <= rerun_count),
            fidelity_replays  INTEGER CHECK (fidelity_replays IS NULL OR fidelity_replays >= 0),
            fidelity_passes   INTEGER,
            fidelity_p_value  REAL CHECK (fidelity_p_value IS NULL
                                  OR (fidelity_p_value >= 0 AND fidelity_p_value <= 1)),
            replay_tokens     INTEGER NOT NULL DEFAULT 0,
            created_at        TEXT NOT NULL DEFAULT (datetime('now')),
            CHECK ((fidelity_replays IS NULL) = (fidelity_passes IS NULL)),
            CHECK (fidelity_passes IS NULL
                   OR (fidelity_passes >= 0 AND fidelity_passes <= fidelity_replays))
        )
        """,
        "CREATE INDEX idx_steps_run_idx ON steps(run_id, step_index)",
        "CREATE INDEX idx_prov_consumer ON provenance_edges(run_id, consumer_step_idx)",
        "CREATE INDEX idx_replay_run ON replay_experiments(source_run_id, intervened_step)",
        "CREATE INDEX idx_runs_parent ON runs(parent_run_id)",
        "CREATE INDEX idx_triage_run ON triage_results(run_id)",
    ),
)

SCHEMA_VERSION = len(MIGRATIONS)

# In the order `_run_from_row` reads them.
_RUN_COLUMNS = (
    "run_id, trace_id, agent_version, task_spec_hash, initial_tree_sha, final_status,"
    " created_at, parent_run_id, replay_from_step, oracle_exit_code, oracle_stderr,"
    " failing_artifacts, total_input_tokens, total_output_tokens"
)


class RunNotFoundError(LookupError):
    """No run has the requested id."""


def connect(path: Path | str) -> sqlite3.Connection:
    """Open the database with WAL, foreign keys and a busy timeout.

    The connection is in autocommit mode; group writes with explicit transactions.
    """
    conn = sqlite3.connect(path, autocommit=True, timeout=BUSY_TIMEOUT_MS / 1000)
    try:
        conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA foreign_keys = ON")
        _enable_wal(conn)
    except BaseException:
        # Such as a file that isn't a database.
        conn.close()
        raise
    return conn


def _enable_wal(conn: sqlite3.Connection) -> None:
    """Switch to WAL, retrying while another connection holds a lock.

    The mode persists in the file, so this only does work on a new database.
    Changing it needs an exclusive lock, and SQLite doesn't apply the busy
    timeout to that, so concurrent first connections must retry themselves.
    """
    deadline = time.monotonic() + BUSY_TIMEOUT_MS / 1000
    while True:
        try:
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            if mode == "wal":
                return
            conn.execute("PRAGMA journal_mode = WAL")
        except sqlite3.OperationalError as e:
            if "locked" not in str(e) or time.monotonic() >= deadline:
                raise
            time.sleep(0.01)


def schema_version(conn: sqlite3.Connection) -> int:
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_version'"
    ).fetchone()
    if exists is None:
        return 0
    row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
    return int(row[0] or 0)


@contextmanager
def transaction(conn: sqlite3.Connection) -> Generator[sqlite3.Connection]:
    """BEGIN IMMEDIATE ... COMMIT, rolling back on any exception."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def migrate(conn: sqlite3.Connection) -> int:
    """Apply any migrations the database doesn't have yet. Returns the new version.

    Each migration runs in its own transaction, so a failure leaves the database
    at the last complete version. Safe to call concurrently.
    """
    with transaction(conn):
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_version ("
            " version INTEGER PRIMARY KEY,"
            " applied_at TEXT NOT NULL DEFAULT (datetime('now')))"
        )
    while True:
        with transaction(conn):
            current = schema_version(conn)
            if current >= SCHEMA_VERSION:
                return current
            for statement in MIGRATIONS[current]:
                conn.execute(statement)
            conn.execute("INSERT INTO schema_version (version) VALUES (?)", (current + 1,))


def _encode_json(value: object) -> str:
    """Encode `value` as JSON, refusing anything that wouldn't read back equal.

    Keys keep their order, so a replayed payload matches the original.
    """
    text = json.dumps(value, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    if json.loads(text) != value:
        raise ValueError(f"value would not survive a JSON round trip: {value!r:.200}")
    return text


def save_run(conn: sqlite3.Connection, run: Run) -> None:
    """Insert a new run. An existing run id or trace id is an `IntegrityError`."""
    conn.execute(
        "INSERT INTO runs ("
        " run_id, trace_id, agent_version, task_spec_hash, initial_tree_sha, final_status,"
        " created_at, parent_run_id, replay_from_step, oracle_exit_code, oracle_stderr,"
        " failing_artifacts, total_input_tokens, total_output_tokens"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            run.run_id,
            run.trace_id,
            run.agent_version,
            run.task_spec_hash,
            run.initial_tree_sha,
            run.final_status,
            run.created_at,
            run.parent_run_id,
            run.replay_from_step,
            run.oracle_exit_code,
            run.oracle_stderr,
            _encode_json(list(run.failing_artifacts)),
            run.total_input_tokens,
            run.total_output_tokens,
        ),
    )


def get_run(conn: sqlite3.Connection, run_id: str) -> Run:
    row = conn.execute(f"SELECT {_RUN_COLUMNS} FROM runs WHERE run_id = ?", (run_id,)).fetchone()
    if row is None:
        raise RunNotFoundError(run_id)
    return _run_from_row(row)


def list_runs(conn: sqlite3.Connection, status: RunStatus | None = None) -> list[Run]:
    """Every run, or those with `status`, newest first."""
    where, parameters = ("", ()) if status is None else (" WHERE final_status = ?", (status,))
    rows = conn.execute(
        f"SELECT {_RUN_COLUMNS} FROM runs{where} ORDER BY created_at DESC, run_id DESC",
        parameters,
    ).fetchall()
    return [_run_from_row(row) for row in rows]


def _run_from_row(row: Sequence[Any]) -> Run:
    return Run(
        run_id=row[0],
        trace_id=row[1],
        agent_version=row[2],
        task_spec_hash=row[3],
        initial_tree_sha=row[4],
        final_status=row[5],
        created_at=row[6],
        parent_run_id=row[7],
        replay_from_step=row[8],
        oracle_exit_code=row[9],
        oracle_stderr=row[10],
        failing_artifacts=() if row[11] is None else tuple(json.loads(row[11])),
        total_input_tokens=row[12],
        total_output_tokens=row[13],
    )


def save_step(conn: sqlite3.Connection, step: Step) -> None:
    """Insert a new step of a saved run.

    A payload that JSON can't preserve raises `ValueError` or `TypeError`, and
    nothing is written.
    """
    action = _encode_json(step.action_payload)
    observation = (
        None if step.observation_payload is None else _encode_json(step.observation_payload)
    )
    conn.execute(
        "INSERT INTO steps ("
        " step_id, run_id, step_index, span_id, operation_name, prompt_messages_hash,"
        " action_payload, post_state_sha, latency_ms, model_name, tool_name,"
        " observation_payload, input_tokens, output_tokens"
        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            step.step_id,
            step.run_id,
            step.step_index,
            step.span_id,
            step.operation_name,
            step.prompt_messages_hash,
            action,
            step.post_state_sha,
            step.latency_ms,
            step.model_name,
            step.tool_name,
            observation,
            step.input_tokens,
            step.output_tokens,
        ),
    )


def record_step(conn: sqlite3.Connection, step: Step) -> None:
    """Save a step and add its tokens to the run totals, both or neither.

    A failure is raised as by `save_step`.
    """
    with transaction(conn):
        save_step(conn, step)
        conn.execute(
            "UPDATE runs SET total_input_tokens = total_input_tokens + ?,"
            " total_output_tokens = total_output_tokens + ? WHERE run_id = ?",
            (step.input_tokens, step.output_tokens, step.run_id),
        )


def set_final_status(conn: sqlite3.Connection, run_id: str, status: RunStatus) -> None:
    """Change a saved run's status."""
    cursor = conn.execute("UPDATE runs SET final_status = ? WHERE run_id = ?", (status, run_id))
    if cursor.rowcount == 0:
        raise RunNotFoundError(run_id)


def set_verdict(
    conn: sqlite3.Connection, run_id: str, status: RunStatus, oracle: OracleResult
) -> None:
    """Store what the oracle found, and the run's status, in one write."""
    cursor = conn.execute(
        "UPDATE runs SET final_status = ?, oracle_exit_code = ?, oracle_stderr = ?,"
        " failing_artifacts = ? WHERE run_id = ?",
        (
            status,
            oracle.exit_code,
            oracle.stderr,
            _encode_json(list(oracle.failing_artifacts)),
            run_id,
        ),
    )
    if cursor.rowcount == 0:
        raise RunNotFoundError(run_id)


def get_steps(conn: sqlite3.Connection, run_id: str) -> list[Step]:
    """The run's steps in `step_index` order; empty if it has none."""
    rows = conn.execute(
        "SELECT step_id, run_id, step_index, span_id, operation_name, prompt_messages_hash,"
        " action_payload, post_state_sha, latency_ms, model_name, tool_name,"
        " observation_payload, input_tokens, output_tokens"
        " FROM steps WHERE run_id = ? ORDER BY step_index",
        (run_id,),
    ).fetchall()
    return [
        Step(
            step_id=row[0],
            run_id=row[1],
            step_index=row[2],
            span_id=row[3],
            operation_name=row[4],
            prompt_messages_hash=row[5],
            action_payload=json.loads(row[6]),
            post_state_sha=row[7],
            latency_ms=row[8],
            model_name=row[9],
            tool_name=row[10],
            observation_payload=None if row[11] is None else json.loads(row[11]),
            input_tokens=row[12],
            output_tokens=row[13],
        )
        for row in rows
    ]

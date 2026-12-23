"""The SQLite database: connection settings, schema and migrations.

All SQL in agent-bisect lives in this module.
"""

import sqlite3
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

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


def connect(path: Path | str) -> sqlite3.Connection:
    """Open the database with WAL, foreign keys and a busy timeout.

    The connection is in autocommit mode; group writes with explicit transactions.
    """
    conn = sqlite3.connect(path, autocommit=True, timeout=BUSY_TIMEOUT_MS / 1000)
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA foreign_keys = ON")
    _enable_wal(conn)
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

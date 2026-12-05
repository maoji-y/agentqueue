"""A Postgres backend behind the same interface as `Store`.

Install it with `pip install agentqueue[postgres]` and pass a URL where a file path would go:
`agentqueue work --db postgresql://user@host/dbname`.

The SQL is the SQLite store's SQL. Two things differ:

- SQLite lets one writer in at a time. Postgres does not, so every read that decides a write
  takes a row lock. The queries mark those places with `/*for_update*/` and
  `/*skip_locked*/`. SQLite reads them as comments, and this module turns them into the clauses.
- Workers may run on different machines, so a process id says nothing about a worker. A job
  comes back only when its lease ends.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any

import psycopg

from agentqueue.store import Store

LOCKS = {"/*for_update*/": "FOR UPDATE", "/*skip_locked*/": "FOR UPDATE SKIP LOCKED"}
SCHEMA_LOCK = 0x6167656E74717565  # an arbitrary advisory lock number for schema creation
SCHEMA_VERSION = "1"  # raise this when SCHEMA changes, and add the ALTER statements

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS jobs (
        id BIGSERIAL PRIMARY KEY,
        idem_key TEXT NOT NULL UNIQUE,
        kind TEXT NOT NULL,
        payload TEXT NOT NULL,
        state TEXT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0,
        max_attempts INTEGER NOT NULL,
        run_after DOUBLE PRECISION NOT NULL DEFAULT 0,
        lease_token TEXT,
        lease_until DOUBLE PRECISION,
        owner_pid INTEGER,
        last_error TEXT,
        result TEXT,
        created_at DOUBLE PRECISION NOT NULL,
        updated_at DOUBLE PRECISION NOT NULL,
        finished_at DOUBLE PRECISION,
        priority INTEGER NOT NULL DEFAULT 0
    )""",
    "CREATE INDEX IF NOT EXISTS jobs_runnable ON jobs (state, priority DESC, run_after, id)",
    """CREATE TABLE IF NOT EXISTS steps (
        job_id BIGINT NOT NULL,
        name TEXT NOT NULL,
        result TEXT NOT NULL,
        call_ids TEXT NOT NULL DEFAULT '[]',
        created_at DOUBLE PRECISION NOT NULL,
        seq INTEGER,
        PRIMARY KEY (job_id, name)
    )""",
    """CREATE TABLE IF NOT EXISTS outbox (
        id BIGSERIAL PRIMARY KEY,
        job_id BIGINT NOT NULL,
        step_name TEXT NOT NULL,
        idx INTEGER NOT NULL,
        dedupe_key TEXT NOT NULL UNIQUE,
        target TEXT NOT NULL,
        payload TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'pending',
        attempts INTEGER NOT NULL DEFAULT 0,
        lease_until DOUBLE PRECISION NOT NULL DEFAULT 0,
        owner_pid INTEGER,
        last_error TEXT,
        created_at DOUBLE PRECISION NOT NULL,
        sent_at DOUBLE PRECISION
    )""",
    "CREATE INDEX IF NOT EXISTS outbox_pending ON outbox (state, lease_until, id)",
    "CREATE INDEX IF NOT EXISTS outbox_job ON outbox (job_id)",
    """CREATE TABLE IF NOT EXISTS dead_letters (
        job_id BIGINT PRIMARY KEY,
        state TEXT NOT NULL,
        error TEXT NOT NULL,
        attempts INTEGER NOT NULL,
        created_at DOUBLE PRECISION NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS calls (
        id BIGSERIAL PRIMARY KEY,
        provider TEXT NOT NULL,
        job_id BIGINT,
        step_name TEXT,
        reserved_at DOUBLE PRECISION NOT NULL,
        tokens INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'reserved',
        finished_at DOUBLE PRECISION,
        provider_tokens INTEGER
    )""",
    "CREATE INDEX IF NOT EXISTS calls_time ON calls (provider, reserved_at)",
    """CREATE TABLE IF NOT EXISTS buckets (
        provider TEXT NOT NULL,
        dim TEXT NOT NULL,
        level DOUBLE PRECISION NOT NULL,
        updated DOUBLE PRECISION NOT NULL,
        PRIMARY KEY (provider, dim)
    )""",
    """CREATE TABLE IF NOT EXISTS history (
        seq BIGSERIAL PRIMARY KEY,
        t DOUBLE PRECISION NOT NULL,
        event TEXT NOT NULL,
        job_id BIGINT,
        data TEXT NOT NULL
    )""",
    "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS providers (
        provider TEXT PRIMARY KEY,
        paused_until DOUBLE PRECISION NOT NULL DEFAULT 0,
        breaker TEXT NOT NULL DEFAULT 'closed',
        failures INTEGER NOT NULL DEFAULT 0,
        opened_at DOUBLE PRECISION NOT NULL DEFAULT 0
    )""",
)


def translate(sql: str) -> str:
    """The store's SQL in Postgres form: lock marks become clauses and `?` becomes `%s`."""
    for mark, clause in LOCKS.items():
        sql = sql.replace(mark, clause)
    return sql.replace("%", "%%").replace("?", "%s")


class Row:
    """A result row read by name or by position, like `sqlite3.Row`."""

    __slots__ = ("_names", "_values")

    def __init__(self, names: dict[str, int], values: Sequence[Any]):
        self._names, self._values = names, tuple(values)

    def __getitem__(self, key: str | int) -> Any:
        return self._values[self._names[key] if isinstance(key, str) else key]

    def __iter__(self) -> Iterator[Any]:
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)

    def keys(self) -> list[str]:
        return list(self._names)


def _row_factory(cursor: Any) -> Any:
    names = {c.name: i for i, c in enumerate(cursor.description or [])}
    return lambda values: Row(names, values)


class Connection:
    """The few parts of `sqlite3.Connection` the store uses, on a psycopg connection."""

    def __init__(self, url: str):
        # client_encoding: a SQL_ASCII database would hand TEXT back as bytes.
        self.raw: Any = psycopg.connect(
            url, autocommit=True, row_factory=_row_factory, client_encoding="utf8"
        )

    @property
    def in_transaction(self) -> bool:
        return bool(self.raw.info.transaction_status != psycopg.pq.TransactionStatus.IDLE)

    def execute(self, sql: str, parameters: Sequence[Any] = ()) -> Any:
        return self.raw.execute(translate(sql), tuple(parameters))

    def close(self) -> None:
        self.raw.close()


class PostgresStore(Store):
    backend = "postgres"
    BEGIN = "BEGIN"

    def new_connection(self) -> Any:
        return Connection(self.path)

    def _init_schema(self) -> None:
        # CREATE INDEX IF NOT EXISTS locks the table even when the index exists, so an open
        # would wait for writers and could deadlock with a prune. Skip it once it has run.
        if self.conn.execute("SELECT to_regclass('meta')").fetchone()[0] is not None:
            row = self.conn.execute("SELECT value FROM meta WHERE key = 'pg_schema'").fetchone()
            if row is not None and row[0] == SCHEMA_VERSION:
                return
        with self.tx() as c:
            # Two CREATE TABLE IF NOT EXISTS at the same moment can still collide in Postgres.
            c.execute("SELECT pg_advisory_xact_lock(?)", (SCHEMA_LOCK,))
            for statement in SCHEMA:
                c.execute(statement)
            c.execute(
                "INSERT INTO meta (key, value) VALUES ('pg_schema', ?) ON CONFLICT DO NOTHING",
                (SCHEMA_VERSION,),
            )

    def owner_alive(self, pid: int | None) -> bool:
        return pid is not None

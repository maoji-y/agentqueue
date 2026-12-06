"""The job store: one SQLite file in WAL mode, or a Postgres database (see `pg.py`).

Every write runs inside one transaction. In SQLite that is `BEGIN IMMEDIATE`, which lets one
writer in at a time, so two workers never claim the same job. The `/*for_update*/` and
`/*skip_locked*/` marks are comments to SQLite and row locks to Postgres.
A claim hands out a lease token. Every later write for that job checks the token first,
so a worker that lost its lease (it was presumed dead) cannot write over the new owner.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agentqueue.clock import Clock, RealClock
from agentqueue.states import TERMINAL, next_state

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    idem_key TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    state TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL,
    run_after REAL NOT NULL DEFAULT 0,
    lease_token TEXT,
    lease_until REAL,
    owner_pid INTEGER,
    last_error TEXT,
    result TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    finished_at REAL,
    priority INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS jobs_runnable ON jobs (state, run_after);
CREATE TABLE IF NOT EXISTS steps (
    job_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    result TEXT NOT NULL,
    call_ids TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL,
    seq INTEGER,
    PRIMARY KEY (job_id, name)
);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL,
    step_name TEXT NOT NULL,
    idx INTEGER NOT NULL,
    dedupe_key TEXT NOT NULL UNIQUE,
    target TEXT NOT NULL,
    payload TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    lease_until REAL NOT NULL DEFAULT 0,
    owner_pid INTEGER,
    last_error TEXT,
    created_at REAL NOT NULL,
    sent_at REAL
);
CREATE TABLE IF NOT EXISTS dead_letters (
    job_id INTEGER PRIMARY KEY,
    state TEXT NOT NULL,
    error TEXT NOT NULL,
    attempts INTEGER NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS calls (
    id INTEGER PRIMARY KEY,
    provider TEXT NOT NULL,
    job_id INTEGER,
    step_name TEXT,
    reserved_at REAL NOT NULL,
    tokens INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'reserved',
    finished_at REAL,
    provider_tokens INTEGER
);
CREATE INDEX IF NOT EXISTS calls_time ON calls (provider, reserved_at);
CREATE TABLE IF NOT EXISTS buckets (
    provider TEXT NOT NULL,
    dim TEXT NOT NULL,
    level REAL NOT NULL,
    updated REAL NOT NULL,
    PRIMARY KEY (provider, dim)
);
CREATE TABLE IF NOT EXISTS history (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    t REAL NOT NULL,
    event TEXT NOT NULL,
    job_id INTEGER,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS providers (
    provider TEXT PRIMARY KEY,
    paused_until REAL NOT NULL DEFAULT 0,
    breaker TEXT NOT NULL DEFAULT 'closed',
    failures INTEGER NOT NULL DEFAULT 0,
    opened_at REAL NOT NULL DEFAULT 0
);
"""


def result_hash(result: object) -> str:
    """A short, stable fingerprint of a step result, for the history."""
    return hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()[:16]


class IdempotencyConflict(ValueError):
    """The key exists already, with a different kind or payload."""


class LostLease(RuntimeError):
    """This worker no longer owns the job. Another worker took it over."""


@dataclass
class Job:
    id: int
    idem_key: str
    kind: str
    payload: object
    state: str
    attempts: int
    max_attempts: int
    lease_token: str


def connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), isolation_level=None, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    # Switching a new file to WAL can fail with "database is locked" when several processes
    # open it at the same moment, and that pragma does not wait on the busy timeout. Retry.
    for i in range(200):
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            break
        except sqlite3.OperationalError as e:
            if "locked" not in str(e) or i == 199:
                raise
            time.sleep(0.01 + 0.001 * i)
    # NORMAL in WAL mode survives a process crash (SIGKILL). It can lose the last commits on
    # power loss. FULL would also cover power loss at the cost of an fsync per commit.
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


# Columns a state move may set. Names go into the UPDATE text, so they are checked against this list.
_MOVE_COLUMNS = frozenset(
    {
        "attempts",
        "last_error",
        "result",
        "run_after",
        "lease_token",
        "lease_until",
        "owner_pid",
        "finished_at",
    }
)


def plain_text(text: str) -> str:
    """Error text from outside, made safe to store.

    Postgres rejects a NUL byte in TEXT, and neither database takes a lone surrogate.
    """
    text = text.replace("\x00", "\\0")
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


class Store:
    backend = "sqlite"
    BEGIN = "BEGIN IMMEDIATE"  # take the write lock up front

    def __init__(self, path: str | Path, clock: Clock | None = None):
        self.path = str(path)
        self.clock = clock or RealClock()
        self.conn: Any = self.new_connection()
        self._init_schema()
        # A random id for this store, made once. It prefixes every dedupe key, so a second
        # store (a reset database, another queue) never reuses a key a receiver has seen.
        with self.tx() as c:
            c.execute(
                "INSERT INTO meta VALUES ('store_id', ?) ON CONFLICT DO NOTHING",
                (secrets.token_hex(8),),
            )
            self.store_id = c.execute("SELECT value FROM meta WHERE key = 'store_id'").fetchone()[0]

    def new_connection(self) -> Any:
        """One more connection to the same database, for a thread of its own."""
        return connect(self.path)

    def owner_alive(self, pid: int | None) -> bool:
        """Is the worker that holds a lease still running? All workers of a file share a host."""
        return pid_alive(pid)

    def _init_schema(self) -> None:
        self.conn.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        """Bring an older file up to date: jobs.priority, calls.provider_tokens and steps.seq."""
        if not self._missing_columns():
            return
        # Look again under the write lock: another process may have upgraded the file since.
        with self.tx() as c:
            missing = self._missing_columns()
            if ("jobs", "priority") in missing:
                c.execute("ALTER TABLE jobs ADD COLUMN priority INTEGER NOT NULL DEFAULT 0")
            if ("calls", "provider_tokens") in missing:
                c.execute("ALTER TABLE calls ADD COLUMN provider_tokens INTEGER")
            if ("steps", "seq") in missing:
                # Number the old steps by creation time.
                c.execute("ALTER TABLE steps ADD COLUMN seq INTEGER")
                c.execute(
                    "UPDATE steps SET seq = (SELECT COUNT(*) FROM steps s WHERE"
                    " s.job_id = steps.job_id AND (s.created_at < steps.created_at OR"
                    " (s.created_at = steps.created_at AND s.rowid < steps.rowid)))"
                )

    def _missing_columns(self) -> set[tuple[str, str]]:
        wanted = (("jobs", "priority"), ("calls", "provider_tokens"), ("steps", "seq"))
        return {
            (table, column)
            for table, column in wanted
            if column not in {r["name"] for r in self.conn.execute(f"PRAGMA table_info({table})")}
        }

    def close(self) -> None:
        self.conn.close()

    @contextmanager
    def tx(self, conn: Any = None) -> Iterator[Any]:
        """One write transaction, on this store's connection unless another one is given."""
        c = self.conn if conn is None else conn
        c.execute(self.BEGIN)
        try:
            yield c
            c.execute("COMMIT")
        except BaseException:
            if c.in_transaction:
                c.execute("ROLLBACK")
            raise

    def log(self, c: Any, event: str, job_id: int | None = None, **data: Any) -> None:
        """Append one row to the history. Call it inside the transaction it describes, so the
        row and the state change commit together or not at all."""
        c.execute(
            "INSERT INTO history (t, event, job_id, data) VALUES (?, ?, ?, ?)",
            (self.clock.now(), event, job_id, json.dumps(data, sort_keys=True)),
        )

    def log_replay(self, job_id: int, name: str, result: object) -> None:
        with self.tx() as c:
            self.log(c, "step_replay", job_id, name=name, hash=result_hash(result))

    # ---- submit -------------------------------------------------------------------------
    def submit(
        self, kind: str, payload: object, key: str, max_attempts: int = 8, priority: int = 0
    ) -> tuple[int, bool]:
        """Create a job, or return the job that already has this idempotency key.

        Returns (job_id, created). The same key with a different kind or payload raises
        IdempotencyConflict, because silently returning the old job would hide a bug.
        A higher priority is claimed first. It is scheduling and not input, so the same key with
        another priority is not a conflict and the job keeps its first priority.
        """
        body = json.dumps(payload, sort_keys=True)
        with self.tx() as c:
            now = self.clock.now()
            row = None
            # Twice only on Postgres, when a prune deletes the job with this key between the
            # insert that found it and the read.
            while row is None:
                new = c.execute(
                    "INSERT INTO jobs (idem_key, kind, payload, state, max_attempts,"
                    " created_at, updated_at, priority) VALUES (?, ?, ?, 'queued', ?, ?, ?, ?)"
                    " ON CONFLICT (idem_key) DO NOTHING RETURNING id",
                    (key, kind, body, max_attempts, now, now, priority),
                ).fetchall()
                row = c.execute(
                    "SELECT id, kind, payload FROM jobs WHERE idem_key = ?", (key,)
                ).fetchone()
            created = bool(new)
            if created:
                self.log(c, "submit", row["id"], key=key, kind=kind)
        if not created and (row["kind"] != kind or row["payload"] != body):
            raise IdempotencyConflict(f"key {key!r} belongs to job {row['id']} with other input")
        return row["id"], created

    # ---- claim and recovery -------------------------------------------------------------
    def _move(self, c: Any, job_id: int, state: str, event: str, **fields: Any) -> str:
        new = next_state(state, event)
        sets = ["state = ?", "updated_at = ?"]
        args: list[Any] = [new, self.clock.now()]
        for k, v in fields.items():
            if k not in _MOVE_COLUMNS:
                raise ValueError(f"cannot set column {k!r} in a state move")
            sets.append(f"{k} = ?")
            args.append(v)
        if new in TERMINAL:
            sets.append("finished_at = ?")
            args.append(self.clock.now())
        if new != "running":
            sets += ["lease_token = NULL", "lease_until = NULL", "owner_pid = NULL"]
        # Column names were checked against _MOVE_COLUMNS above; values are bound.
        sql = f"UPDATE jobs SET {', '.join(sets)} WHERE id = ?"  # noqa: S608
        c.execute(sql, (*args, job_id))
        extra = {k: fields[k] for k in ("attempts", "lease_until", "owner_pid") if k in fields}
        self.log(c, "move", job_id, **{"from": state, "to": new, "ev": event}, **extra)
        if new in ("dead", "failed"):
            c.execute(
                "INSERT INTO dead_letters (job_id, state, error, attempts, created_at)"
                " VALUES (?, ?, ?, ?, ?) ON CONFLICT (job_id) DO UPDATE SET"
                " state = excluded.state, error = excluded.error,"
                " attempts = excluded.attempts, created_at = excluded.created_at",
                (
                    job_id,
                    new,
                    fields.get("last_error") or "unknown",
                    fields.get("attempts", 0),
                    self.clock.now(),
                ),
            )
        return new

    def _held(self, row: Any, now: float) -> bool:
        """True while the lease runs and its worker is still there."""
        lease = row["lease_until"]
        return lease is not None and lease > now and self.owner_alive(row["owner_pid"])

    def recover_stale(self, c: Any) -> int:
        """Return running jobs whose worker died to the queue, or to dead if out of attempts."""
        now = self.clock.now()
        rows = c.execute(
            "SELECT id, attempts, max_attempts, lease_until, owner_pid FROM jobs"
            " WHERE state = 'running'"
        ).fetchall()
        moved = 0
        for seen in rows:
            if self._held(seen, now):
                continue
            # Lock the row and look again: its worker may have renewed or finished it, or
            # another claim may be recovering it right now.
            r = c.execute(
                "SELECT id, attempts, max_attempts, lease_until, owner_pid FROM jobs"
                " WHERE id = ? AND state = 'running' /*skip_locked*/",
                (seen["id"],),
            ).fetchone()
            if r is None or self._held(r, now):
                continue
            if r["attempts"] >= r["max_attempts"]:
                self._move(
                    c,
                    r["id"],
                    "running",
                    "recover_exhaust",
                    last_error="worker died and no attempts are left",
                    attempts=r["attempts"],
                )
            else:
                self._move(c, r["id"], "running", "recover", run_after=now)
            moved += 1
        return moved

    def claim(self, lease_s: float = 30.0) -> Job | None:
        with self.tx() as c:
            # Read the time under the write lock: waiting for the lock must not shorten the lease.
            now = self.clock.now()
            self.recover_stale(c)
            row = c.execute(
                "SELECT * FROM jobs WHERE state = 'queued' OR (state = 'waiting' AND run_after <= ?)"
                " ORDER BY priority DESC, run_after, id LIMIT 1 /*skip_locked*/",
                (now,),
            ).fetchone()
            if row is None:
                return None
            token = secrets.token_hex(8)
            self._move(
                c,
                row["id"],
                row["state"],
                "claim",
                attempts=row["attempts"] + 1,
                lease_token=token,
                lease_until=now + lease_s,
                owner_pid=os.getpid(),
            )
        return Job(
            row["id"],
            row["idem_key"],
            row["kind"],
            json.loads(row["payload"]),
            "running",
            row["attempts"] + 1,
            row["max_attempts"],
            token,
        )

    def _check_lease(self, c: Any, job_id: int, token: str) -> Any:
        row = c.execute(
            "SELECT state, lease_token, attempts FROM jobs WHERE id = ? /*for_update*/", (job_id,)
        ).fetchone()
        if row is None or row["state"] != "running" or row["lease_token"] != token:
            raise LostLease(f"job {job_id} is no longer owned by this worker")
        return row

    def renew(self, job_id: int, token: str, lease_s: float = 30.0) -> None:
        with self.tx() as c:
            self._check_lease(c, job_id, token)
            c.execute(
                "UPDATE jobs SET lease_until = ? WHERE id = ?", (self.clock.now() + lease_s, job_id)
            )

    # ---- steps --------------------------------------------------------------------------
    def load_steps(self, job_id: int) -> dict[str, object]:
        rows = self.conn.execute(
            "SELECT name, result FROM steps WHERE job_id = ?", (job_id,)
        ).fetchall()
        return {r["name"]: json.loads(r["result"]) for r in rows}

    def step_names(self, job_id: int) -> list[str]:
        """Finished step names in the order they ran."""
        rows = self.conn.execute(
            "SELECT name FROM steps WHERE job_id = ? ORDER BY seq", (job_id,)
        ).fetchall()
        return [r["name"] for r in rows]

    def step_positions(self, job_id: int) -> dict[int, str]:
        """Finished step names by the position of the ctx.step call that saved them."""
        rows = self.conn.execute("SELECT seq, name FROM steps WHERE job_id = ?", (job_id,))
        return {r["seq"]: r["name"] for r in rows.fetchall()}

    def commit_step(
        self,
        job_id: int,
        token: str,
        name: str,
        result: object,
        call_ids: list[int],
        outbox: list[tuple[str, object]],
        lease_s: float = 30.0,
        position: int | None = None,
    ) -> None:
        """Save a step result and its outbox entries in one transaction. Renews the lease.

        `position` is the number of the ctx.step call. Without it the step goes after the
        ones already saved.
        """
        with self.tx() as c:
            self._check_lease(c, job_id, token)
            now = self.clock.now()
            c.execute("UPDATE jobs SET lease_until = ? WHERE id = ?", (now + lease_s, job_id))
            seq = position
            if seq is None:
                count = c.execute("SELECT COUNT(*) FROM steps WHERE job_id = ?", (job_id,))
                seq = count.fetchone()[0]
            c.execute(
                "INSERT INTO steps (job_id, name, result, call_ids, created_at, seq)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (job_id, name, json.dumps(result), json.dumps(call_ids), now, seq),
            )
            self.log(
                c,
                "step_commit",
                job_id,
                name=name,
                seq=seq,
                hash=result_hash(result),
                calls=call_ids,
                emits=len(outbox),
            )
            for idx, (target, body) in enumerate(outbox):
                c.execute(
                    "INSERT INTO outbox (job_id, step_name, idx, dedupe_key, target, payload,"
                    " created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        job_id,
                        name,
                        idx,
                        f"{self.store_id}:{job_id}:{name}:{idx}",
                        target,
                        json.dumps(body),
                        now,
                    ),
                )

    # ---- finishing ----------------------------------------------------------------------
    def finish(
        self,
        job_id: int,
        token: str,
        event: str,
        result: object = None,
        error: str | None = None,
        run_after: float | None = None,
    ) -> str:
        with self.tx() as c:
            row = self._check_lease(c, job_id, token)
            fields: dict[str, Any] = {"attempts": row["attempts"]}
            if result is not None:
                fields["result"] = json.dumps(result)
            if error is not None:
                fields["last_error"] = plain_text(error)
            if run_after is not None:
                fields["run_after"] = run_after
            if event == "rate_wait":
                # Waiting for budget is not a failed attempt.
                fields["attempts"] = row["attempts"] - 1
            if event == "succeed":
                c.execute("DELETE FROM dead_letters WHERE job_id = ?", (job_id,))
            return self._move(c, job_id, "running", event, **fields)

    def requeue(self, job_id: int) -> bool:
        """Move a failed or dead job back to the queue with fresh attempts.

        Finished steps stay in the store, so the job resumes after its last finished step.
        """
        with self.tx() as c:
            row = c.execute(
                "SELECT state FROM jobs WHERE id = ? /*for_update*/", (job_id,)
            ).fetchone()
            if row is None or row["state"] not in ("failed", "dead"):
                return False
            self._move(
                c, job_id, row["state"], "requeue", attempts=0, run_after=0, finished_at=None
            )
            c.execute("DELETE FROM dead_letters WHERE job_id = ?", (job_id,))
        return True

    def requeue_outbox(self) -> int:
        """Move every dead outbox entry back to pending. Returns how many moved."""
        with self.tx() as c:
            moved = c.execute(
                "UPDATE outbox SET state = 'pending', attempts = 0, lease_until = 0,"
                " owner_pid = NULL WHERE state = 'dead'"
            ).rowcount
            return int(moved)

    # ---- prune --------------------------------------------------------------------------
    def prune(self, older_than_s: float) -> int:
        """Delete succeeded jobs that finished more than `older_than_s` seconds ago, with their
        steps and their sent outbox rows. Returns how many jobs went.

        This is a plain delete, not a state change: a succeeded job has no next state. The
        history table, the call log and dead letters stay. Two jobs are never removed:
        one with a side effect that is not sent yet, and the one with the highest id, because
        SQLite would give that id (and so its dedupe keys) to the next job.
        A pruned idempotency key is forgotten: submitting it again creates a new job.
        """
        cutoff = self.clock.now() - older_than_s
        with self.tx() as c:
            ids = [
                r["id"]
                for r in c.execute(
                    "SELECT id FROM jobs j WHERE state = 'succeeded' AND finished_at < ?"
                    " AND id < (SELECT MAX(id) FROM jobs) AND NOT EXISTS"
                    " (SELECT 1 FROM outbox o WHERE o.job_id = j.id AND o.state != 'sent')"
                    " ORDER BY id /*skip_locked*/",
                    (cutoff,),
                ).fetchall()
            ]
            for job_id in ids:
                c.execute("DELETE FROM steps WHERE job_id = ?", (job_id,))
                c.execute("DELETE FROM outbox WHERE job_id = ?", (job_id,))
                c.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
                self.log(c, "prune", job_id)
        return len(ids)

    # ---- reads --------------------------------------------------------------------------
    def job(self, job_id: int) -> Any:
        return self.conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()

    def counts(self) -> dict[str, int]:
        rows = self.conn.execute("SELECT state, COUNT(*) n FROM jobs GROUP BY state").fetchall()
        return {r["state"]: r["n"] for r in rows}

    def dead_letters(self) -> list[Any]:
        rows: list[Any] = self.conn.execute(
            "SELECT d.*, j.kind, j.idem_key FROM dead_letters d JOIN jobs j ON j.id = d.job_id"
            " ORDER BY d.created_at"
        ).fetchall()
        return rows

    def all_terminal(self) -> bool:
        n = self.conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE state NOT IN ('succeeded', 'failed', 'dead')"
        ).fetchone()[0]
        return bool(n == 0)


def open_store(target: str | Path, clock: Clock | None = None) -> Store:
    """A `postgresql://` URL opens the Postgres backend. Anything else is a SQLite file."""
    if str(target).startswith(("postgres://", "postgresql://")):
        try:
            from agentqueue.pg import PostgresStore
        except ImportError as e:  # pragma: no cover - depends on how it was installed
            raise RuntimeError("Postgres needs: pip install 'agentqueue[postgres]'") from e
        return PostgresStore(target, clock)
    return Store(target, clock)

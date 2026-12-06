"""Regression tests for the defects the v0.2.0 release review found."""

import sqlite3
import sys

import pytest
from test_adversarial import KillAt, Killed, drain_outbox, drive, run

from agentqueue import cli, receiver, record, worker
from agentqueue.clock import FakeClock
from agentqueue.store import Store


@pytest.mark.parametrize("handler", [ValueError, Exception], ids=["narrow", "broad"])
def test_a_failed_step_that_succeeds_on_replay_sends_nothing(tmp_path, monkeypatch, handler):
    """Effects once. The first run falls back to the SMS. On replay the email step works, and it
    must not add a second message."""
    st = Store(tmp_path / "q.sqlite", FakeClock())
    rcv = receiver.SqliteReceiver(tmp_path / "r.sqlite")
    target = f"sqlite:{rcv.path}"
    tries = []

    def notify(ctx, payload):
        def email():
            tries.append(1)
            if len(tries) == 1:
                raise ValueError("mail server away")
            ctx.emit(target, {"by": "email"})
            return "email"

        def sms():
            ctx.emit(target, {"by": "sms"})
            return "sms"

        try:
            return ctx.step("email", email)
        except handler:
            return ctx.step("sms", sms)

    monkeypatch.setitem(worker.REGISTRY, "notify", notify)
    jid, _ = st.submit("notify", {}, "k")
    with pytest.raises(Killed):
        run(st, crash=KillAt("before_finish"))
    job = drive(st, jid)
    drain_outbox(st)
    assert len(tries) == 2
    assert rcv.stats() == {"effects": 1, "deliveries": 1}
    # A handler that catches everything also catches the mismatch and keeps the first path.
    assert job["state"] == ("succeeded" if handler is Exception else "failed")


def test_a_job_module_in_the_current_folder_loads(tmp_path, monkeypatch):
    """The console script does not put the current folder on sys.path by itself."""
    (tmp_path / "jobs_in_cwd.py").write_text(
        "from agentqueue.worker import job\n@job('from_cwd')\ndef f(ctx, payload):\n    return 1\n"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p not in ("", str(tmp_path))])
    monkeypatch.setattr(worker, "REGISTRY", dict(worker.REGISTRY))
    monkeypatch.delitem(sys.modules, "jobs_in_cwd", raising=False)
    cli._load_jobs("jobs_in_cwd")
    assert "from_cwd" in worker.REGISTRY


def test_two_processes_can_upgrade_an_old_database_at_once(tmp_path, monkeypatch):
    """Another process migrates between our look at the columns and our write lock."""
    db = tmp_path / "old.sqlite"
    Store(db).close()
    c = sqlite3.connect(db)
    c.executescript(
        "DROP INDEX IF EXISTS jobs_claim; ALTER TABLE calls DROP COLUMN provider_tokens;"
        " ALTER TABLE steps DROP COLUMN seq;"
    )
    c.close()
    real = Store._migrate
    other = []

    def raced(self):
        def trace(sql):
            if sql.startswith("BEGIN IMMEDIATE") and not other:
                other.append("running")
                monkeypatch.setattr(Store, "_migrate", real)
                Store(db).close()
                other.append("done")

        self.conn.set_trace_callback(trace)
        real(self)

    monkeypatch.setattr(Store, "_migrate", raced)
    st = Store(db)
    assert other == ["running", "done"]
    cols = {r["name"] for r in st.conn.execute("PRAGMA table_info(steps)")}
    assert "seq" in cols


def test_replay_counts_two_effects_for_one_job_under_different_keys():
    receipts = [
        {"job": 1, "key": "a", "applied": True},
        {"job": 1, "key": "b", "applied": True},
        {"job": 2, "key": "c", "applied": True},
        {"job": 2, "key": "c", "applied": False},
    ]
    assert record.count_effects(receipts) == (1, 2)

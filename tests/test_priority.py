"""A small urgent job must be able to pass a long batch."""

from helpers import make_store

from agentqueue import cli
from agentqueue.store import Store, connect


def test_the_highest_priority_is_claimed_first_then_the_oldest(tmp_path):
    st = make_store(tmp_path)
    low, _ = st.submit("k", {}, "low")
    first_high, _ = st.submit("k", {}, "high-1", priority=5)
    second_high, _ = st.submit("k", {}, "high-2", priority=5)
    negative, _ = st.submit("k", {}, "later", priority=-1)
    claimed = [st.claim().id for _ in range(4)]
    assert claimed == [first_high, second_high, low, negative]


def test_a_waiting_job_that_is_not_due_does_not_block_a_lower_priority(tmp_path):
    st = make_store(tmp_path)
    high, _ = st.submit("k", {}, "high", priority=9)
    low, _ = st.submit("k", {}, "low")
    job = st.claim()
    st.finish(job.id, job.lease_token, "retry", error="x", run_after=st.clock.now() + 100)
    assert job.id == high and st.claim().id == low
    st.clock.advance(101)
    assert st.claim().id == high


def test_the_same_key_with_another_priority_is_not_a_conflict(tmp_path):
    """Priority is scheduling, not job input. The first submit keeps its priority."""
    st = make_store(tmp_path)
    jid, _ = st.submit("k", {}, "x", priority=3)
    assert st.submit("k", {}, "x", priority=7) == (jid, False)
    assert st.job(jid)["priority"] == 3


def test_a_file_without_the_column_is_migrated(tmp_path):
    db = tmp_path / "old.sqlite"
    c = connect(db)
    c.executescript(
        "CREATE TABLE jobs (id INTEGER PRIMARY KEY, idem_key TEXT NOT NULL UNIQUE, kind TEXT NOT NULL,"
        " payload TEXT NOT NULL, state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,"
        " max_attempts INTEGER NOT NULL, run_after REAL NOT NULL DEFAULT 0, lease_token TEXT,"
        " lease_until REAL, owner_pid INTEGER, last_error TEXT, result TEXT,"
        " created_at REAL NOT NULL, updated_at REAL NOT NULL, finished_at REAL);"
        "INSERT INTO jobs (idem_key, kind, payload, state, max_attempts, created_at, updated_at)"
        " VALUES ('old', 'k', '{}', 'queued', 3, 1.0, 1.0);"
    )
    c.close()
    st = Store(db)
    assert st.job(1)["priority"] == 0
    new, _ = st.submit("k", {}, "new", priority=1)
    assert st.claim().id == new


def test_cli_submit_takes_a_priority(tmp_path, capsys):
    db = str(tmp_path / "q.sqlite")
    assert cli.main(["submit", "--db", db, "--kind", "k", "--key", "a", "--priority", "4"]) == 0
    assert Store(db).job(1)["priority"] == 4

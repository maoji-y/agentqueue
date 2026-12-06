"""A job whose code changes its step order must fail with a clear error on replay."""

from helpers import make_store, rng

from agentqueue import worker
from agentqueue.store import connect

ORDER = {"names": ["a", "b", "c"], "stop_after": 2}


@worker.job("t_order")
def ordered(ctx, payload):
    out = []
    for i, n in enumerate(ORDER["names"]):
        out.append(ctx.step(n, lambda n=n: n.upper()))
        if ORDER["stop_after"] == i + 1:
            raise RuntimeError("stop here")
    return out


def test_reordered_steps_fail_the_job_with_a_clear_error(tmp_path):
    """Broken case: replay hands step b's saved result to a step that now sits in a's place."""
    ORDER.update(names=["a", "b", "c"], stop_after=2)
    st = make_store(tmp_path)
    jid, _ = st.submit("t_order", {}, "k")
    worker.run_once(st, {}, rng())
    assert st.job(jid)["state"] == "waiting"  # crashed after a and b
    ORDER.update(names=["b", "a", "c"], stop_after=0)  # the code changed its step order
    st.clock.advance(120)
    worker.run_once(st, {}, rng())
    row = st.job(jid)
    assert row["state"] == "failed"
    assert "step order changed" in row["last_error"]
    assert "'b'" in row["last_error"] and "'a'" in row["last_error"]


def test_same_order_still_replays(tmp_path):
    ORDER.update(names=["a", "b", "c"], stop_after=2)
    st = make_store(tmp_path)
    jid, _ = st.submit("t_order", {}, "k")
    worker.run_once(st, {}, rng())
    ORDER.update(stop_after=0)
    st.clock.advance(120)
    worker.run_once(st, {}, rng())
    assert st.job(jid)["state"] == "succeeded"


def test_a_removed_first_step_fails_too(tmp_path):
    ORDER.update(names=["a", "b", "c"], stop_after=2)
    st = make_store(tmp_path)
    jid, _ = st.submit("t_order", {}, "k")
    worker.run_once(st, {}, rng())
    ORDER.update(names=["b", "c"], stop_after=0)
    st.clock.advance(120)
    worker.run_once(st, {}, rng())
    assert st.job(jid)["state"] == "failed"


def test_old_database_without_seq_is_migrated(tmp_path):
    """A v0.1 file has no seq column. Opening it adds the column and keeps the order."""
    db = tmp_path / "old.sqlite"
    c = connect(db)
    c.executescript(
        "CREATE TABLE steps (job_id INTEGER NOT NULL, name TEXT NOT NULL, result TEXT NOT NULL,"
        " call_ids TEXT NOT NULL DEFAULT '[]', created_at REAL NOT NULL, PRIMARY KEY (job_id, name));"
        "INSERT INTO steps VALUES (1, 'b', '2', '[]', 20.0);"
        "INSERT INTO steps VALUES (1, 'a', '1', '[]', 10.0);"
    )
    c.close()
    from agentqueue.store import Store

    st = Store(db)
    rows = st.conn.execute("SELECT name, seq FROM steps WHERE job_id = 1 ORDER BY seq").fetchall()
    assert [(r["name"], r["seq"]) for r in rows] == [("a", 0), ("b", 1)]

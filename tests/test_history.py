"""The runner writes a raw, append-only history in the same transaction as each state change."""

import json

from helpers import limits, make_store, rng

import agentqueue.examples  # noqa: F401
from agentqueue import outbox, worker
from agentqueue.fakeprovider import FakeProvider


def events(st):
    rows = st.conn.execute("SELECT event, job_id, data FROM history ORDER BY seq").fetchall()
    return [(r["event"], r["job_id"], json.loads(r["data"])) for r in rows]


def test_history_records_the_whole_life_of_a_job(tmp_path):
    with FakeProvider() as fp:
        st = make_store(tmp_path)
        jid, _ = st.submit(
            "send_email", {"topic": "x", "to": "a@b", "target": f"sqlite:{tmp_path}/r"}, "k"
        )
        worker.run_once(st, limits(url=fp.url), rng())
        outbox.dispatch_once(st, rng())
    ev = events(st)
    names = [e[0] for e in ev]
    assert names[0] == "submit"
    assert names.count("step_commit") == 2
    assert "call" in names and "call_end" in names
    assert "send_attempt" in names and "sent" in names
    moves = [(e[2]["from"], e[2]["to"]) for e in ev if e[0] == "move"]
    assert moves == [("queued", "running"), ("running", "succeeded")]
    commit = next(e for e in ev if e[0] == "step_commit")
    assert commit[2]["name"] == "draft" and commit[2]["seq"] == 0 and len(commit[2]["hash"]) == 16


def test_replay_is_logged_with_the_same_hash(tmp_path):
    """Broken case: a replayed step hands back a different result and nobody can tell."""
    with FakeProvider() as fp:
        st = make_store(tmp_path)
        st.submit("classify", {"ticket": "t"}, "k")
        # Crash after the first step by letting the second one raise once.
        worker.run_once(st, limits(url=fp.url), rng(), crash=worker.Crasher(None))
    ev = events(st)
    first = {e[2]["name"]: e[2]["hash"] for e in ev if e[0] == "step_commit"}
    with st.tx() as c:  # put the job back as if the worker had died before finishing
        c.execute("UPDATE jobs SET state = 'queued', lease_token = NULL WHERE id = 1")
    with FakeProvider() as fp:
        worker.run_once(st, limits(url=fp.url), rng())
    replays = {e[2]["name"]: e[2]["hash"] for e in events(st) if e[0] == "step_replay"}
    assert replays == first and len(replays) == 2


def test_history_rows_roll_back_with_the_transaction(tmp_path):
    st = make_store(tmp_path)
    before = len(events(st))
    try:
        with st.tx() as c:
            st.log(c, "probe", 1, x=1)
            raise RuntimeError("abort")
    except RuntimeError:
        pass
    assert len(events(st)) == before

"""`prune` deletes old finished jobs and must never break the delivery guarantee."""

import pytest
from helpers import make_store, rng

from agentqueue import cli, outbox, receiver, worker
from agentqueue.store import Store

DAY = 86_400.0


@worker.job("t_prune")
def prune_job(ctx, payload):
    def notify():
        ctx.emit(payload["target"], {"n": payload["n"]})
        return "queued"

    return ctx.step("notify", notify)


def finished_job(st, tmp_path, n, deliver=True):
    jid, _ = st.submit("t_prune", {"n": n, "target": f"sqlite:{tmp_path / 'effects.db'}"}, f"k{n}")
    worker.run_once(st, {}, rng())
    if deliver:
        assert outbox.dispatch_once(st, rng())
    return jid


COUNT = {
    "steps": "SELECT COUNT(*) FROM steps WHERE job_id = ?",
    "outbox": "SELECT COUNT(*) FROM outbox WHERE job_id = ?",
    "history": "SELECT COUNT(*) FROM history WHERE job_id = ?",
}


def rows(st, table, job_id):
    return st.conn.execute(COUNT[table], (job_id,)).fetchone()[0]


def test_an_old_succeeded_job_goes_with_its_steps_and_sent_outbox_rows(tmp_path):
    st = make_store(tmp_path)
    old = finished_job(st, tmp_path, 1)
    st.clock.advance(31 * DAY)
    recent = finished_job(st, tmp_path, 2)
    finished_job(st, tmp_path, 3)  # keeps the newest id out of the way
    assert st.prune(30 * DAY) == 1
    assert st.job(old) is None and rows(st, "steps", old) == 0 and rows(st, "outbox", old) == 0
    assert st.job(recent) is not None and rows(st, "steps", recent) == 1
    assert rows(st, "history", old) > 0, "the history is the audit log and stays"
    last = st.conn.execute(
        "SELECT event FROM history WHERE job_id = ? ORDER BY seq DESC LIMIT 1", (old,)
    ).fetchone()[0]
    assert last == "prune"


def test_running_queued_failed_and_dead_jobs_are_never_removed(tmp_path):
    st = make_store(tmp_path)
    for name in ("failed", "dead", "running", "queued", "newest"):
        st.submit("k", {}, name)
    for event in ("fail", "exhaust"):
        j = st.claim()
        st.finish(j.id, j.lease_token, event, error="boom")
    st.claim(lease_s=10 * DAY)
    st.clock.advance(5 * DAY)
    assert st.prune(1.0) == 0
    assert st.counts() == {"failed": 1, "dead": 1, "running": 1, "queued": 2}
    assert len(st.dead_letters()) == 2


@pytest.mark.parametrize("state", ["pending", "dead"])
def test_a_job_with_an_unsent_side_effect_is_kept(tmp_path, state):
    """Broken case: prune drops the outbox row of a succeeded job and the email is never sent."""
    st = make_store(tmp_path)
    jid = finished_job(st, tmp_path, 1, deliver=False)
    st.conn.execute("UPDATE outbox SET state = ? WHERE job_id = ?", (state, jid))
    finished_job(st, tmp_path, 2, deliver=False)  # a newer id, so the id rule does not apply
    st.clock.advance(31 * DAY)
    st.prune(30 * DAY)
    assert st.job(jid) is not None and rows(st, "outbox", jid) == 1


def test_a_job_id_is_never_used_again_after_prune(tmp_path):
    """Broken case: SQLite hands out max(id)+1. If prune deletes the newest job, the next job
    gets the same id, so the same dedupe key, and the receiver drops its effect as a repeat."""
    st = make_store(tmp_path)
    ids = [finished_job(st, tmp_path, n) for n in (1, 2)]
    st.clock.advance(31 * DAY)
    st.prune(30 * DAY)
    third = finished_job(st, tmp_path, 3)
    assert third > max(ids)
    import sqlite3

    with sqlite3.connect(tmp_path / "effects.db") as c:
        assert c.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] == 3


def test_cli_prune(tmp_path, capsys):
    db = tmp_path / "q.sqlite"
    st = Store(db)
    for key in ("a", "b"):
        st.submit("k", {}, key)
        j = st.claim()
        st.finish(j.id, j.lease_token, "succeed", result=1)
    st.conn.execute("UPDATE jobs SET finished_at = finished_at - ?", (3 * DAY,))
    assert cli.main(["prune", "--db", str(db), "--older-than", "2d"]) == 0
    assert "pruned 1 job" in capsys.readouterr().out


@pytest.mark.parametrize("text", ["30", "30w", "-1d", "nan", ""])
def test_cli_prune_rejects_a_bad_age(tmp_path, text):
    with pytest.raises(SystemExit) as e:
        cli.main(["prune", "--db", str(tmp_path / "q.sqlite"), f"--older-than={text}"])
    assert e.value.code == 2


def test_a_stalled_dispatcher_cannot_touch_the_entry_that_took_over_its_row_id(
    tmp_path, monkeypatch
):
    # SQLite hands out max(id)+1, so after prune a new outbox entry can get the old row id.
    st = make_store(tmp_path)
    target = f"sqlite:{tmp_path / 'effects.db'}"
    first = finished_job(st, tmp_path, 1, deliver=False)
    st.submit("t_prune", {"n": 2, "target": target}, "k2")
    real = receiver.send

    def stalls_after_sending(dest, key, payload):
        monkeypatch.setattr(receiver, "send", real)
        real(dest, key, payload)
        st.clock.advance(11)  # past the dispatcher's lease
        assert outbox.dispatch_once(st, rng())  # another dispatcher sends it and marks it
        assert st.prune(0) == 1 and st.job(first) is None
        assert worker.run_once(st, {}, rng())  # job 2 writes its outbox entry

    monkeypatch.setattr(receiver, "send", stalls_after_sending)
    outbox.dispatch_once(st, rng())
    assert outbox.outbox_pending(st) == 1, "job 2's effect was never sent"

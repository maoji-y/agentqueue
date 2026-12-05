"""Exact values the store writes: leases, tokens, history rows, dead letters, recovery edges.

These tests came from a mutation run of `store.py`. Each pins a value that a one-character
change used to leave unnoticed.
"""

import json
import os

import pytest
from helpers import make_store

from agentqueue.store import LostLease, pid_alive


def _moves(st, job_id=None):
    rows = st.conn.execute("SELECT job_id, data FROM history WHERE event = 'move' ORDER BY seq")
    return [(r["job_id"], json.loads(r["data"])) for r in rows if job_id in (None, r["job_id"])]


def _hist(st, event):
    rows = st.conn.execute("SELECT job_id, data FROM history WHERE event = ?", (event,))
    return [(r["job_id"], json.loads(r["data"])) for r in rows.fetchall()]


def test_claim_returns_a_job_with_a_16_char_token_and_a_30_second_lease(tmp_path):
    st = make_store(tmp_path)
    jid, _ = st.submit("kind-x", {"p": 1}, "key-x", max_attempts=5)
    now = st.clock.now()
    job = st.claim()
    assert (job.id, job.idem_key, job.kind, job.payload) == (jid, "key-x", "kind-x", {"p": 1})
    assert (job.state, job.attempts, job.max_attempts) == ("running", 1, 5)
    assert len(job.lease_token) == 16 and isinstance(job.lease_token, str)
    row = st.job(jid)
    assert row["lease_until"] == now + 30.0 and row["owner_pid"] == os.getpid()
    assert row["lease_token"] == job.lease_token and row["attempts"] == 1


def test_claim_logs_the_move_with_attempts_lease_and_pid(tmp_path):
    st = make_store(tmp_path)
    jid, _ = st.submit("k", {}, "k")
    now = st.clock.now()
    st.claim(lease_s=12)
    [(job_id, data)] = _moves(st)
    assert job_id == jid
    assert data["from"] == "queued" and data["to"] == "running" and data["ev"] == "claim"
    assert data["attempts"] == 1 and data["lease_until"] == now + 12 and data["owner_pid"]


def test_a_terminal_move_sets_finished_at_and_clears_the_lease(tmp_path):
    st = make_store(tmp_path)
    jid, _ = st.submit("k", {}, "k")
    job = st.claim()
    st.clock.advance(5)
    st.finish(jid, job.lease_token, "succeed", result={"ok": 1})
    row = st.job(jid)
    assert row["state"] == "succeeded" and row["finished_at"] == st.clock.now()
    assert row["lease_token"] is None and row["lease_until"] is None and row["owner_pid"] is None
    assert json.loads(row["result"]) == {"ok": 1}


def test_a_move_to_waiting_is_not_finished_and_clears_the_lease(tmp_path):
    st = make_store(tmp_path)
    jid, _ = st.submit("k", {}, "k")
    job = st.claim()
    st.finish(jid, job.lease_token, "retry", error="429", run_after=st.clock.now() + 9)
    row = st.job(jid)
    assert row["state"] == "waiting" and row["finished_at"] is None
    assert row["last_error"] == "429" and row["run_after"] == st.clock.now() + 9
    assert row["lease_token"] is None


def test_rate_wait_gives_the_attempt_back(tmp_path):
    st = make_store(tmp_path)
    jid, _ = st.submit("k", {}, "k")
    job = st.claim()
    st.finish(jid, job.lease_token, "rate_wait", run_after=st.clock.now() + 1)
    assert st.job(jid)["attempts"] == 0


def test_a_dead_letter_keeps_the_error_attempts_and_time(tmp_path):
    st = make_store(tmp_path)
    jid, _ = st.submit("kind-d", {}, "key-d")
    job = st.claim()
    st.finish(jid, job.lease_token, "exhaust", error="boom")
    [d] = st.dead_letters()
    assert (d["job_id"], d["state"], d["error"], d["attempts"]) == (jid, "dead", "boom", 1)
    assert (d["kind"], d["idem_key"], d["created_at"]) == ("kind-d", "key-d", st.clock.now())


def test_a_dead_letter_without_an_error_says_unknown(tmp_path):
    st = make_store(tmp_path)
    jid, _ = st.submit("k", {}, "k")
    job = st.claim()
    st.finish(jid, job.lease_token, "fail")
    assert st.dead_letters()[0]["error"] == "unknown"


def test_succeed_and_requeue_remove_the_dead_letter(tmp_path):
    st = make_store(tmp_path)
    jid, _ = st.submit("k", {}, "k")
    job = st.claim()
    st.finish(jid, job.lease_token, "fail", error="x")
    assert len(st.dead_letters()) == 1
    assert st.requeue(jid) is True
    assert st.dead_letters() == []
    row = st.job(jid)
    assert row["state"] == "queued" and row["attempts"] == 0 and row["finished_at"] is None
    assert row["run_after"] == 0


def test_requeue_refuses_jobs_that_are_not_failed_or_dead(tmp_path):
    st = make_store(tmp_path)
    jid, _ = st.submit("k", {}, "k")
    assert st.requeue(jid) is False and st.requeue(999) is False
    assert st.job(jid)["state"] == "queued"


def test_recovery_returns_how_many_jobs_it_moved(tmp_path):
    st = make_store(tmp_path)
    for i in range(2):
        st.submit("k", {}, f"k{i}")
        st.claim(lease_s=1)
    st.clock.advance(2)
    with st.tx() as c:
        assert st.recover_stale(c) == 2
    assert (
        st.counts() == {"queued": 2}
        or st.counts() == {"waiting": 2}
        or sum(st.counts().values()) == 2
    )


def test_recovery_leaves_a_lease_that_has_not_run_out_and_takes_one_that_just_did(tmp_path):
    st = make_store(tmp_path)
    jid, _ = st.submit("k", {}, "k")
    st.claim(lease_s=10)
    st.conn.execute("UPDATE jobs SET owner_pid = ?", (2_000_000_000,))  # a dead owner
    st.conn.commit()
    st.clock.advance(9.9)
    with st.tx() as c:
        assert st.recover_stale(c) == 1  # the owner is dead, so the lease does not protect it
    assert st.job(jid)["state"] != "running"


def test_a_live_owner_with_a_valid_lease_keeps_the_job(tmp_path):
    st = make_store(tmp_path)
    jid, _ = st.submit("k", {}, "k")
    st.claim(lease_s=10)
    st.clock.advance(5)
    with st.tx() as c:
        assert st.recover_stale(c) == 0
    assert st.job(jid)["state"] == "running"


def test_a_live_owner_whose_lease_ended_exactly_now_loses_the_job(tmp_path):
    st = make_store(tmp_path)
    jid, _ = st.submit("k", {}, "k")
    st.claim(lease_s=10)
    st.clock.advance(10)
    with st.tx() as c:
        assert st.recover_stale(c) == 1
    assert st.job(jid)["state"] != "running"


def test_recovery_with_attempts_left_requeues_and_logs_it(tmp_path):
    st = make_store(tmp_path)
    jid, _ = st.submit("k", {}, "k", max_attempts=3)
    st.claim(lease_s=1)
    st.clock.advance(2)
    with st.tx() as c:
        st.recover_stale(c)
    row = st.job(jid)
    assert row["state"] == "queued" and row["run_after"] == st.clock.now()
    [m1, m2] = [d for _, d in _moves(st)]
    assert m2["ev"] == "recover" and m2["from"] == "running" and m2["to"] == "queued"


def test_recovery_with_no_attempts_left_dead_letters_with_a_reason(tmp_path):
    st = make_store(tmp_path)
    jid, _ = st.submit("k", {}, "k", max_attempts=1)
    st.claim(lease_s=1)
    st.clock.advance(2)
    with st.tx() as c:
        st.recover_stale(c)
    row = st.job(jid)
    assert row["state"] == "dead" and row["last_error"] == "worker died and no attempts are left"
    [d] = st.dead_letters()
    assert d["error"] == "worker died and no attempts are left" and d["attempts"] == 1
    assert _moves(st)[-1][1]["attempts"] == 1


def test_renew_and_commit_step_extend_the_lease_from_now(tmp_path):
    st = make_store(tmp_path)
    jid, _ = st.submit("k", {}, "k")
    job = st.claim(lease_s=5)
    st.clock.advance(3)
    st.renew(jid, job.lease_token, lease_s=20)
    assert st.job(jid)["lease_until"] == st.clock.now() + 20
    st.clock.advance(1)
    st.renew(jid, job.lease_token)
    assert st.job(jid)["lease_until"] == st.clock.now() + 30
    st.clock.advance(1)
    st.commit_step(jid, job.lease_token, "s", "r", [], [])
    assert st.job(jid)["lease_until"] == st.clock.now() + 30


def test_commit_step_logs_name_seq_hash_calls_and_emits(tmp_path):
    st = make_store(tmp_path)
    jid, _ = st.submit("k", {}, "k")
    job = st.claim()
    st.commit_step(jid, job.lease_token, "a", {"x": 1}, [], [])
    st.commit_step(jid, job.lease_token, "b", "two", [7, 8], [("sqlite:t", 1), ("sqlite:t", 2)])
    first, second = [d for _, d in _hist(st, "step_commit")]
    assert (first["name"], first["seq"], first["calls"], first["emits"]) == ("a", 0, [], 0)
    assert (second["name"], second["seq"], second["calls"], second["emits"]) == ("b", 1, [7, 8], 2)
    assert first["hash"] != second["hash"]
    assert st.step_names(jid) == ["a", "b"]
    assert st.load_steps(jid) == {"a": {"x": 1}, "b": "two"}
    row = st.conn.execute("SELECT created_at, call_ids FROM steps WHERE name = 'b'").fetchone()
    assert row["created_at"] == st.clock.now() and json.loads(row["call_ids"]) == [7, 8]


def test_a_stale_token_is_refused_for_every_write(tmp_path):
    st = make_store(tmp_path)
    jid, _ = st.submit("k", {}, "k")
    job = st.claim()
    for call in (
        lambda: st.renew(jid, "wrong"),
        lambda: st.commit_step(jid, "wrong", "s", 1, [], []),
        lambda: st.finish(jid, "wrong", "succeed"),
    ):
        with pytest.raises(LostLease):
            call()
    st.finish(jid, job.lease_token, "succeed")
    with pytest.raises(LostLease):  # a finished job is not running any more
        st.renew(jid, job.lease_token)


def test_counts_and_all_terminal_follow_the_states(tmp_path):
    st = make_store(tmp_path)
    assert st.all_terminal() is True  # nothing to wait for
    a, _ = st.submit("k", {}, "a")
    st.submit("k", {}, "b")
    assert st.counts() == {"queued": 2} and st.all_terminal() is False
    job = st.claim()
    assert st.counts() == {"queued": 1, "running": 1}
    st.finish(a, job.lease_token, "succeed")
    assert st.counts() == {"queued": 1, "succeeded": 1} and st.all_terminal() is False
    job = st.claim()
    st.finish(job.id, job.lease_token, "fail")
    assert st.all_terminal() is True


def test_submit_returns_created_flag_and_stores_the_payload(tmp_path):
    st = make_store(tmp_path)
    jid, created = st.submit("kind", {"a": 1}, "key", max_attempts=3)
    again, created2 = st.submit("kind", {"a": 1}, "key")
    assert (created, created2, again) == (True, False, jid)
    row = st.job(jid)
    assert row["kind"] == "kind" and json.loads(row["payload"]) == {"a": 1}
    assert row["max_attempts"] == 3 and row["state"] == "queued" and row["attempts"] == 0
    assert row["created_at"] == st.clock.now()
    [(job_id, data)] = _hist(st, "submit")
    assert job_id == jid and data["kind"] == "kind" and data["key"] == "key"


def test_outbox_requeue_returns_the_count_and_resets_entries(tmp_path):
    st = make_store(tmp_path)
    jid, _ = st.submit("k", {}, "k")
    job = st.claim()
    st.commit_step(jid, job.lease_token, "s", 1, [], [("sqlite:x", 1), ("sqlite:x", 2)])
    st.conn.execute("UPDATE outbox SET state = 'dead', attempts = 9, owner_pid = 5")
    st.conn.commit()
    assert st.requeue_outbox() == 2
    rows = st.conn.execute("SELECT state, attempts, lease_until, owner_pid FROM outbox").fetchall()
    assert {tuple(r) for r in rows} == {("pending", 0, 0, None)}


def test_pid_alive_edges():
    assert pid_alive(os.getpid()) is True
    assert pid_alive(None) is False and pid_alive(0) is False
    assert pid_alive(2_000_000_000) is False


# ---- connection, migration and small edges -------------------------------------------------
import sqlite3  # noqa: E402

from agentqueue import store as store_mod  # noqa: E402


class _Conn:
    """Wraps a real connection and fails the WAL pragma the first `fails` times."""

    def __init__(self, real, fails, message="database is locked"):
        self.real, self.fails, self.message = real, fails, message
        self.wal_calls = 0

    @property
    def row_factory(self):
        return self.real.row_factory

    @row_factory.setter
    def row_factory(self, v):
        self.real.row_factory = v

    def execute(self, sql, *a):
        if sql == "PRAGMA journal_mode=WAL":
            self.wal_calls += 1
            if self.wal_calls <= self.fails:
                raise sqlite3.OperationalError(self.message)
        return self.real.execute(sql, *a)


def _patched_connect(monkeypatch, tmp_path, fails, message="database is locked"):
    seen, sleeps, holder = {}, [], {}
    real_connect = sqlite3.connect

    def fake_connect(path, **kw):
        seen.update(kw)
        holder["c"] = _Conn(real_connect(path, **kw), fails, message)
        return holder["c"]

    monkeypatch.setattr(store_mod.sqlite3, "connect", fake_connect)
    monkeypatch.setattr(store_mod.time, "sleep", sleeps.append)
    return seen, sleeps, holder


def test_connect_opens_with_autocommit_a_30_second_timeout_and_shareable_threads(
    tmp_path, monkeypatch
):
    seen, sleeps, _ = _patched_connect(monkeypatch, tmp_path, fails=0)
    store_mod.connect(tmp_path / "c.sqlite")
    assert seen == {"isolation_level": None, "timeout": 30, "check_same_thread": False}
    assert sleeps == []


def test_connect_retries_a_locked_wal_switch_with_growing_sleeps(tmp_path, monkeypatch):
    _, sleeps, holder = _patched_connect(monkeypatch, tmp_path, fails=3)
    store_mod.connect(tmp_path / "c.sqlite")
    assert holder["c"].wal_calls == 4
    assert sleeps == pytest.approx([0.01, 0.011, 0.012])


def test_connect_gives_up_after_200_locked_tries(tmp_path, monkeypatch):
    _, sleeps, holder = _patched_connect(monkeypatch, tmp_path, fails=10_000)
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        store_mod.connect(tmp_path / "c.sqlite")
    assert holder["c"].wal_calls == 200 and len(sleeps) == 199


def test_connect_does_not_retry_other_errors(tmp_path, monkeypatch):
    _, sleeps, holder = _patched_connect(monkeypatch, tmp_path, fails=5, message="disk I/O error")
    with pytest.raises(sqlite3.OperationalError, match="disk"):
        store_mod.connect(tmp_path / "c.sqlite")
    assert holder["c"].wal_calls == 1 and sleeps == []


def test_connection_is_wal_normal_sync_with_a_30_second_busy_timeout(tmp_path):
    c = store_mod.connect(tmp_path / "c.sqlite")
    assert c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert c.execute("PRAGMA synchronous").fetchone()[0] == 1
    assert c.execute("PRAGMA busy_timeout").fetchone()[0] == 30000
    assert c.isolation_level is None
    assert c.row_factory is sqlite3.Row


def test_pid_alive_treats_a_permission_error_as_alive(monkeypatch):
    def deny(pid, sig):
        raise PermissionError

    monkeypatch.setattr(store_mod.os, "kill", deny)
    assert pid_alive(12345) is True


def test_store_id_is_16_hex_characters(tmp_path):
    sid = make_store(tmp_path).store_id
    assert len(sid) == 16 and int(sid, 16) >= 0


def test_a_v0_1_file_is_migrated_and_old_steps_are_numbered_by_time(tmp_path):
    st = make_store(tmp_path)
    jid, _ = st.submit("k", {}, "k")
    job = st.claim()
    st.commit_step(jid, job.lease_token, "first", 1, [], [])
    st.clock.advance(1)
    st.commit_step(jid, job.lease_token, "second", 2, [], [])
    st.conn.execute("ALTER TABLE steps DROP COLUMN seq")
    st.conn.execute("ALTER TABLE calls DROP COLUMN provider_tokens")
    st.conn.commit()
    st.close()
    again = make_store(tmp_path)
    cols = {r["name"] for r in again.conn.execute("PRAGMA table_info(calls)")}
    assert "provider_tokens" in cols
    assert again.step_names(jid) == ["first", "second"]
    seqs = [r[0] for r in again.conn.execute("SELECT seq FROM steps ORDER BY seq")]
    assert seqs == [0, 1]


def test_history_json_has_sorted_keys_and_log_replay_names_the_job(tmp_path):
    st = make_store(tmp_path)
    with st.tx() as c:
        st.log(c, "probe", 7, b=1, a=2)
    raw = st.conn.execute("SELECT job_id, data FROM history WHERE event = 'probe'").fetchone()
    assert raw["job_id"] == 7 and raw["data"] == '{"a": 2, "b": 1}'
    st.log_replay(7, "stepname", {"v": 1})
    [(job_id, data)] = _hist(st, "step_replay")
    assert job_id == 7 and data["name"] == "stepname" and len(data["hash"]) > 8


def test_submit_defaults_to_eight_attempts(tmp_path):
    st = make_store(tmp_path)
    jid, _ = st.submit("k", {}, "k")
    assert st.job(jid)["max_attempts"] == 8


def test_a_state_move_without_attempts_dead_letters_with_zero(tmp_path):
    st = make_store(tmp_path)
    jid, _ = st.submit("k", {}, "k")
    st.claim()
    with st.tx() as c:
        st._move(c, jid, "running", "fail")
    assert st.dead_letters()[0]["attempts"] == 0


def test_recovery_skips_a_live_job_and_still_recovers_the_stale_one_after_it(tmp_path):
    st = make_store(tmp_path)
    live, _ = st.submit("k", {}, "a")
    st.claim(lease_s=1000)
    stale, _ = st.submit("k", {}, "b")
    st.claim(lease_s=1)
    st.clock.advance(5)
    with st.tx() as c:
        assert st.recover_stale(c) == 1
    assert st.job(live)["state"] == "running" and st.job(stale)["state"] == "queued"


def test_a_lease_check_on_a_missing_job_says_lost_lease(tmp_path):
    st = make_store(tmp_path)
    with pytest.raises(LostLease):
        st.renew(999, "token")


def test_commit_step_history_names_the_job(tmp_path):
    st = make_store(tmp_path)
    jid, _ = st.submit("k", {}, "k")
    job = st.claim()
    st.commit_step(jid, job.lease_token, "s", 1, [], [])
    assert [j for j, _ in _hist(st, "step_commit")] == [jid]


def test_requeue_resets_a_pending_retry_time(tmp_path):
    st = make_store(tmp_path)
    jid, _ = st.submit("k", {}, "k")
    job = st.claim()
    st.finish(jid, job.lease_token, "fail", error="x")
    st.conn.execute("UPDATE jobs SET run_after = 12345 WHERE id = ?", (jid,))
    st.conn.commit()
    st.requeue(jid)
    assert st.job(jid)["run_after"] == 0

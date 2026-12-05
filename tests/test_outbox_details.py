"""Pin down the dispatcher's exact behaviour: what it logs, leases, retries and hands over.

These tests came from a mutation run of `outbox.py`. Each one fails if a value the dispatcher
writes or passes on is changed, which the broader outbox tests did not notice.
"""

import json
import os
import subprocess

import pytest
from helpers import make_store, rng

from agentqueue import outbox
from agentqueue.errors import PermanentError, backoff


def _seed_entry(tmp_path, payload=None, name="q.sqlite"):
    st = make_store(tmp_path, name)
    jid, _ = st.submit("k", {}, "k")
    jb = st.claim()
    st.commit_step(jid, jb.lease_token, "send", "ok", [], [("sqlite:x", payload or {"a": [1, 2]})])
    return st, jid


def _history(st, event):
    rows = st.conn.execute("SELECT job_id, data FROM history WHERE event = ?", (event,)).fetchall()
    return [(r["job_id"], json.loads(r["data"])) for r in rows]


def _dead_pid():
    p = subprocess.Popen(["true"])
    p.wait(timeout=10)
    return p.pid


def test_receiver_gets_the_target_key_and_decoded_payload(tmp_path, monkeypatch):
    st, jid = _seed_entry(tmp_path, {"to": "a@b", "n": [1, 2]})
    seen = []
    monkeypatch.setattr(outbox.receiver, "send", lambda *a: seen.append(a))
    assert outbox.dispatch_once(st, rng())
    assert seen == [("sqlite:x", f"{st.store_id}:{jid}:send:0", {"to": "a@b", "n": [1, 2]})]


def test_history_records_attempt_and_sent_with_job_and_key(tmp_path, monkeypatch):
    st, jid = _seed_entry(tmp_path)
    monkeypatch.setattr(outbox.receiver, "send", lambda *a: None)
    outbox.dispatch_once(st, rng())
    key = f"{st.store_id}:{jid}:send:0"
    assert _history(st, "send_attempt") == [(jid, {"attempt": 1, "key": key})]
    assert _history(st, "sent") == [(jid, {"key": key})]


def test_the_entry_is_leased_for_lease_s_to_this_process_while_sending(tmp_path, monkeypatch):
    st, _ = _seed_entry(tmp_path)
    during = []

    def peek(*a):
        r = st.conn.execute("SELECT lease_until, owner_pid, attempts FROM outbox").fetchone()
        during.append(tuple(r))

    monkeypatch.setattr(outbox.receiver, "send", peek)
    now = st.clock.now()
    outbox.dispatch_once(st, rng(), lease_s=7.0)
    assert during == [(now + 7.0, os.getpid(), 1)]
    after = st.conn.execute("SELECT state, owner_pid, sent_at FROM outbox").fetchone()
    assert tuple(after) == ("sent", None, st.clock.now())


def test_default_lease_is_ten_seconds(tmp_path, monkeypatch):
    st, _ = _seed_entry(tmp_path)
    monkeypatch.setattr(outbox.receiver, "send", lambda *a: None)
    seen = []
    monkeypatch.setattr(
        outbox.receiver,
        "send",
        lambda *a: seen.append(st.conn.execute("SELECT lease_until FROM outbox").fetchone()[0]),
    )
    now = st.clock.now()
    outbox.dispatch_once(st, rng())
    assert seen == [now + 10.0]


def test_a_failed_send_keeps_the_error_and_backs_off_with_full_jitter(tmp_path, monkeypatch):
    st, _ = _seed_entry(tmp_path)

    def boom(*a):
        raise ValueError("no route")

    monkeypatch.setattr(outbox.receiver, "send", boom)
    now = st.clock.now()
    outbox.dispatch_once(st, rng(5))
    row = st.conn.execute("SELECT * FROM outbox").fetchone()
    assert row["state"] == "pending" and row["attempts"] == 1 and row["owner_pid"] is None
    assert row["last_error"] == "ValueError: no route"
    assert row["lease_until"] - now == pytest.approx(
        backoff(1, rng(5), base=0.2, cap=10.0), rel=1e-6, abs=1e-12
    )


def test_backoff_grows_and_is_capped_at_ten_seconds(tmp_path, monkeypatch):
    st, _ = _seed_entry(tmp_path)

    def boom(*a):
        raise ValueError("x")

    monkeypatch.setattr(outbox.receiver, "send", boom)
    st.conn.execute("UPDATE outbox SET attempts = 15")
    st.conn.commit()
    now = st.clock.now()
    outbox.dispatch_once(st, rng(3))
    row = st.conn.execute("SELECT lease_until, attempts FROM outbox").fetchone()
    assert row["attempts"] == 16
    assert row["lease_until"] - now == pytest.approx(
        backoff(16, rng(3), base=0.2, cap=10.0), rel=1e-6, abs=1e-12
    )
    assert row["lease_until"] - now < 10.0


def test_permanent_errors_and_the_attempt_limit_dead_letter_the_entry(tmp_path, monkeypatch):
    st, _ = _seed_entry(tmp_path)
    monkeypatch.setattr(
        outbox.receiver, "send", lambda *a: (_ for _ in ()).throw(PermanentError("bad"))
    )
    outbox.dispatch_once(st, rng())
    assert st.conn.execute("SELECT state FROM outbox").fetchone()[0] == "dead"
    assert len(outbox.outbox_dead(st)) == 1

    st2, _ = _seed_entry(tmp_path, name="b.sqlite")
    monkeypatch.setattr(
        outbox.receiver, "send", lambda *a: (_ for _ in ()).throw(ValueError("again"))
    )
    st2.conn.execute("UPDATE outbox SET attempts = ?", (outbox.OUTBOX_MAX_ATTEMPTS - 1,))
    st2.conn.commit()
    outbox.dispatch_once(st2, rng())
    assert st2.conn.execute("SELECT state FROM outbox").fetchone()[0] == "dead"


def test_one_attempt_below_the_limit_stays_pending(tmp_path, monkeypatch):
    st, _ = _seed_entry(tmp_path)
    monkeypatch.setattr(
        outbox.receiver, "send", lambda *a: (_ for _ in ()).throw(ValueError("again"))
    )
    st.conn.execute("UPDATE outbox SET attempts = ?", (outbox.OUTBOX_MAX_ATTEMPTS - 2,))
    st.conn.commit()
    outbox.dispatch_once(st, rng())
    assert st.conn.execute("SELECT state FROM outbox").fetchone()[0] == "pending"


def test_crash_points_are_named_in_order(tmp_path, monkeypatch):
    st, _ = _seed_entry(tmp_path)
    monkeypatch.setattr(outbox.receiver, "send", lambda *a: None)

    class Spy:
        def __init__(self):
            self.names = []

        def hit(self, name):
            self.names.append(name)

    spy = Spy()
    outbox.dispatch_once(st, rng(), crash=spy)
    assert spy.names == ["dispatch_after_send", "dispatch_after_mark"]


def test_an_entry_held_by_a_live_dispatcher_is_left_alone(tmp_path, monkeypatch):
    """Broken case: two dispatchers send the same entry at once."""
    st, _ = _seed_entry(tmp_path)
    monkeypatch.setattr(outbox.receiver, "send", lambda *a: pytest.fail("sent twice"))
    st.conn.execute(
        "UPDATE outbox SET lease_until = ?, owner_pid = ?", (st.clock.now() + 60, os.getpid())
    )
    st.conn.commit()
    assert outbox.dispatch_once(st, rng()) is False


def test_an_entry_held_by_a_dead_dispatcher_is_taken_over(tmp_path, monkeypatch):
    st, _ = _seed_entry(tmp_path)
    sent = []
    monkeypatch.setattr(outbox.receiver, "send", lambda *a: sent.append(a))
    st.conn.execute(
        "UPDATE outbox SET lease_until = ?, owner_pid = ?", (st.clock.now() + 60, _dead_pid())
    )
    st.conn.commit()
    assert outbox.dispatch_once(st, rng()) is True
    assert len(sent) == 1


def test_an_entry_whose_lease_ran_out_is_due_even_if_its_pid_is_alive(tmp_path, monkeypatch):
    st, _ = _seed_entry(tmp_path)
    sent = []
    monkeypatch.setattr(outbox.receiver, "send", lambda *a: sent.append(a))
    st.conn.execute(
        "UPDATE outbox SET lease_until = ?, owner_pid = ?", (st.clock.now() - 1, os.getpid())
    )
    st.conn.commit()
    assert outbox.dispatch_once(st, rng()) is True and len(sent) == 1


def test_an_entry_due_exactly_now_is_sent(tmp_path, monkeypatch):
    st, _ = _seed_entry(tmp_path)
    sent = []
    monkeypatch.setattr(outbox.receiver, "send", lambda *a: sent.append(a))
    st.conn.execute("UPDATE outbox SET lease_until = ?", (st.clock.now(),))
    st.conn.commit()
    assert outbox.dispatch_once(st, rng()) is True and len(sent) == 1


def test_due_entries_go_before_entries_waiting_on_a_dead_dispatcher(tmp_path, monkeypatch):
    st = make_store(tmp_path)
    jid, _ = st.submit("k", {}, "k")
    jb = st.claim()
    st.commit_step(jid, jb.lease_token, "s", "ok", [], [("sqlite:x", 1), ("sqlite:x", 2)])
    now = st.clock.now()
    st.conn.execute(
        "UPDATE outbox SET lease_until = ?, owner_pid = ? WHERE idx = 0", (now + 60, _dead_pid())
    )
    st.conn.execute("UPDATE outbox SET lease_until = ? WHERE idx = 1", (now - 5,))
    st.conn.commit()
    order = []
    monkeypatch.setattr(outbox.receiver, "send", lambda t, k, p: order.append(p))
    outbox.dispatch_once(st, rng())
    outbox.dispatch_once(st, rng())
    assert order == [2, 1]


def test_an_entry_due_exactly_now_is_sent_even_when_a_live_process_holds_it(tmp_path, monkeypatch):
    st, _ = _seed_entry(tmp_path)
    sent = []
    monkeypatch.setattr(outbox.receiver, "send", lambda *a: sent.append(a))
    st.conn.execute(
        "UPDATE outbox SET lease_until = ?, owner_pid = ?", (st.clock.now(), os.getpid())
    )
    st.conn.commit()
    assert outbox.dispatch_once(st, rng()) is True and len(sent) == 1

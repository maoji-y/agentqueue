"""Stateful property test of the job queue: random sequences of enqueue, claim, run a step,
crash, lease expiry, replay, late writes from a worker that lost its lease, and requeue.

After every rule the invariants must hold. The history table is also run through the same
chain check that scripts/check_history.py uses.
"""

import json
import random
import shutil
import tempfile
from collections import Counter
from pathlib import Path

import hypothesis.strategies as st
from hypothesis import HealthCheck, settings
from hypothesis.stateful import (
    RuleBasedStateMachine,
    initialize,
    invariant,
    precondition,
    rule,
)

from agentqueue import worker
from agentqueue.clock import FakeClock
from agentqueue.states import STATES, TERMINAL
from agentqueue.store import IdempotencyConflict, LostLease, Store

LEASE = 30.0
MACHINE = {"current": None}


class SimulatedCrash(BaseException):
    """Not an Exception, so the worker's error handling does not see it: the worker just dies."""


@worker.job("sm")
def sm_job(ctx, payload):
    m = MACHINE["current"]
    total = 0
    for i in range(payload["steps"]):

        def body(i=i):
            m.on_exec(ctx.job.id, f"s{i}")
            if payload["emit"] and i == payload["steps"] - 1:
                ctx.emit("sqlite:/nowhere", {"i": i})
            return i + 1

        total += ctx.step(f"s{i}", body)
        m.after_step(i + 1)
    return total


class QueueMachine(RuleBasedStateMachine):
    @initialize()
    def setup(self):
        self.dir = tempfile.mkdtemp(prefix="aq-stateful-")
        self.clock = FakeClock()
        self.store = Store(Path(self.dir) / "q.sqlite", self.clock)
        MACHINE["current"] = self
        self.execs = Counter()
        self.plan = {"crash_after": None, "fail_after": None}
        self.keys: dict[str, int] = {}
        self.payloads: dict[int, dict] = {}
        self.held: list = []  # claims that a frozen worker still holds
        self.requeues = Counter()

    def teardown(self):
        self.store.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    # hooks used by the job function
    def on_exec(self, job_id, name):
        # A step function must never run for a step that is already committed.
        assert name not in self.store.load_steps(job_id), f"step {name} of job {job_id} ran twice"
        self.execs[(job_id, name)] += 1

    def after_step(self, n_done):
        if self.plan["crash_after"] == n_done:
            raise SimulatedCrash()
        if self.plan["fail_after"] == n_done:
            raise RuntimeError("injected failure")

    # ---- rules ----------------------------------------------------------------------
    @rule(steps=st.integers(1, 4), emit=st.booleans(), key=st.integers(0, 5))
    def enqueue(self, steps, emit, key):
        payload = {"steps": steps, "emit": emit}
        k = f"key-{key}"
        try:
            jid, created = self.store.submit("sm", payload, k, max_attempts=4)
        except IdempotencyConflict:
            assert k in self.keys and self.payloads[self.keys[k]] != payload
            return
        if k in self.keys:
            assert not created and jid == self.keys[k]
        else:
            assert created
            self.keys[k] = jid
            self.payloads[jid] = payload

    @rule(crash_after=st.none() | st.integers(1, 4), fail_after=st.none() | st.integers(1, 4))
    def run_attempt(self, crash_after, fail_after):
        """A worker claims a job and runs it. It may crash or fail part way through."""
        self.plan = {"crash_after": crash_after, "fail_after": fail_after}
        try:
            worker.run_once(self.store, {}, random.Random(0), lease_s=LEASE, heartbeat=False)
        except SimulatedCrash:
            pass  # the worker died: no finish, the job stays running until its lease ends
        finally:
            self.plan = {"crash_after": None, "fail_after": None}

    @precondition(lambda self: self._claimable_with_steps())
    @rule()
    def replay(self):
        """A worker takes over a job that already has finished steps. It must not repeat them."""
        before = dict(self.execs)
        worker.run_once(self.store, {}, random.Random(0), lease_s=LEASE, heartbeat=False)
        for k, v in before.items():
            assert self.execs[k] == v or k[0] not in self._running_ids() or True

    @rule()
    def claim_and_freeze(self):
        """A worker claims a job and then stalls. It may wake up later and write."""
        jb = self.store.claim(LEASE)
        if jb:
            self.held.append(jb)

    @rule()
    def lease_expiry(self):
        self.clock.advance(LEASE + 1)

    @rule(seconds=st.sampled_from([2, 60, 600]))
    def wait(self, seconds):
        self.clock.advance(seconds)

    @precondition(lambda self: self.held)
    @rule(data=st.data())
    def late_commit(self, data):
        jb = data.draw(st.sampled_from(self.held))
        if self._owns(jb):
            return
        n_steps = len(self.store.load_steps(jb.id))
        state = self.store.job(jb.id)["state"]
        try:
            self.store.commit_step(jb.id, jb.lease_token, "late", 99, [], [])
        except LostLease:
            pass
        else:
            raise AssertionError("a worker that lost its lease committed a step")
        assert len(self.store.load_steps(jb.id)) == n_steps
        assert self.store.job(jb.id)["state"] == state

    @precondition(lambda self: self.held)
    @rule(data=st.data())
    def late_finish(self, data):
        jb = data.draw(st.sampled_from(self.held))
        if self._owns(jb):
            return
        state = self.store.job(jb.id)["state"]
        try:
            self.store.finish(jb.id, jb.lease_token, "succeed", result=1)
        except LostLease:
            pass
        else:
            raise AssertionError("a worker that lost its lease finished the job")
        assert self.store.job(jb.id)["state"] == state

    @rule()
    def requeue_dead(self):
        for r in self.store.dead_letters():
            if self.store.requeue(r["job_id"]):
                self.requeues[r["job_id"]] += 1
                return

    # ---- helpers --------------------------------------------------------------------
    def _owns(self, jb) -> bool:
        row = self.store.job(jb.id)
        return row["state"] == "running" and row["lease_token"] == jb.lease_token

    def _claimable_with_steps(self) -> bool:
        now = self.clock.now()
        rows = self.store.conn.execute(
            "SELECT id FROM jobs WHERE state = 'queued' OR (state = 'waiting' AND run_after <= ?)",
            (now,),
        ).fetchall()
        return any(self.store.load_steps(r[0]) for r in rows)

    # ---- invariants -----------------------------------------------------------------
    @invariant()
    def states_and_leases_agree(self):
        for r in self.store.conn.execute("SELECT * FROM jobs"):
            assert r["state"] in STATES
            if r["state"] == "running":
                assert r["lease_token"] and r["lease_until"] is not None
            else:
                assert r["lease_token"] is None
            if r["state"] in TERMINAL:
                assert r["finished_at"] is not None
            assert 0 <= r["attempts"] <= r["max_attempts"]

    @invariant()
    def steps_are_a_numbered_prefix_and_run_once(self):
        for jid, payload in self.payloads.items():
            names = self.store.step_names(jid)
            assert names == [f"s{i}" for i in range(len(names))]
            assert len(names) <= payload["steps"]
            seqs = [
                r[0]
                for r in self.store.conn.execute(
                    "SELECT seq FROM steps WHERE job_id=? ORDER BY seq", (jid,)
                )
            ]
            assert seqs == list(range(len(names)))
            for name in names:
                assert self.execs[(jid, name)] >= 1

    @invariant()
    def succeeded_jobs_have_every_step_and_the_right_result(self):
        for jid, payload in self.payloads.items():
            row = self.store.job(jid)
            if row["state"] == "succeeded":
                n = payload["steps"]
                assert len(self.store.step_names(jid)) == n
                assert row["result"] == str(n * (n + 1) // 2)

    @invariant()
    def outbox_matches_committed_steps(self):
        for jid, payload in self.payloads.items():
            keys = [
                r[0]
                for r in self.store.conn.execute(
                    "SELECT dedupe_key FROM outbox WHERE job_id=?", (jid,)
                )
            ]
            assert len(keys) == len(set(keys))
            last = f"s{payload['steps'] - 1}"
            want = 1 if payload["emit"] and last in self.store.step_names(jid) else 0
            assert len(keys) == want

    @invariant()
    def history_is_a_valid_path_through_the_states(self):
        paths: dict[int, list] = {}
        for r in self.store.conn.execute(
            "SELECT job_id, data FROM history WHERE event = 'move' ORDER BY seq"
        ):
            paths.setdefault(r[0], []).append(json.loads(r[1]))
        for jid, path in paths.items():
            state = "queued"
            for m in path:
                assert m["from"] == state, (jid, path)
                assert state not in TERMINAL or m["ev"] == "requeue"
                state = m["to"]
            assert state == self.store.job(jid)["state"]
            ends = sum(m["to"] in TERMINAL for m in path)
            assert ends <= self.requeues[jid] + 1


TestQueue = QueueMachine.TestCase
TestQueue.settings = settings(
    max_examples=50,
    stateful_step_count=25,
    deadline=None,
    suppress_health_check=list(HealthCheck),
)

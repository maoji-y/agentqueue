"""Times that decide who owns what must be read while the write lock is held.

A time read before `BEGIN` can be stale by as long as the lock wait. In the rate limiter that
moves a bucket's `updated` stamp backwards, so the next refill counts the same seconds twice.
In a claim it hands out a lease that is already partly used up.
"""

from helpers import limits, rng

from agentqueue import outbox, ratelimit
from agentqueue.clock import FakeClock
from agentqueue.store import Store


class WatchingClock(FakeClock):
    def __init__(self):
        super().__init__()
        self.store = None
        self.outside: list[str] = []
        self.watch = ""

    def now(self):
        if self.watch and not self.store.conn.in_transaction:
            self.outside.append(self.watch)
        return super().now()


def test_lease_and_bucket_times_are_read_inside_the_transaction(tmp_path):
    clock = WatchingClock()
    st = clock.store = Store(tmp_path / "q.sqlite", clock)
    lim = limits()["fake"]
    st.submit("k", {}, "a")

    def watched(name, fn):
        clock.watch = name
        try:
            return fn()
        finally:
            clock.watch = ""

    job = watched("claim", st.claim)
    watched("renew", lambda: st.renew(job.id, job.lease_token))
    call = watched("acquire", lambda: ratelimit.acquire(st, lim, 5))
    watched("report", lambda: ratelimit.report(st, lim, call, "ok"))
    target = f"sqlite:{tmp_path / 'effects.db'}"
    watched(
        "commit_step", lambda: st.commit_step(job.id, job.lease_token, "s", 1, [], [(target, 1)])
    )
    clock.watch = ""
    st.finish(job.id, job.lease_token, "succeed", result=1)
    assert watched("dispatch", lambda: outbox.dispatch_once(st, rng()))
    assert clock.outside == []

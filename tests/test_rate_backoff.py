"""When the rate budget is gone, a worker must not claim every other job just to put it back.

Found in the recorded run main-2: 600 steps cost more than 50,000 claims that each ended in a
rate wait, because only the job that met the empty bucket was delayed.
"""

import json

from helpers import limits, make_store

from agentqueue import ratelimit, worker

LIM = limits(rpm=30, burst_requests=2)["fake"]  # one more request every 2 s after the first two


@worker.job("t_budget")
def needs_budget(ctx, payload):
    return ctx.step("call", lambda: ratelimit.acquire(ctx.store, LIM, 1))


def claims_that_waited(st):
    rows = st.conn.execute("SELECT data FROM history WHERE event = 'move'").fetchall()
    return sum(json.loads(r["data"])["ev"] == "rate_wait" for r in rows)


def test_claims_that_end_in_a_rate_wait_stay_close_to_the_work_done(tmp_path):
    st = make_store(tmp_path)
    for i in range(40):
        st.submit("t_budget", {}, f"j{i}")
    start = st.clock.now()
    worker.work(st, {}, until_empty=True, dispatch=False)
    assert st.counts() == {"succeeded": 40}
    # About 2 s of budget per job and at most one wasted claim per second of waiting.
    assert claims_that_waited(st) <= 120, claims_that_waited(st)
    # The pause must not slow the queue down: the budget allows 40 calls in 76 s.
    assert st.clock.now() - start <= 90, st.clock.now() - start

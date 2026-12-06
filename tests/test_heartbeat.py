"""A step that runs longer than the lease keeps its job through a heartbeat."""

import threading
import time

from helpers import rng

from agentqueue import worker
from agentqueue.store import Store

SLOW = {"seconds": 0.0}


@worker.job("t_slow")
def slow(ctx, payload):
    return ctx.step("long", lambda: time.sleep(SLOW["seconds"]) or "done")


def _try_steal(path, results, wait_s):
    time.sleep(wait_s)
    other = Store(path)
    results.append(other.claim(lease_s=0.3))


def test_long_step_keeps_its_lease(tmp_path):
    """Broken case: the lease runs out in the middle of a step and a second worker takes the job."""
    SLOW["seconds"] = 1.2
    st = Store(tmp_path / "q.sqlite")
    jid, _ = st.submit("t_slow", {}, "k")
    stolen: list = []
    t = threading.Thread(target=_try_steal, args=(st.path, stolen, 0.8))
    t.start()
    worker.run_once(st, {}, rng(), lease_s=0.3)
    t.join()
    assert stolen == [None]
    row = st.job(jid)
    assert row["state"] == "succeeded" and row["attempts"] == 1


def test_without_a_heartbeat_the_job_is_stolen(tmp_path):
    """The control: with the heartbeat off, the same setup loses the job. It proves the test bites."""
    SLOW["seconds"] = 1.2
    st = Store(tmp_path / "q.sqlite")
    st.submit("t_slow", {}, "k")
    stolen: list = []
    t = threading.Thread(target=_try_steal, args=(st.path, stolen, 0.8))
    t.start()
    worker.run_once(st, {}, rng(), lease_s=0.3, heartbeat=False)
    t.join()
    assert stolen[0] is not None


def test_heartbeat_thread_stops_after_the_attempt(tmp_path):
    SLOW["seconds"] = 0.0
    st = Store(tmp_path / "q.sqlite")
    st.submit("t_slow", {}, "k")
    worker.run_once(st, {}, rng(), lease_s=0.3)
    time.sleep(0.05)
    assert not [t for t in threading.enumerate() if t.name.startswith("aq-heartbeat")]

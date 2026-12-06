"""Adversarial chaos scenarios, written from README.md and the source alone.

Each test asserts a promise the README makes. A failing test is a broken promise, not a
test to be weakened. PostgreSQL cases run only when AGENTQUEUE_TEST_PG is set.
"""

import json
import os
import random
import signal
import subprocess
import sys
import textwrap
import threading
import time
import uuid
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from helpers import limits, rng

from agentqueue import outbox, ratelimit, receiver, worker
from agentqueue.clock import FakeClock
from agentqueue.errors import PermanentError
from agentqueue.store import LostLease, Store, open_store

PG_URL = os.environ.get("AGENTQUEUE_TEST_PG")


# ---- fixtures and small tools --------------------------------------------------------------
@pytest.fixture(params=["sqlite", "postgres"])
def backend(request, tmp_path):
    """Yields open(clock) -> a new Store on one shared database, like a restarted process."""
    opened = []
    schema = None
    if request.param == "postgres":
        if not PG_URL:
            pytest.skip("AGENTQUEUE_TEST_PG is not set")
        import psycopg

        schema = f"adv_{uuid.uuid4().hex[:12]}"
        with psycopg.connect(PG_URL, autocommit=True) as c:
            c.execute(f"CREATE SCHEMA {schema}")
        sep = "&" if "?" in PG_URL else "?"
        target = f"{PG_URL}{sep}options=-csearch_path%3D{schema}"
    else:
        target = str(tmp_path / "q.sqlite")

    def _open(clock=None):
        st = open_store(target, clock)
        opened.append(st)
        return st

    _open.target = target
    yield _open
    for st in opened:
        st.close()
    if schema:
        with psycopg.connect(PG_URL, autocommit=True) as c:
            c.execute(f"DROP SCHEMA {schema} CASCADE")


@pytest.fixture
def register(monkeypatch):
    def _register(kind, fn):
        monkeypatch.setitem(worker.REGISTRY, kind, fn)

    return _register


class Killed(BaseException):
    """Stands in for SIGKILL inside the test process: nothing in the runner catches it."""


class KillAt(worker.Crasher):
    def __init__(self, point):
        super().__init__(None)
        self.point = point

    def hit(self, point):
        if point == self.point:
            self.point = None
            raise Killed


def run(st, **kw):
    kw.setdefault("heartbeat", False)
    return worker.run_once(st, kw.pop("limits", {}), rng(), **kw)


def drive(st, jid, steps=60, advance=31.0):
    """Run attempts, moving the clock past leases and backoffs, until the job is terminal."""
    for _ in range(steps):
        if st.job(jid)["state"] in ("succeeded", "failed", "dead"):
            break
        run(st)
        st.clock.advance(advance)
    return st.job(jid)


def drain_outbox(st, steps=100):
    for _ in range(steps):
        if outbox.outbox_pending(st) == 0:
            return
        if not outbox.dispatch_once(st, rng()):
            st.clock.advance(11.0)


def outbox_rows(st):
    return st.conn.execute("SELECT * FROM outbox ORDER BY id").fetchall()


def commits(st):
    rows = st.conn.execute(
        "SELECT job_id, data FROM history WHERE event = 'step_commit' ORDER BY seq"
    ).fetchall()
    return [(r["job_id"], json.loads(r["data"])["name"]) for r in rows]


@contextmanager
def http_receiver(behaviour=lambda n: "ok"):
    """A deduping receiver on 127.0.0.1. `behaviour(n)` picks how POST number n ends.

    "ok", "500" and "drop" apply the effect first. "400" applies it and then refuses.
    "301", "302" and "303" redirect without applying anything, and the target answers 200.
    """
    state = {"posts": 0, "effects": {}, "deliveries": {}}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _reply(self, code, headers=()):
            self.send_response(code)
            for k, v in headers:
                self.send_header(k, v)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self):
            self._reply(200)  # for example a login page behind a redirect

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            state["posts"] += 1
            how = behaviour(state["posts"])
            if how in ("301", "302", "303"):
                self._reply(int(how), [("Location", "/login")])
                return
            key = self.headers["Idempotency-Key"]
            state["deliveries"][key] = state["deliveries"].get(key, 0) + 1
            state["effects"].setdefault(key, json.loads(body))
            if how == "drop":
                self.close_connection = True
                return
            self._reply(200 if how == "ok" else int(how))

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/hook", state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def emit_job(ctx, payload):
    def send():
        ctx.emit(payload["target"], {"n": payload.get("n", 0)})
        return "queued"

    ctx.step(payload.get("step", "notify"), send)
    return "done"


CHILD = textwrap.dedent(
    """
    import os, random, sys
    from agentqueue import worker
    from agentqueue.store import open_store

    target, violations, lease = sys.argv[1], sys.argv[2], float(sys.argv[3])

    @worker.job("chain")
    def chain(ctx, payload):
        def body(name, send):
            def fn():
                q = "SELECT 1 FROM steps WHERE job_id = ? AND name = ?"
                if ctx.store.conn.execute(q, (ctx.job.id, name)).fetchone():
                    with open(violations, "a") as f:
                        f.write(f"{ctx.job.id}:{name}\\n")
                if send:
                    ctx.emit(payload["target"], {"n": payload["n"], "step": name})
                return name
            return fn
        for name, send in (("a", False), ("b", True), ("c", True)):
            ctx.step(name, body(name, send))
        return "ok"

    worker.work(open_store(target), {}, until_empty=True, lease_s=lease, poll_s=0.01,
                seed=os.getpid())
    """
)


def spawn_all(tmp_path, target, crash_points, lease=1.0, timeout=30.0):
    """Start one worker per crash point at the same time and reap each as soon as it exits."""
    script = tmp_path / "child.py"
    script.write_text(CHILD)
    procs = []
    for at in crash_points:
        env = dict(os.environ)
        env.pop("AGENTQUEUE_CRASH_AT", None)
        if at is not None:
            env["AGENTQUEUE_CRASH_AT"] = str(at)
        argv = [sys.executable, str(script), target, str(tmp_path / "violations"), str(lease)]
        procs.append(subprocess.Popen(argv, env=env))
    deadline = time.monotonic() + timeout
    try:
        while any(p.poll() is None for p in procs):
            assert time.monotonic() < deadline, "a worker hung"
            time.sleep(0.02)
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
            p.wait(timeout=10)
    return [p.returncode for p in procs]


def check_chain_run(st, tmp_path, rcv, n_jobs):
    assert st.counts() == {"succeeded": n_jobs}
    assert outbox.outbox_pending(st) == 0 and not outbox.outbox_dead(st)
    assert not (tmp_path / "violations").exists(), "a finished step ran its body again"
    done = commits(st)
    assert len(done) == len(set(done)) == 3 * n_jobs
    assert rcv.stats()["effects"] == 2 * n_jobs


# ---- crash survival with real processes ----------------------------------------------------
def test_concurrent_workers_sigkilled_at_seeded_points(tmp_path):
    """Crash survival, no repeated steps, effects once, nothing lost. Attack: rounds of three
    concurrent workers and dispatchers, each SIGKILLed at a seeded crash point."""
    st = Store(tmp_path / "q.sqlite")
    rcv = receiver.SqliteReceiver(tmp_path / "r.sqlite")
    for n in range(12):
        st.submit("chain", {"n": n, "target": f"sqlite:{rcv.path}"}, f"k{n}", max_attempts=100)
    r = random.Random(7)
    kills = 0
    for _ in range(4):
        codes = spawn_all(tmp_path, st.path, [r.randint(1, 18) for _ in range(3)])
        assert set(codes) <= {0, -signal.SIGKILL}
        kills += codes.count(-signal.SIGKILL)
    assert spawn_all(tmp_path, st.path, [None]) == [0]
    assert kills > 0
    check_chain_run(st, tmp_path, rcv, 12)


def test_postgres_worker_sigkilled_then_recovered_by_lease(backend, tmp_path):
    """Crash survival on both backends. Attack: SIGKILL at each early crash point in turn,
    including both sides of a send, then let a fresh worker finish by lease expiry."""
    if not backend.target.startswith("postgres"):
        pytest.skip("the SQLite case is covered by the concurrent kill test")
    st = backend()
    rcv = receiver.SqliteReceiver(tmp_path / "r.sqlite")
    for n in range(3):
        st.submit("chain", {"n": n, "target": f"sqlite:{rcv.path}"}, f"k{n}", max_attempts=50)
    for at in (1, 3, 4, 6, 7):
        spawn_all(tmp_path, backend.target, [at], lease=0.5)
    # A killed dispatcher holds its entry for the 10 s outbox lease. Expire it by hand.
    with st.tx() as c:
        c.execute("UPDATE outbox SET lease_until = 0")
    assert spawn_all(tmp_path, backend.target, [None], lease=0.5) == [0]
    check_chain_run(st, tmp_path, rcv, 3)


# ---- lease expiry races --------------------------------------------------------------------
def test_stalled_worker_cannot_write_over_new_owner(backend, register, tmp_path):
    """No repeated steps, effects once. Attack: worker A stalls inside a step past its lease,
    worker B finishes the job, then A wakes and tries to commit."""
    clock = FakeClock()
    a, b = backend(clock), backend(clock)
    rcv = receiver.SqliteReceiver(tmp_path / "r.sqlite")
    calls = []

    def slow(ctx, payload):
        def send():
            calls.append(1)
            ctx.emit(payload["target"], {"by": len(calls)})
            if len(calls) == 1:
                clock.advance(31)
                assert run(b)
            return len(calls)

        return ctx.step("send", send)

    register("slow", slow)
    jid, _ = a.submit("slow", {"target": f"sqlite:{rcv.path}"}, "k")
    assert run(a)
    drain_outbox(a)
    job = a.job(jid)
    assert (job["state"], json.loads(job["result"])) == ("succeeded", 2)
    assert commits(a) == [(jid, "send")]
    assert rcv.stats() == {"effects": 1, "deliveries": 1}


def test_stale_token_writes_are_all_refused(backend):
    """Nothing lost. Attack: after a lease expires and the job is claimed again, the old owner
    tries renew, commit and finish."""
    clock = FakeClock()
    st = backend(clock)
    jid, _ = st.submit("x", {}, "k")
    old = st.claim(5)
    clock.advance(5)  # exactly at expiry
    new = st.claim(5)
    assert new.id == jid and new.lease_token != old.lease_token
    for write in (
        lambda: st.renew(jid, old.lease_token),
        lambda: st.commit_step(jid, old.lease_token, "s", 1, [], [("sqlite:x", 1)]),
        lambda: st.finish(jid, old.lease_token, "fail", error="stale"),
    ):
        with pytest.raises(LostLease):
            write()
    assert st.job(jid)["state"] == "running" and not outbox_rows(st)


def test_two_dispatchers_one_stalls_past_its_lease(backend, register, monkeypatch, tmp_path):
    """Effects once. Attack: dispatcher A stalls before sending, B takes the expired entry and
    sends, a prune runs, then A sends too and marks it."""
    clock = FakeClock()
    a, b = backend(clock), backend(clock)
    rcv = receiver.SqliteReceiver(tmp_path / "r.sqlite")
    register("emit", emit_job)
    a.submit("emit", {"target": f"sqlite:{rcv.path}"}, "k")
    a.submit("emit", {"target": f"sqlite:{rcv.path}", "n": 1}, "newer")  # prune keeps the newest
    assert run(a) and run(a)
    real = receiver.send
    stalled = []

    def stall_then_send(target, key, payload, timeout=5.0):
        if not stalled:
            stalled.append(1)
            clock.advance(11)
            assert outbox.dispatch_once(b, rng())
            clock.advance(100)
            assert b.prune(1) == 1
        real(target, key, payload, timeout)

    monkeypatch.setattr(receiver, "send", stall_then_send)
    assert outbox.dispatch_once(a, rng())
    assert stalled and a.counts() == {"succeeded": 1}  # B pruned the first job meanwhile
    drain_outbox(a)
    assert rcv.stats() == {"effects": 2, "deliveries": 3}
    assert [r["state"] for r in outbox_rows(a)] == ["sent"]


# ---- receiver failures ---------------------------------------------------------------------
def test_receiver_applies_then_fails_the_reply(register, tmp_path):
    """Effects once, nothing lost. Attack: the receiver applies, then drops the connection,
    then answers 500, before it ever says ok."""
    st = Store(tmp_path / "q.sqlite", FakeClock())
    register("emit", emit_job)
    with http_receiver(lambda n: {1: "drop", 2: "500"}.get(n, "ok")) as (url, seen):
        st.submit("emit", {"target": url}, "k")
        assert run(st)
        drain_outbox(st)
    assert len(seen["effects"]) == 1
    assert list(seen["deliveries"].values()) == [3]
    assert outbox_rows(st)[0]["state"] == "sent"


def test_dead_entry_survives_prune_and_requeue(backend, register, tmp_path):
    """Nothing lost, effects once. Attack: apply then answer 400 so the entry goes dead, prune,
    requeue the outbox, deliver again, prune."""
    clock = FakeClock()
    st = backend(clock)
    register("emit", emit_job)
    with http_receiver(lambda n: "400" if n == 1 else "ok") as (url, seen):
        st.submit("emit", {"target": url}, "k")
        st.submit("emit", {"target": url, "n": 1}, "newer", priority=-1)
        assert run(st)
        drain_outbox(st)
        assert [r["state"] for r in outbox_rows(st)] == ["dead"]
        assert run(st)
        clock.advance(1000)
        assert st.prune(1) == 0  # the first has a dead effect, the second a pending one
        assert st.requeue_outbox() == 1
        drain_outbox(st)
        clock.advance(1000)
        assert st.prune(1) >= 1
    assert len(seen["effects"]) == 2


@pytest.mark.parametrize("status", ["301", "302", "303"])
def test_redirecting_receiver_does_not_count_as_sent(register, tmp_path, status):
    """Nothing lost. Attack: the receiver URL redirects (a moved route or a login wall). The
    effect is never applied, so the outbox entry must not be marked sent."""
    st = Store(tmp_path / "q.sqlite", FakeClock())
    register("emit", emit_job)
    with http_receiver(lambda n: status) as (url, seen):
        st.submit("emit", {"target": url}, "k")
        assert run(st)
        assert outbox.dispatch_once(st, rng())
    row = outbox_rows(st)[0]
    assert not seen["effects"]
    assert row["state"] != "sent", "marked sent, yet the receiver never got the payload"


@pytest.mark.parametrize("step", ["notify-café", "notify-Łódź", "notify-客户"])
def test_effect_from_a_non_ascii_step_name_is_delivered(register, tmp_path, step):
    """Nothing lost. Attack: a legal step name outside Latin-1 goes into the dedupe key, which
    travels in an HTTP header to a healthy receiver."""
    st = Store(tmp_path / "q.sqlite", FakeClock())
    register("emit", emit_job)
    with http_receiver() as (url, seen):
        st.submit("emit", {"target": url, "step": step}, "k")
        assert run(st)
        drain_outbox(st)
    row = outbox_rows(st)[0]
    assert len(seen["effects"]) == 1, f"{row['state']}: {row['last_error']}"


# ---- replay --------------------------------------------------------------------------------
@pytest.mark.parametrize("crash", [False, True])
def test_job_with_a_fallback_step_survives_a_crash(register, tmp_path, crash):
    """Crash survival, finished steps not repeated. Attack: deterministic job code catches a
    failed step and runs a fallback step. The worker dies after the fallback committed."""
    st = Store(tmp_path / "q.sqlite", FakeClock())
    ran = []

    def fallback(ctx, payload):
        try:
            n = ctx.step("parse", lambda: int(payload["n"]))
        except ValueError:
            n = ctx.step("default", lambda: ran.append("default") or 0)
        return ctx.step("double", lambda: n * 2)

    register("fallback", fallback)
    jid, _ = st.submit("fallback", {"n": "not a number"}, "k")
    if crash:
        with pytest.raises(Killed):
            run(st, crash=KillAt("after_step_commit"))
    job = drive(st, jid)
    assert job["state"] == "succeeded", job["last_error"]
    assert ran == ["default"]


@pytest.mark.parametrize(
    "value", [{1: "low", 2: "high"}, ("a", "b"), {"scores": {10: 1, 9: 2}}], ids=repr
)
def test_replayed_step_returns_what_the_first_run_returned(register, tmp_path, value):
    """Crash survival. Attack: a step returns a legal value that JSON changes (int keys, a
    tuple). The code after it must see the same value before and after a crash."""
    st = Store(tmp_path / "q.sqlite", FakeClock())
    seen = []

    def typed(ctx, payload):
        seen.append(ctx.step("make", lambda: value))
        return ctx.step("end", lambda: "ok")

    register("typed", typed)
    jid, _ = st.submit("typed", {}, "k")
    with pytest.raises(Killed):
        run(st, crash=KillAt("before_finish"))
    drive(st, jid)
    assert len(seen) == 2  # the first run, then the replay
    assert seen[1] == seen[0]


def test_requeued_dead_job_resumes_after_finished_steps(backend, register, tmp_path):
    """Finished steps not repeated, effects once. Attack: kills use up every attempt, the job
    goes dead, then it is requeued behind a higher priority job."""
    clock = FakeClock()
    st = backend(clock)
    rcv = receiver.SqliteReceiver(tmp_path / "r.sqlite")
    ran = []

    def two(ctx, payload):
        def first():
            ran.append("first")
            ctx.emit(payload["target"], {"x": 1})
            return 1

        ctx.step("first", first)
        return ctx.step("second", lambda: ran.append("second") or 2)

    register("two", two)
    register("emit", emit_job)
    jid, _ = st.submit("two", {"target": f"sqlite:{rcv.path}"}, "k", max_attempts=1)
    with pytest.raises(Killed):
        run(st, crash=KillAt("after_step_commit"))
    clock.advance(31)
    assert st.claim() is None
    assert st.job(jid)["state"] == "dead" and len(st.dead_letters()) == 1
    high, _ = st.submit("emit", {"target": f"sqlite:{rcv.path}"}, "high", priority=5)
    assert st.requeue(jid) and not st.requeue(jid)
    assert run(st)
    assert st.job(high)["state"] == "succeeded" and st.job(jid)["state"] == "queued"
    assert run(st)
    drain_outbox(st)
    assert ran == ["first", "second"]
    assert st.job(jid)["state"] == "succeeded" and not st.dead_letters()
    assert rcv.stats() == {"effects": 2, "deliveries": 2}


def test_pruned_ids_never_reuse_a_dedupe_key(backend, register, tmp_path):
    """Nothing lost. Attack: prune everything prunable between submits, over and over. A reused
    job id would give a new effect an old key and the receiver would drop it."""
    clock = FakeClock()
    st = backend(clock)
    rcv = receiver.SqliteReceiver(tmp_path / "r.sqlite")
    register("emit", emit_job)
    for n in range(8):
        st.submit("emit", {"target": f"sqlite:{rcv.path}", "n": n}, f"k{n % 2}-{n}")
        assert run(st)
        drain_outbox(st)
        clock.advance(100)
        st.prune(1)
    assert rcv.stats() == {"effects": 8, "deliveries": 8}


def test_concurrent_submits_of_one_key_make_one_job(backend):
    """Effects once. Attack: eight clients submit the same idempotency key at the same moment."""
    stores = [backend() for _ in range(8)]
    gate = threading.Barrier(len(stores))
    out = []

    def go(st):
        gate.wait(timeout=10)
        out.append(st.submit("x", {"a": [1, "é", "\x00"]}, "same"))

    threads = [threading.Thread(target=go, args=(s,)) for s in stores]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)
    assert len(out) == 8
    assert len({jid for jid, _ in out}) == 1 and sum(created for _, created in out) == 1


def test_concurrent_workers_and_dispatchers_on_both_backends(backend, register, tmp_path):
    """Effects once, nothing lost. Attack: four threads, each with its own connection, claim and
    dispatch from one queue with mixed priorities."""
    setup = backend()
    rcv = receiver.SqliteReceiver(tmp_path / "r.sqlite")
    register("emit", emit_job)
    for n in range(30):
        payload = {"target": f"sqlite:{rcv.path}", "n": n}
        setup.submit("emit", payload, f"k{n}", priority=n % 3)
    stores = [backend() for _ in range(4)]
    errors = []

    def go(st, seed):
        try:
            worker.work(st, {}, until_empty=True, seed=seed, max_loops=2000, poll_s=0.005)
        except BaseException as e:  # noqa: B036 - reported by the assert below
            errors.append(e)

    threads = [threading.Thread(target=go, args=(s, i)) for i, s in enumerate(stores)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not errors and not any(t.is_alive() for t in threads)
    assert setup.counts() == {"succeeded": 30}
    assert len(commits(setup)) == 30
    assert rcv.stats() == {"effects": 30, "deliveries": 30}


# ---- rate limits ---------------------------------------------------------------------------
def test_limits_hold_across_seeded_restarts_and_clock_steps(backend):
    """Rate limits kept across restarts. Attack: reopen the store before most calls, ask for
    random token counts, and move time by random steps, some exactly to a refill."""
    clock = FakeClock()
    lim = limits(rpm=20, rpd=300, tpm=2000, burst_requests=5, burst_tokens=600)["fake"]
    r = random.Random(11)
    st = backend(clock)
    calls = []
    for _ in range(250):
        if r.random() < 0.7:
            st.close()
            st = backend(clock)
        tokens = r.randint(1, 600)
        try:
            ratelimit.acquire(st, lim, tokens)
            calls.append((clock.now(), tokens))
        except ratelimit.RateWait as w:
            clock.advance(w.wait * r.choice([0.5, 1.0, 1.0]) + 1e-6)
        clock.advance(r.choice([0.0, 0.1, 1.0]))
    assert len(calls) > 50
    assert ratelimit.audit_calls(calls, lim, eps=1e-6) == []


def test_backward_clock_step_grants_no_extra_budget(backend):
    """Rate limits kept. Attack: empty the bucket, step the wall clock back an hour, restart,
    then step it forward again."""
    clock = FakeClock()
    lim = limits(rpm=10, burst_requests=3)["fake"]
    st = backend(clock)
    for _ in range(3):
        ratelimit.acquire(st, lim, 10)
    for step in (-3600.0, 3600.0):
        clock.advance(step)
        with pytest.raises(ratelimit.RateWait):
            ratelimit.acquire(backend(clock), lim, 10)


def test_budget_survives_sigkill_right_after_reserving(tmp_path):
    """Rate limits kept across restarts. Attack: a process takes the whole burst and SIGKILLs
    itself, and the next process asks for one more."""
    lim = limits(rpm=3, burst_requests=2)["fake"]
    path = tmp_path / "q.sqlite"
    script = (
        "import os, signal, sys\n"
        "from agentqueue import ratelimit\n"
        "from agentqueue.store import Store\n"
        "lim = ratelimit.Limits('fake', 3, 100000, 200000, 2, 4000)\n"
        "st = Store(sys.argv[1])\n"
        "ratelimit.acquire(st, lim, 10); ratelimit.acquire(st, lim, 10)\n"
        "os.kill(os.getpid(), signal.SIGKILL)\n"
    )
    p = subprocess.run([sys.executable, "-c", script, str(path)], timeout=20, check=False)
    assert p.returncode == -signal.SIGKILL
    with pytest.raises(ratelimit.RateWait):
        ratelimit.acquire(Store(path), lim, 10)


def test_pause_and_open_breaker_survive_restart(backend):
    """Rate limits kept across restarts. Attack: a 429 pause, then three server errors, each
    followed by a reopened store."""
    clock = FakeClock()
    lim = limits(breaker_failures=3, breaker_cooldown_s=5.0)["fake"]
    st = backend(clock)
    cid = ratelimit.acquire(st, lim, 10)
    ratelimit.report(st, lim, cid, "rate_limited", {"Retry-After": "40"})
    clock.advance(39)
    with pytest.raises(ratelimit.RateWait):
        ratelimit.acquire(backend(clock), lim, 10)
    clock.advance(2)
    for _ in range(3):
        ratelimit.report(st, lim, ratelimit.acquire(st, lim, 10), "server_error")
    with pytest.raises(ratelimit.RateWait):
        ratelimit.acquire(backend(clock), lim, 10)
    clock.advance(5)
    ratelimit.acquire(backend(clock), lim, 10)  # the one trial call
    with pytest.raises(ratelimit.RateWait):
        ratelimit.acquire(backend(clock), lim, 10)


def test_oversized_call_fails_without_spending_budget(backend):
    """Rate limits kept, nothing lost. Attack: a call that can never fit the token burst."""
    st = backend(FakeClock())
    lim = limits(burst_tokens=100)["fake"]
    with pytest.raises(PermanentError):
        ratelimit.acquire(st, lim, 101)
    assert st.conn.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 0


# ---- found by reading or probing, tests added with the fixes --------------------------------
def test_a_nested_step_is_refused_before_it_can_drop_an_effect(register, tmp_path):
    """Nothing lost. A step inside a step used to reset the outer step's buffered effects."""
    st = Store(tmp_path / "q.sqlite", FakeClock())
    ran = []

    def nested(ctx, payload):
        def outer():
            ctx.emit(f"sqlite:{tmp_path / 'r.sqlite'}", {"x": 1})
            return ctx.step("inner", lambda: ran.append("inner"))

        return ctx.step("outer", outer)

    register("nested", nested)
    jid, _ = st.submit("nested", {}, "k")
    assert run(st)
    job = st.job(jid)
    assert job["state"] == "failed" and "inside another step" in job["last_error"]
    assert not ran and not commits(st)


def test_a_fallback_that_takes_another_path_on_replay_fails_clearly(register, tmp_path):
    """A caught error that does not happen again changes the path. That must not pass silently."""
    st = Store(tmp_path / "q.sqlite", FakeClock())
    tries = []

    def flaky_parse():
        tries.append(1)
        if len(tries) == 1:
            raise ValueError("only the first time")
        return 5

    def fallback(ctx, payload):
        try:
            n = ctx.step("parse", flaky_parse)
        except ValueError:
            n = ctx.step("default", lambda: 0)
        return ctx.step("double", lambda: n * 2)

    register("fallback", fallback)
    jid, _ = st.submit("fallback", {}, "k")
    with pytest.raises(Killed):
        run(st, crash=KillAt("before_finish"))
    job = drive(st, jid)
    assert job["state"] == "failed" and "step order changed" in job["last_error"]


def test_a_saved_step_called_at_another_position_is_refused(register, tmp_path):
    """The gap a failed step leaves must not let a later saved result move into it."""
    st = Store(tmp_path / "q.sqlite", FakeClock())
    path = ["with-gap"]

    def moved(ctx, payload):
        if path[-1] == "with-gap":
            try:
                ctx.step("parse", lambda: int("x"))
            except ValueError:
                pass
        return ctx.step("default", lambda: 0)

    register("moved", moved)
    jid, _ = st.submit("moved", {}, "k")
    with pytest.raises(Killed):
        run(st, crash=KillAt("before_finish"))
    path.append("without-gap")
    job = drive(st, jid)
    assert job["state"] == "failed" and "step order changed" in job["last_error"]


def test_an_error_with_a_lone_surrogate_is_stored(register, tmp_path):
    """A file name with undecodable bytes in an error used to crash the worker loop."""
    st = Store(tmp_path / "q.sqlite", FakeClock())

    def bad(ctx, payload):
        raise PermanentError("cannot read file-\udcff")

    register("bad", bad)
    jid, _ = st.submit("bad", {}, "k")
    assert run(st)
    job = st.job(jid)
    assert job["state"] == "failed" and "cannot read file-\\udcff" in job["last_error"]


@pytest.mark.parametrize("key", ["abc:1:notify:0", "abc:1:café:0"])
def test_keys_that_could_be_sent_before_keep_their_header(key):
    """An upgrade must not change the header of an entry that may already have arrived."""
    assert receiver.header_key(key) == key


@pytest.mark.parametrize("key", ["abc:1:Łódź:0", "abc:1:a\nb:0", "abc:1:\udcff:0"])
def test_other_keys_are_encoded_into_a_legal_header(key):
    sent = receiver.header_key(key)
    assert sent.isascii() and sent.isprintable() and sent.startswith("utf8''")
    assert sent != receiver.header_key(key.replace(":0", ":1"))

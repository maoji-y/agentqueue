"""The Postgres backend behaves like the SQLite one, and stays correct with real concurrency.

SQLite lets one writer in at a time. Postgres does not, so every read that decides a write
needs a row lock. These tests need a server: set AGENTQUEUE_TEST_PG to its URL. Without it
they are skipped, unless AGENTQUEUE_REQUIRE_PG is set (CI sets it).
"""

import gzip
import importlib.util
import json
import os
import secrets
import threading
from pathlib import Path

import pytest
import test_stateful
from helpers import limits, rng
from hypothesis import HealthCheck, settings
from hypothesis.stateful import run_state_machine_as_test

from agentqueue import cli, outbox, ratelimit, receiver, worker
from agentqueue.clock import FakeClock
from agentqueue.errors import PermanentError
from agentqueue.store import IdempotencyConflict, LostLease, Store, open_store

BASE = os.environ.get("AGENTQUEUE_TEST_PG", "postgresql://postgres@127.0.0.1:54329/postgres")
REQUIRED = bool(os.environ.get("AGENTQUEUE_REQUIRE_PG"))
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def url():
    """A fresh schema per test, dropped afterwards."""
    if not (REQUIRED or os.environ.get("AGENTQUEUE_TEST_PG")):
        pytest.skip("set AGENTQUEUE_TEST_PG to run the Postgres tests")
    psycopg = pytest.importorskip("psycopg")
    schema = f"t_{secrets.token_hex(6)}"
    with psycopg.connect(BASE, autocommit=True) as c:
        c.execute(f"CREATE SCHEMA {schema}")
    sep = "&" if "?" in BASE else "?"
    yield f"{BASE}{sep}options=-csearch_path%3D{schema}"
    with psycopg.connect(BASE, autocommit=True) as c:
        c.execute(f"DROP SCHEMA {schema} CASCADE")


def pg(url, clock=None):
    return open_store(url, clock or FakeClock())


def test_open_store_picks_the_backend(url, tmp_path):
    assert type(open_store(tmp_path / "q.sqlite")) is Store
    st = open_store(url)
    assert st.backend == "postgres" and Store(tmp_path / "b.sqlite").backend == "sqlite"


def test_submit_claim_step_finish_and_replay(url, tmp_path):
    st = pg(url)
    jid, created = st.submit("k", {"a": 1}, "key", priority=2)
    assert created and st.submit("k", {"a": 1}, "key") == (jid, False)
    with pytest.raises(IdempotencyConflict):
        st.submit("k", {"a": 2}, "key")
    job = st.claim()
    assert job.id == jid and job.payload == {"a": 1} and job.attempts == 1
    target = f"sqlite:{tmp_path / 'effects.db'}"
    st.commit_step(jid, job.lease_token, "s", {"v": 1}, [], [(target, {"n": 1})])
    assert st.load_steps(jid) == {"s": {"v": 1}} and st.step_names(jid) == ["s"]
    assert outbox.dispatch_once(st, rng()) and outbox.outbox_pending(st) == 0
    assert st.finish(jid, job.lease_token, "succeed", result=1) == "succeeded"
    assert st.all_terminal() and st.counts() == {"succeeded": 1}


def test_priority_order_dead_letters_requeue_and_prune(url):
    st = pg(url)
    low, _ = st.submit("k", {}, "low")
    high, _ = st.submit("k", {}, "high", priority=1)
    job = st.claim()
    assert job.id == high
    st.finish(job.id, job.lease_token, "exhaust", error="boom")
    st.finish(low, st.claim().lease_token, "succeed", result=1)
    assert [r["job_id"] for r in st.dead_letters()] == [high]
    assert st.requeue(high) and st.dead_letters() == []
    st.finish(high, st.claim().lease_token, "succeed", result=1)
    st.submit("k", {}, "newest")
    st.clock.advance(100)
    assert st.prune(10) == 2 and st.counts() == {"queued": 1}


def test_a_dead_worker_loses_its_job_only_when_the_lease_ends(url):
    """Postgres workers may run on other machines, so a pid says nothing. Only the lease does."""
    st = pg(url)
    st.submit("k", {}, "x")
    first = st.claim(lease_s=30)
    st.conn.execute("UPDATE jobs SET owner_pid = ? WHERE id = ?", (999_999_999, first.id))
    assert st.claim() is None
    st.clock.advance(31)
    second = st.claim()
    assert second is not None and second.attempts == 2
    with pytest.raises(LostLease):
        st.commit_step(first.id, first.lease_token, "s", 1, [], [])


def run_threads(n, fn):
    errors = []

    def guard(i):
        try:
            fn(i)
        except BaseException as e:  # surface it in the test, not in the thread
            errors.append(e)

    ts = [threading.Thread(target=guard, args=(i,)) for i in range(n)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout=60)
    assert not errors, errors


def test_concurrent_claims_never_take_the_same_job(url):
    st = pg(url)
    for i in range(80):
        st.submit("k", {}, f"j{i}")
    got = []

    def drain(_):
        s = pg(url, st.clock)
        while (j := s.claim()) is not None:
            got.append(j.id)

    run_threads(6, drain)
    assert sorted(got) == list(range(1, 81))


def test_concurrent_recovery_moves_each_stale_job_once(url):
    """Broken case: two workers see the same expired job and both write a recover move."""
    st = pg(url)
    for i in range(30):
        st.submit("k", {}, f"j{i}")
        st.claim(lease_s=5)
    st.clock.advance(60)
    run_threads(6, lambda _: pg(url, st.clock).claim(lease_s=500))
    rows = st.conn.execute(
        'SELECT job_id, COUNT(*) AS n FROM history WHERE data LIKE \'%"ev": "recover"%\''
        " GROUP BY job_id HAVING COUNT(*) > 1"
    ).fetchall()
    assert rows == []


def test_the_rate_budget_holds_when_workers_race(url):
    """Broken case: two workers read the same bucket level and both spend it."""
    st = pg(url)
    lim = limits(rpm=100, burst_requests=10)["fake"]  # time is frozen: exactly 10 may pass
    passed = []

    def spend(_):
        s = pg(url, st.clock)
        for _i in range(10):
            try:
                passed.append(ratelimit.acquire(s, lim, 1))
            except ratelimit.RateWait:
                pass

    run_threads(8, spend)
    assert len(passed) == 10


def test_concurrent_dispatchers_send_each_entry_once(url, tmp_path):
    st = pg(url)
    target = f"sqlite:{tmp_path / 'effects.db'}"
    st.submit("k", {}, "k")
    job = st.claim()
    st.commit_step(job.id, job.lease_token, "s", 1, [], [(target, i) for i in range(40)])

    def drain(i):
        s = pg(url, st.clock)
        r = rng(i)
        for _ in range(200):
            outbox.dispatch_once(s, r)

    run_threads(5, drain)
    attempts = st.conn.execute("SELECT attempts, state FROM outbox").fetchall()
    assert [(r["attempts"], r["state"]) for r in attempts] == [(1, "sent")] * 40


def test_many_stores_can_create_the_schema_at_once(url):
    run_threads(8, lambda _: pg(url))


def test_heartbeat_renews_the_lease_on_its_own_connection(url):
    st = open_store(url)
    st.submit("k", {}, "x")
    job = st.claim(lease_s=0.3)
    before = st.job(job.id)["lease_until"]
    with worker.Heartbeat(st, job.id, job.lease_token, 0.3):
        threading.Event().wait(0.5)
    assert st.job(job.id)["lease_until"] > before


def test_cli_works_against_a_postgres_url(url, capsys):
    assert cli.main(["submit", "--db", url, "--kind", "nokind", "--key", "a"]) == 0
    assert cli.main(["work", "--db", url, "--until-empty"]) == 0
    assert cli.main(["status", "--db", url]) == 0
    assert "failed     1" in capsys.readouterr().out


def test_the_stateful_machine_holds_on_postgres(url):
    """The same random walk of crashes, lease expiry, late writes and prune as for SQLite. A dead
    pid means nothing here, so every recovery goes through lease expiry."""
    psycopg = pytest.importorskip("psycopg")

    class OnPostgres(test_stateful.QueueMachine):
        def make_store(self):
            self.schema = f"t_{secrets.token_hex(6)}"
            with psycopg.connect(BASE, autocommit=True) as c:
                c.execute(f"CREATE SCHEMA {self.schema}")
            sep = "&" if "?" in BASE else "?"
            return open_store(f"{BASE}{sep}options=-csearch_path%3D{self.schema}", self.clock)

        def teardown(self):
            super().teardown()
            with psycopg.connect(BASE, autocommit=True) as c:
                c.execute(f"DROP SCHEMA {self.schema} CASCADE")

    run_state_machine_as_test(
        OnPostgres,
        settings=settings(
            max_examples=25,
            stateful_step_count=25,
            deadline=None,
            suppress_health_check=list(HealthCheck),
        ),
    )


def test_the_record_lane_runs_on_postgres_and_the_checker_reads_its_logs(url, tmp_path):
    """The same chaos run as for SQLite: real worker processes, SIGKILL, raw logs only."""
    from agentqueue import record
    from agentqueue.fakeprovider import FakeProvider, Faults

    spec = importlib.util.spec_from_file_location(
        "check_history", ROOT / "scripts/check_history.py"
    )
    ch = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ch)
    out = tmp_path / "run"
    with FakeProvider(Faults(latency_s=0.1), seed=1) as fp:
        cfg = record.RunConfig(
            system="agentqueue-pg",
            model="fake-1",
            seed=3,
            jobs=12,
            workers=4,
            upstream=fp.url,
            kill_min_s=0.3,
            kill_max_s=0.8,
            deadline_s=120,
            lease_s=3.0,
            limits={"rpm": 600, "rpd": 100000, "tpm": 200000, "burst_requests": 20},
            pg_url=url,
        )
        res = record.run(cfg, out, progress=lambda *_: None)
    assert res["reason"] == "finished"
    check = ch.check_run(out)
    assert check["ok"], check
    assert check["summary"]["system"] == "agentqueue-pg" and check["summary"]["jobs_finished"] == 12
    meta = json.loads(gzip.open(out / "chaos.jsonl.gz", "rt").readline())
    assert meta["database"].startswith("PostgreSQL") and url not in json.dumps(meta)
    assert ch.find_runs(tmp_path) == [out]
    assert ch.main([str(tmp_path), "--all"]) == 0
    replayed = record.replay(out, kill_every_s=0.5, seed=1)
    assert replayed["result_mismatches"] == [] and replayed["effects"] == 12


def test_a_record_run_refuses_a_database_that_already_has_jobs(url, tmp_path):
    from agentqueue import record

    open_store(url).submit("k", {}, "old")
    cfg = record.RunConfig(system="agentqueue-pg", model="m", seed=1, jobs=1, pg_url=url)
    with pytest.raises(ValueError, match="already holds jobs"):
        record.run(cfg, tmp_path / "run", progress=lambda *_: None)


def test_a_nul_byte_in_an_error_does_not_poison_the_job_or_the_outbox(url, monkeypatch):
    # Postgres rejects NUL in TEXT. A binary error page must not wedge the dispatcher or a job.
    st = pg(url)
    jid, _ = st.submit("k", {}, "a")
    jb = st.claim()
    st.commit_step(jid, jb.lease_token, "s", 1, [], [("sqlite:unused", 1)])
    assert st.finish(jid, jb.lease_token, "fail", error="bad\x00body") == "failed"
    assert st.job(jid)["last_error"] == "bad\\0body"

    def refuses(target, key, payload):
        raise PermanentError("HTTP 400: \x00\x00")

    monkeypatch.setattr(receiver, "send", refuses)
    assert outbox.dispatch_once(st, rng())
    [dead] = outbox.outbox_dead(st)
    assert "HTTP 400" in dead["last_error"]


def test_submit_survives_a_prune_between_its_insert_and_its_read(url):
    clock = FakeClock()
    st, other = pg(url, clock), pg(url, clock)
    old, _ = st.submit("k", {}, "a")
    st.submit("k", {}, "newest")  # prune never takes the highest id
    jb = st.claim()
    st.finish(old, jb.lease_token, "succeed", result=1)
    clock.advance(100)
    real = st.conn.execute
    pruned = []

    def execute(sql, parameters=()):
        if sql.startswith("SELECT id, kind, payload") and not pruned:
            pruned.append(other.prune(10))
        return real(sql, parameters)

    st.conn.execute = execute
    new, created = st.submit("k", {}, "a")
    assert pruned == [1] and created and new != old


def test_opening_a_store_does_not_wait_for_writers(url):
    st = pg(url)
    st.submit("k", {}, "a")
    done = threading.Event()
    with st.tx() as c:
        c.execute("UPDATE jobs SET priority = priority")
        opener = threading.Thread(target=lambda: (pg(url).close(), done.set()), daemon=True)
        opener.start()
        returned = done.wait(5)
    opener.join(timeout=10)
    assert returned, "opening an existing store took table locks"

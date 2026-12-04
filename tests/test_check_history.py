"""The history checker finds each kind of violation in hand-made logs, and passes a real run."""

import gzip
import importlib.util
import json
from pathlib import Path

from helpers import limits, make_store, rng

import agentqueue.examples  # noqa: F401
from agentqueue import outbox, worker
from agentqueue.fakeprovider import FakeProvider

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "check_history", ROOT / "scripts" / "check_history.py"
)
ch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ch)


def ev(event, job, seq=0, t=0.0, **data):
    return {"seq": seq, "t": t, "event": event, "job_id": job, "data": data}


def good_job(job):
    return [
        ev("submit", job, key=f"k{job}", kind="x"),
        ev("move", job, **{"from": "queued", "to": "running", "ev": "claim"}),
        ev("step_commit", job, name="a", seq=0, hash="h1"),
        ev("move", job, **{"from": "running", "to": "succeeded", "ev": "succeed"}),
    ]


def test_clean_history_passes():
    h = good_job(1) + good_job(2)
    assert ch.check_jobs_end_once(h, 2) == []
    assert ch.check_replay(h) == []


def test_a_job_that_ends_twice_is_caught():
    h = good_job(1)
    h += [
        ev("move", 1, **{"from": "succeeded", "to": "running", "ev": "claim"}),
        ev("move", 1, **{"from": "running", "to": "succeeded", "ev": "succeed"}),
    ]
    assert any("ended 2 times" in v for v in ch.check_jobs_end_once(h, 1))


def test_a_job_that_never_ends_is_caught():
    h = good_job(1)[:2]
    assert any("ended 0 times" in v for v in ch.check_jobs_end_once(h, 1))


def test_a_requeue_makes_a_second_end_legal():
    h = good_job(1)
    h[-1] = ev("move", 1, **{"from": "running", "to": "dead", "ev": "exhaust"})
    h += [
        ev("move", 1, **{"from": "dead", "to": "queued", "ev": "requeue"}),
        ev("move", 1, **{"from": "queued", "to": "running", "ev": "claim"}),
        ev("move", 1, **{"from": "running", "to": "succeeded", "ev": "succeed"}),
    ]
    assert ch.check_jobs_end_once(h, 1) == []


def test_a_broken_move_chain_is_caught():
    h = good_job(1)
    h[3] = ev("move", 1, **{"from": "waiting", "to": "succeeded", "ev": "succeed"})
    assert any("but it was in" in v for v in ch.check_jobs_end_once(h, 1))


def test_a_missing_job_is_caught():
    assert any("planned 3" in v for v in ch.check_jobs_end_once(good_job(1), 3))


def test_an_effect_applied_twice_is_caught_by_key_and_by_job():
    r = [{"key": "s:1:send:0", "job": 1, "applied": True}] * 2
    assert len(ch.check_effects(r)) == 2  # once by key, once by job
    keyless = [{"key": None, "job": 5, "applied": True}] * 2
    assert any("job 5" in v for v in ch.check_effects(keyless))


def test_a_deduped_redelivery_is_fine():
    r = [
        {"key": "k", "job": 1, "applied": True},
        {"key": "k", "job": 1, "applied": False},
        {"key": "k", "job": 1, "applied": False},
    ]
    assert ch.check_effects(r) == []


def test_rate_window_violation_is_caught():
    reqs = [{"t": i * 0.1, "tokens": 10} for i in range(50)]
    assert ch.check_rate(reqs, {"rpm": 40}) and not ch.check_rate(reqs, {"rpm": 50})
    assert ch.check_rate(reqs, {"tpm": 400}) and not ch.check_rate(reqs, {"tpm": 500})
    assert ch.check_rate(reqs, {"rpd": 49})


def test_rate_window_only_counts_the_window():
    reqs = [{"t": i * 3.0, "tokens": 1} for i in range(40)]  # 20 per minute
    assert ch.check_rate(reqs, {"rpm": 20}) == []


def test_a_changed_replay_result_is_caught():
    h = good_job(1)
    h.insert(3, ev("step_replay", 1, name="a", hash="DIFFERENT"))
    assert any("DIFFERENT" in v for v in ch.check_replay(h))


def write(path, rows):
    with gzip.open(path, "wt") as f:
        f.write("".join(json.dumps(r) + "\n" for r in rows))


def test_a_real_run_passes_and_a_tampered_copy_fails(tmp_path):
    with FakeProvider() as fp:
        st = make_store(tmp_path)
        for i in range(3):
            st.submit(
                "send_email", {"topic": "t", "to": "x", "target": f"sqlite:{tmp_path}/r"}, f"k{i}"
            )
        lim = limits(url=fp.url)
        for _ in range(3):
            worker.run_once(st, lim, rng())
        while outbox.dispatch_once(st, rng()):
            pass
    rows = st.conn.execute("SELECT * FROM history ORDER BY seq").fetchall()
    hist = [
        {
            "seq": r["seq"],
            "t": r["t"],
            "event": r["event"],
            "job_id": r["job_id"],
            "data": json.loads(r["data"]),
        }
        for r in rows
    ]
    run = tmp_path / "run"
    run.mkdir()
    write(run / "history.jsonl.gz", hist)
    write(
        run / "chaos.jsonl.gz",
        [{"event": "meta", "system": "agentqueue", "jobs": 3, "limits": {"rpm": 600}}],
    )
    write(
        run / "receiver.jsonl.gz",
        [{"key": f"k{i}", "job": i, "applied": True} for i in range(3)],
    )
    write(
        run / "provider.jsonl.gz",
        [{"t": float(i), "tokens": 10, "prompt_hash": str(i), "completed": True} for i in range(6)],
    )
    res = ch.check_run(run)
    assert res["ok"], res
    # Tamper: a step result that changes on replay.
    hist.append(
        {
            "seq": 999,
            "t": 0,
            "event": "step_replay",
            "job_id": 1,
            "data": {"name": "draft", "hash": "bad"},
        }
    )
    write(run / "history.jsonl.gz", hist)
    assert not ch.check_run(run)["ok"]
    assert ch.main([str(run)]) == 1


def test_missing_logs_are_reported_not_passed(tmp_path):
    write(tmp_path / "chaos.jsonl.gz", [{"event": "meta", "system": "agentqueue", "jobs": 1}])
    res = ch.check_run(tmp_path)
    assert not res["ok"] and "jobs_end_once" in res["skipped"]

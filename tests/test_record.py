"""The record lane end to end, with the fake provider standing in for Ollama."""

import gzip
import importlib.util
import json
from pathlib import Path

import pytest

from agentqueue import record
from agentqueue.fakeprovider import FakeProvider, Faults

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "check_history", ROOT / "scripts" / "check_history.py"
)
ch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ch)


def cfg(system, upstream, **kw):
    base = dict(
        system=system,
        model="fake-1",
        seed=3,
        jobs=8,
        upstream=upstream,
        kill_min_s=0.2,
        kill_max_s=0.6,
        deadline_s=120,
        quiet_s=4,
        limits={"rpm": 600, "rpd": 100000, "tpm": 200000, "burst_requests": 20},
    )
    base.update(kw)
    return record.RunConfig(**base)


def test_tickets_are_deterministic_and_synthetic():
    a, b = record.make_tickets(5, 0), record.make_tickets(5, 0)
    assert a == b and len(set(a)) == 5 and record.make_tickets(5, 1) != a
    assert all(t.startswith("Customer 10") for t in a)


@pytest.fixture(scope="module")
def upstream():
    with FakeProvider(Faults(latency_s=0.1), seed=1) as fp:
        yield fp.url


@pytest.fixture(scope="module")
def aq_run(upstream, tmp_path_factory):
    out = tmp_path_factory.mktemp("rec") / "aq"
    res = record.run(cfg("agentqueue", upstream), out, progress=lambda *_: None)
    return out, res


def test_agentqueue_run_finishes_and_the_checker_passes(aq_run):
    out, res = aq_run
    assert res["reason"] == "finished"
    check = ch.check_run(out)
    assert check["ok"], check
    s = check["summary"]
    assert s["jobs_finished"] == 8 and s["duplicate_effects"] == 0
    for name in ("chaos", "receiver", "provider", "history", "cache"):
        assert (out / f"{name}.jsonl.gz").exists()


def test_the_run_wrote_the_model_and_limits_into_the_meta_line(aq_run):
    out, _ = aq_run
    meta = json.loads(gzip.open(out / "chaos.jsonl.gz", "rt").readline())
    assert meta["event"] == "meta" and meta["system"] == "agentqueue"
    assert meta["limits"]["rpm"] == 600 and meta["model"] == "fake-1"


def test_replay_reproduces_every_result_offline(aq_run):
    out, _ = aq_run
    res = record.replay(out, kill_every_s=0.5, seed=1)
    assert res["result_mismatches"] == [] and res["duplicate_effects"] == 0
    assert res["effects"] == 8


def test_replay_notices_a_changed_result(aq_run, tmp_path):
    out, _ = aq_run
    bad = tmp_path / "bad"
    bad.mkdir()
    for f in out.iterdir():
        (bad / f.name).write_bytes(f.read_bytes())
    results = json.loads((bad / "results.json").read_text())
    results["1"]["result"]["label"] = "tampered"
    (bad / "results.json").write_text(json.dumps(results))
    assert record.replay(bad, kill_every_s=0.5)["result_mismatches"] == [1]


def test_naive_loop_runs_the_same_workload(upstream, tmp_path):
    out = tmp_path / "naive"
    res = record.run(cfg("naive", upstream), out, progress=lambda *_: None)
    assert res["reason"] == "finished"
    check = ch.check_run(out)
    assert check["summary"]["system"] == "naive" and check["summary"]["jobs_finished"] == 8


def test_huey_runs_the_same_workload(upstream, tmp_path):
    pytest.importorskip("huey")
    out = tmp_path / "huey"
    res = record.run(cfg("huey", upstream), out, progress=lambda *_: None)
    check = ch.check_run(out)
    assert res["reason"] == "finished" and check["summary"]["system"] == "huey"
    assert check["summary"]["jobs_finished"] <= 8  # huey may lose a task that died with its worker


def test_cli_record_run_accepts_every_flag_the_workflow_passes():
    """The record workflow calls `record run` with these flags; the parser must know them all."""
    from agentqueue.cli import build_parser

    a = build_parser().parse_args(
        [
            "record",
            "run",
            "--system",
            "agentqueue",
            "--model",
            "m",
            "--seed",
            "1",
            "--jobs",
            "5",
            "--workers",
            "2",
            "--kill-min",
            "20",
            "--kill-max",
            "60",
            "--rpm",
            "30",
            "--deadline",
            "100",
            "--quiet",
            "60",
            "--out",
            "x",
        ]
    )
    assert a.send_latency == 0.4

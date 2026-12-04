"""Counting outcomes from raw logs, and the paired test."""

import gzip
import json

import pytest

from agentqueue import record_report as rr


def _write(path, rows, gz=False):
    text = "".join(json.dumps(r) + "\n" for r in rows)
    if gz:
        with gzip.open(path.with_name(path.name + ".gz"), "wt") as f:
            f.write(text)
    else:
        path.write_text(text)


def make_run(root, system, model, seed, deliveries, requests, kills=2, reason="finished", jobs=3):
    d = root / "r1" / system / model.replace(":", "_") / f"seed{seed}"
    d.mkdir(parents=True)
    chaos = [
        {
            "event": "meta",
            "system": system,
            "model": model,
            "seed": seed,
            "jobs": jobs,
            "upstream": {"version": "9.9"},
        },
        *({"event": "kill", "t": i} for i in range(kills)),
        {"event": "end", "reason": reason, "wall_s": 100.0},
    ]
    _write(d / "chaos.jsonl", chaos, gz=True)
    _write(d / "receiver.jsonl", deliveries)
    _write(d / "provider.jsonl", requests, gz=True)
    return d


def ev(job, applied=True):
    return {"job": job, "applied": applied, "key": None}


def req(job, h):
    return {"job": job, "prompt_hash": h, "status": 200}


def test_counts_duplicates_missing_redeliveries_and_repeats(tmp_path):
    d = make_run(
        tmp_path,
        "naive",
        "m:1",
        1,
        deliveries=[ev(0), ev(0), ev(1), ev(1, applied=False)],
        requests=[req(0, "a"), req(0, "a"), req(1, "b"), req(1, "b"), req(1, "b")],
        kills=4,
    )
    m = rr.run_metrics(d)
    assert m["duplicate_effects"] == 1  # job 0 applied twice
    assert m["missing_effects"] == 1  # job 2 never applied
    assert m["redeliveries"] == 1
    assert m["completion_rate"] == pytest.approx(2 / 3)
    assert m["model_requests"] == 5 and m["repeated_calls"] == 3
    assert m["kills"] == 4 and m["duplicates_per_kill"] == 0.25 and m["repeated_per_kill"] == 0.75
    assert m["finished"] is True and m["wall_s"] == 100.0 and m["upstream"] == {"version": "9.9"}


def test_a_run_with_no_kills_has_no_per_kill_rate(tmp_path):
    d = make_run(tmp_path, "huey", "m:1", 1, [ev(0)], [req(0, "a")], kills=0)
    m = rr.run_metrics(d)
    assert m["duplicates_per_kill"] is None and m["repeated_per_kill"] is None


def test_a_deduped_agentqueue_run_has_zero_duplicates(tmp_path):
    d = make_run(
        tmp_path,
        "agentqueue",
        "m:1",
        1,
        [ev(0), ev(0, applied=False), ev(1), ev(2)],
        [req(0, "a"), req(1, "b"), req(2, "c")],
    )
    m = rr.run_metrics(d)
    assert m["duplicate_effects"] == 0 and m["redeliveries"] == 1 and m["missing_effects"] == 0


def test_sign_flip_p_matches_hand_counts():
    assert rr.sign_flip_p([1.0, 1.0, 1.0]) == pytest.approx(2 / 8)
    assert rr.sign_flip_p([1.0] * 6) == pytest.approx(2 / 64)
    assert rr.sign_flip_p([1.0, -1.0]) == 1.0
    assert rr.sign_flip_p([0.0, 0.0]) == 1.0 and rr.sign_flip_p([]) == 1.0
    assert rr.sign_flip_p([3.0, -1.0, -1.0]) == 1.0  # every sign pattern sums at least as far as 1
    assert rr.sign_flip_p([3.0, 1.0, 1.0]) == pytest.approx(2 / 8)


def _grid(tmp_path):
    for model in ("m:1", "m:2"):
        for seed in (1, 2, 3):
            make_run(tmp_path, "agentqueue", model, seed, [ev(0), ev(1), ev(2)], [req(0, "a")])
            make_run(
                tmp_path,
                "naive",
                model,
                seed,
                [ev(0), ev(0), ev(1), ev(2)],
                [req(0, "a"), req(0, "a"), req(1, "b")],
            )
    return tmp_path


def test_aggregate_and_paired_over_a_small_grid(tmp_path):
    root = _grid(tmp_path)
    data = rr.load("r1", root)
    assert data["models"] == ["m:1", "m:2"] and data["seeds"] == [1, 2, 3]
    aq = data["table"][("m:1", "agentqueue")]
    nv = data["table"][("m:1", "naive")]
    assert aq["duplicate_effects"]["mean"] == 0 and nv["duplicate_effects"]["mean"] == 1
    assert nv["n_runs"] == 3 and nv["totals"]["duplicate_effects"] == 3
    p = next(x for x in data["paired"] if x["metric"] == "duplicate_effects")
    assert p["other"] == "naive" and p["pairs"] == 6 and p["mean_difference"] == 1.0
    assert p["p"] == pytest.approx(2 / 64)
    assert {x["metric"] for x in data["paired"]} == set(rr.PAIRED_METRICS)


def test_tables_render_with_intervals_and_labels(tmp_path):
    data = rr.load("r1", _grid(tmp_path))
    table = rr.render_table(data)
    assert table.startswith("| Model | System |")
    assert "naive retry loop" in table and "(same on every seed)" in table
    paired = rr.render_paired(data)
    assert "duplicate effects per run, naive retry loop minus agentqueue over 6" in paired
    assert "exact sign-flip p = 0.031" in paired
    assert "100.0% (same on every seed)" in table
    meta = rr.render_meta(data)
    assert "Run `r1`" in meta and "Ollama 9.9" in meta and "2 models" in meta


def test_no_runs_renders_a_pointer_not_a_crash(tmp_path):
    assert rr.load(None, tmp_path) is None
    assert "No recorded runs yet" in rr.render_table(None)
    assert rr.render_paired(None) == "" and "No recorded runs" in rr.render_meta(None)


def test_unfinished_runs_without_kills_are_left_out(tmp_path):
    make_run(tmp_path, "naive", "m:1", 1, [], [], kills=0, reason="deadline")
    assert rr.load("r1", tmp_path) is None


def test_latest_run_id_picks_the_highest_main_number(tmp_path):
    for name in ("main-2", "main-10", "smoke-1"):
        d = tmp_path / name / "naive" / "m" / "seed1"
        d.mkdir(parents=True)
        (d / "chaos.jsonl").write_text("{}\n")
    assert rr.latest_run_id(tmp_path) == "main-10"


def test_committed_smoke_run_is_counted(tmp_path):
    data = rr.load("smoke-1")
    assert data is not None
    systems = {s for (_, s) in data["table"]}
    assert systems == {"agentqueue", "naive", "huey"}
    assert data["table"][("qwen2.5:1.5b", "agentqueue")]["totals"]["duplicate_effects"] == 0

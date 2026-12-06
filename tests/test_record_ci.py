"""The request validator and the artifact collector used by the record workflow."""

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("record_ci", ROOT / "scripts" / "record_ci.py")
rc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rc)

GOOD = {"run_id": "r1", "models": ["qwen2.5:1.5b", "llama3.2:1b"], "seeds": [1, 2, 3]}


def test_plan_builds_the_full_matrix():
    p = rc.plan(GOOD)
    assert len(p["matrix"]["include"]) == 2 * 3 * 3
    first = p["matrix"]["include"][0]
    assert first == {
        "system": "agentqueue",
        "model": "qwen2.5:1.5b",
        "slug": "qwen2_5_1_5b",
        "seed": 1,
    }
    assert p["options"]["jobs"] == 200 and p["options"]["kill_min_s"] == 20


@pytest.mark.parametrize(
    "change",
    [
        {"run_id": "bad id; rm -rf /"},
        {"models": ["x$(whoami)"]},
        {"models": []},
        {"seeds": ["1"]},
        {"systems": ["celery"]},
        {"jobs": -5},
        {"rpm": "fast"},
    ],
)
def test_plan_rejects_values_that_could_reach_a_shell(change):
    with pytest.raises(ValueError):
        rc.plan({**GOOD, **change})


def test_the_committed_request_is_valid():
    rc.plan(json.loads((ROOT / "record" / "request.json").read_text()))


def test_collect_files_runs_by_their_meta_line(tmp_path):
    art = tmp_path / "artifacts" / "record-agentqueue-m-seed1"
    art.mkdir(parents=True)
    (art / "chaos.jsonl").write_text(
        json.dumps({"event": "meta", "system": "agentqueue", "model": "qwen2.5:1.5b", "seed": 1})
        + "\n"
    )
    (art / "job-status.json").write_text('{"status": "success"}')
    broken = tmp_path / "artifacts" / "record-naive-m-seed1"
    broken.mkdir()
    (broken / "job-status.json").write_text('{"status": "failure"}')
    out = tmp_path / "out"
    status = rc.collect(tmp_path / "artifacts", out, "r1")
    assert (out / "r1" / "agentqueue" / "qwen2_5_1_5b" / "seed1" / "chaos.jsonl").exists()
    assert len(status["runs"]) == 1 and status["failed"][0]["artifact"] == "record-naive-m-seed1"
    assert (out / "r1" / "status.json").exists()


@pytest.mark.parametrize("event", ["push", "workflow_dispatch"])
def test_collect_replaces_a_filed_run_id_only_when_started_by_hand(tmp_path, monkeypatch, event):
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    out = tmp_path / "out"
    (out / "r1").mkdir(parents=True)
    (out / "r1" / "status.json").write_text('{"run_id": "r1", "runs": [], "failed": []}')
    art = tmp_path / "artifacts" / "record-agentqueue-m-seed1"
    art.mkdir(parents=True)
    (art / "chaos.jsonl").write_text(
        json.dumps({"event": "meta", "system": "agentqueue", "model": "qwen2.5:1.5b", "seed": 1})
        + "\n"
    )
    status = rc.collect(tmp_path / "artifacts", out, "r1")
    filed = sorted(p.name for p in (out / "r1").iterdir())
    if event == "push":
        assert status["skipped"] == "r1 is already filed"
        assert filed == ["status.json"]
        assert (out / "r1" / "status.json").read_text().startswith('{"run_id": "r1", "runs": []')
    else:
        assert "skipped" not in status and filed == ["agentqueue", "status.json"]

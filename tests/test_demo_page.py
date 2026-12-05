"""The in-browser demo: the glue runs under CPython here, and the page has what it promises."""

import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("demo_glue", ROOT / "docs/demo/demo_glue.py")
glue = importlib.util.module_from_spec(spec)
spec.loader.exec_module(glue)


def fresh():
    return glue.Demo()


def snap(d):
    return json.loads(d.snapshot())


def test_five_jobs_run_clean_without_a_crash():
    d = fresh()
    d.work(10)
    s = snap(d)
    assert [j["state"] for j in s["jobs"]] == ["succeeded"] * 5
    assert (s["model_calls"], s["effects"], s["deliveries"]) == (10, 5, 5)
    assert not any("SKIPPED" in line for line in s["log"])


def test_a_crash_after_a_saved_step_is_replayed_without_redoing_that_step():
    """Broken case: a restart that starts the job over would call the model for step one again."""
    d = fresh()
    d.arm_crash("after_step_commit")
    d.work(10)
    assert any("WORKER KILLED" in line for line in snap(d)["log"])
    d.expire_leases()
    d.work(10)
    s = snap(d)
    assert [j["state"] for j in s["jobs"]] == ["succeeded"] * 5
    assert any("'summarize' SKIPPED" in line for line in s["log"])
    assert s["model_calls"] == 10  # nothing was paid for twice
    assert (s["effects"], s["deliveries"]) == (5, 5)
    assert s["jobs"][0]["attempts"] == 2


def test_a_crash_while_a_step_runs_costs_one_repeated_call():
    d = fresh()
    d.arm_crash("after_step_fn")
    d.work(10)
    d.expire_leases()
    d.work(10)
    s = snap(d)
    assert s["model_calls"] == 11
    assert s["effects"] == 5


def test_a_crash_after_a_send_delivers_twice_and_applies_once():
    d = fresh()
    d.arm_crash("dispatch_after_send")
    d.work(10)
    assert any("DISPATCHER KILLED" in line for line in snap(d)["log"])
    d.expire_leases()
    d.work(10)
    s = snap(d)
    assert s["deliveries"] == 6 and s["effects"] == 5


def test_an_unknown_crash_point_is_refused():
    with pytest.raises(ValueError):
        fresh().arm_crash("nowhere")


def test_reset_gives_a_fresh_queue():
    glue.reset()
    glue.call("work", 10)
    s = json.loads(glue.reset())
    assert [j["state"] for j in s["jobs"]] == ["queued"] * 5 and s["effects"] == 0


def test_the_page_loads_the_wheel_and_pyodide_from_the_same_site_and_has_every_control():
    html = (ROOT / "docs/demo/index.html").read_text()
    for needle in ("agentqueue.whl", "demo_glue.py", "pyodide.mjs", "loadPyodide"):
        assert needle in html
    for control in ("work1", "workAll", "crash", "expire", "reset", "point"):
        assert f'id="{control}"' in html
    assert "cdn." not in html  # no third-party script at run time
    assert "demo.svg" in html  # the fallback recording
    assert re.search(r'<html lang="en">', html)


def test_the_page_takes_no_script_location_from_the_url():
    """A ?pyodide= parameter let a link run any host's JavaScript on this origin."""
    page = (ROOT / "docs/demo/index.html").read_text()
    assert "location.search" not in page and "URLSearchParams" not in page

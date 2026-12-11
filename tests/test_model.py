"""The explicit-state model in spec/check.py: the protocol holds, and broken variants do not.

The two broken variants matter as much as the good one. A checker that never reports a
violation proves nothing.
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("model_check", ROOT / "spec/check.py")
model = importlib.util.module_from_spec(spec)
sys.modules["model_check"] = model
spec.loader.exec_module(model)

# Small enough for the test run. The committed results use the full bounds.
SMALL = {"steps": 2, "max_attempts": 3, "max_crashes": 1, "max_stalls": 1}


def test_the_protocol_as_built_holds_every_invariant():
    r = model.check(model.Config(**SMALL))
    assert r.violation is None, (r.violation, r.trace)
    assert r.states > 1000


def test_without_dedupe_a_crash_between_send_and_mark_applies_an_effect_twice():
    r = model.check(model.Config(**SMALL, dedupe=False))
    assert r.violation == "an effect was applied twice"
    text = " | ".join(r.trace)
    assert "sends effect 1" in text and "again" in text
    # breadth first search gives a shortest counterexample
    assert len(r.trace) <= 10


def test_without_the_atomic_outbox_a_crash_loses_an_effect():
    r = model.check(model.Config(**SMALL, atomic_outbox=False))
    assert r.violation == "a saved step has no outbox entry, so its effect is lost"
    assert any("dies" in line for line in r.trace)


def test_a_job_that_nothing_can_finish_is_reported():
    # With recovery switched off, a dead worker's job stays running for ever.
    r = model.check(model.Config(**SMALL, recover=False))
    assert r.violation == "no path leads to a finished job with every effect sent"


def test_the_model_uses_the_transition_table_of_the_code():
    from agentqueue.states import next_state

    for state, event in model.USED_TRANSITIONS:
        assert next_state(state, event)


@pytest.mark.parametrize("name", ["as built", "no dedupe", "no atomic outbox"])
def test_committed_results_name_every_configuration(name):
    data = json.loads((ROOT / "results/model.json").read_text())
    got = {c["name"]: c for c in data["configs"]}[name]
    assert got["bounds"]["workers"] == 2 and got["bounds"]["steps"] == 3
    assert (got["violation"] is None) == (name == "as built")


def test_the_readme_section_comes_from_the_results_file():
    from agentqueue import report

    data = json.loads((ROOT / "results/model.json").read_text())
    text = report.render_model(data)
    built = data["configs"][0]
    assert f"{built['states']:,}" in text
    dup = next(c for c in data["configs"] if c["name"] == "no dedupe")
    for n, line in enumerate(dup["trace"], 1):
        assert f"{n}. {line[0].upper()}{line[1:]}." in text
    assert "`AgentQueue.cfg`" in text and "`NoDedupe.cfg`" in text
    assert "`NoDoubleEffect`" in text
    for left_out in ("retries", "permanent failure", "requeue", "failed sends", "prune"):
        assert left_out in text and left_out in model.__doc__, left_out
    assert "every state of that model" in text
    assert text in (ROOT / "README.md").read_text()

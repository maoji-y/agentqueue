"""Every case in evals/cases.jsonl moves the state machine the way the case says."""

import json
from pathlib import Path

import pytest

from agentqueue.states import BadTransition, next_state

ROOT = Path(__file__).resolve().parents[1]
CASES = [
    json.loads(line)
    for line in (ROOT / "evals" / "cases.jsonl").read_text().splitlines()
    if line.strip()
]


def test_there_are_five_to_ten_cases():
    assert 5 <= len(CASES) <= 10
    assert len({c["id"] for c in CASES}) == len(CASES)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["id"])
def test_case(case):
    if case["expect"] == "BadTransition":
        with pytest.raises(BadTransition):
            next_state(case["state"], case["event"])
    else:
        assert next_state(case["state"], case["event"]) == case["expect"]

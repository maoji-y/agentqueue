"""Property tests for the pure parts: duration parsing, backoff, hashing, the state table and
the token buckets. Hypothesis picks the inputs."""

import importlib.util
import random
from pathlib import Path

import pytest
from helpers import make_store
from hypothesis import given, settings
from hypothesis import strategies as st

from agentqueue import ratelimit
from agentqueue.errors import backoff
from agentqueue.ratelimit import Limits, RateWait, audit_calls, parse_duration
from agentqueue.states import STATES, TRANSITIONS, BadTransition, next_state
from agentqueue.store import IdempotencyConflict, result_hash

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "check_history", ROOT / "scripts" / "check_history.py"
)
ch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ch)


@given(st.floats(min_value=0, max_value=1e6, allow_nan=False))
def test_a_plain_number_parses_to_itself(x):
    assert parse_duration(repr(x)) == pytest.approx(x)


@given(st.floats(min_value=-1e6, max_value=-1e-6, allow_nan=False))
def test_a_negative_wait_is_clamped_to_zero(x):
    assert parse_duration(repr(x)) == 0.0


@given(st.text(max_size=30))
def test_parse_duration_never_raises(s):
    out = parse_duration(s)
    assert out is None or out >= 0.0


@given(
    st.integers(0, 3),
    st.integers(0, 3),
    st.integers(0, 59),
    st.integers(0, 999),
)
def test_compound_durations_add_up(h, m, s, ms):
    text = f"{h}h{m}m{s}s{ms}ms"
    assert parse_duration(text) == pytest.approx(h * 3600 + m * 60 + s + ms / 1000)


@given(st.integers(1, 200), st.integers(0, 2**30), st.floats(0.01, 5), st.floats(0.01, 100))
def test_backoff_stays_inside_zero_and_cap(attempt, seed, base, cap):
    d = backoff(attempt, random.Random(seed), base=base, cap=cap)
    assert 0.0 <= d <= cap


@given(st.dictionaries(st.text(max_size=5), st.integers(), max_size=6))
def test_result_hash_ignores_key_order(d):
    shuffled = dict(reversed(list(d.items())))
    assert result_hash(d) == result_hash(shuffled)


@given(st.sampled_from(STATES), st.text(max_size=8))
def test_state_table_is_total_on_listed_pairs_and_strict_elsewhere(state, event):
    if (state, event) in TRANSITIONS:
        assert next_state(state, event) in STATES
    else:
        with pytest.raises(BadTransition):
            next_state(state, event)


def make_limits(rpm, tpm, rpd):
    return Limits(
        provider="p",
        rpm=rpm,
        rpd=rpd,
        tpm=tpm,
        burst_requests=max(1, rpm // 4),
        burst_tokens=max(1, tpm // 4),
        burst_day=max(1, rpd // 2),
    )


@settings(max_examples=60, deadline=None)
@given(
    rpm=st.integers(4, 60),
    steps=st.lists(
        st.tuples(st.floats(0, 8, allow_nan=False), st.integers(1, 400)), min_size=5, max_size=120
    ),
)
def test_accepted_calls_never_break_a_window(tmp_path_factory, rpm, steps):
    """Whatever the arrival pattern, the calls the buckets let through pass both audits: the
    runner's own audit, and the independent checker that reads only the request times."""
    store = make_store(tmp_path_factory.mktemp("rl"))
    lim = make_limits(rpm, tpm=2000, rpd=2000)
    accepted = []
    for gap, tokens in steps:
        store.clock.advance(gap)
        try:
            ratelimit.acquire(store, lim, min(tokens, lim.burst_tokens))
        except RateWait:
            continue
        accepted.append((store.clock.now(), min(tokens, lim.burst_tokens)))
    assert audit_calls(accepted, lim) == []
    reqs = [{"t": t, "tokens": k} for t, k in accepted]
    assert ch.check_rate(reqs, {"rpm": lim.rpm, "tpm": lim.tpm, "rpd": lim.rpd}, slack=0.0) == []


@settings(max_examples=40, deadline=None)
@given(
    payload=st.dictionaries(st.text(max_size=4), st.integers(), max_size=4),
    key=st.text(min_size=1, max_size=6),
)
def test_submit_with_the_same_key_returns_the_same_job(tmp_path_factory, payload, key):
    store = make_store(tmp_path_factory.mktemp("sub"))
    a, created = store.submit("k", payload, key)
    b, again = store.submit("k", dict(reversed(list(payload.items()))), key)
    assert created and not again and a == b
    with pytest.raises(IdempotencyConflict):
        store.submit("other-kind", payload, key)

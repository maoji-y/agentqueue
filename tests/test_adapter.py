"""The OpenAI-compatible adapter: live, record and replay modes against a local fake server."""

import gzip
import json

import pytest
from helpers import limits, make_store, rng

from agentqueue import adapter, worker
from agentqueue.fakeprovider import FakeProvider


@worker.job("t_ask")
def ask(ctx, payload):
    return ctx.step("q", lambda: ctx.model(payload["prompt"], max_tokens=payload.get("max", 16)))


def run(st, lim, prompt="hello", key="k"):
    jid, _ = st.submit("t_ask", {"prompt": prompt}, key)
    worker.run_once(st, lim, rng())
    return st.job(jid)


def test_request_carries_model_temperature_and_seed(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENTQUEUE_MODEL_MODE", raising=False)
    with FakeProvider() as fp:
        st = make_store(tmp_path)
        lim = limits(url=fp.url, model="qwen2.5:1.5b", temperature=0.0, seed=7)
        row = run(st, lim)
        assert row["state"] == "succeeded"
        body = fp.last_body
    assert body["model"] == "qwen2.5:1.5b"
    assert body["temperature"] == 0.0 and body["seed"] == 7
    assert body["messages"] == [{"role": "user", "content": "hello"}]


def test_provider_token_count_is_logged_next_to_the_estimate(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENTQUEUE_MODEL_MODE", raising=False)
    with FakeProvider() as fp:
        st = make_store(tmp_path)
        run(st, limits(url=fp.url))
    row = st.conn.execute("SELECT tokens, provider_tokens FROM calls").fetchone()
    assert row["provider_tokens"] and row["provider_tokens"] > 0 and row["tokens"] > 0


def test_record_then_replay_needs_no_server_and_no_budget(tmp_path, monkeypatch):
    """Broken case: replay quietly calls the network, so a number cannot be rerun offline."""
    cache = tmp_path / "cache.jsonl"
    monkeypatch.setenv("AGENTQUEUE_CACHE", str(cache))
    with FakeProvider() as fp:
        url = fp.url
        monkeypatch.setenv("AGENTQUEUE_MODEL_MODE", "record")
        first = run(make_store(tmp_path, "a.sqlite"), limits(url=url), prompt="p1")
    assert first["state"] == "succeeded" and cache.exists()
    entry = json.loads(cache.read_text().splitlines()[0])
    assert entry["text"] == json.loads(first["result"]) and entry["model"] == "fake-1"
    # The server is gone. Replay must still answer, and must not touch the rate budget.
    monkeypatch.setenv("AGENTQUEUE_MODEL_MODE", "replay")
    st = make_store(tmp_path, "b.sqlite")
    second = run(st, limits(url="http://127.0.0.1:1"), prompt="p1")
    assert second["state"] == "succeeded" and second["result"] == first["result"]
    assert st.conn.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 0


def test_replay_miss_fails_the_job_with_a_clear_error(tmp_path, monkeypatch):
    cache = tmp_path / "cache.jsonl"
    cache.write_text("")
    monkeypatch.setenv("AGENTQUEUE_CACHE", str(cache))
    monkeypatch.setenv("AGENTQUEUE_MODEL_MODE", "replay")
    row = run(make_store(tmp_path), limits(url="http://127.0.0.1:1"), prompt="never recorded")
    assert row["state"] == "failed" and "replay cache has no entry" in row["last_error"]


def test_replay_reads_a_gzipped_cache(tmp_path, monkeypatch):
    cache = tmp_path / "cache.jsonl"
    monkeypatch.setenv("AGENTQUEUE_CACHE", str(cache))
    monkeypatch.setenv("AGENTQUEUE_MODEL_MODE", "record")
    with FakeProvider() as fp:
        run(make_store(tmp_path, "a.sqlite"), limits(url=fp.url), prompt="zip me")
    gz = tmp_path / "cache.jsonl.gz"
    gz.write_bytes(gzip.compress(cache.read_bytes()))
    monkeypatch.setenv("AGENTQUEUE_CACHE", str(gz))
    monkeypatch.setenv("AGENTQUEUE_MODEL_MODE", "replay")
    row = run(make_store(tmp_path, "b.sqlite"), limits(url="http://127.0.0.1:1"), prompt="zip me")
    assert row["state"] == "succeeded"


def test_cache_key_ignores_nothing_that_changes_the_answer():
    base = {"model": "m", "messages": [{"role": "user", "content": "x"}], "max_tokens": 5}
    k = adapter.cache_key(base)
    assert k == adapter.cache_key(dict(base))
    for change in ({"model": "m2"}, {"max_tokens": 6}, {"seed": 1}, {"temperature": 0.5}):
        assert adapter.cache_key({**base, **change}) != k


def test_unknown_mode_is_an_error(monkeypatch):
    monkeypatch.setenv("AGENTQUEUE_MODEL_MODE", "bogus")
    with pytest.raises(ValueError):
        adapter.mode()

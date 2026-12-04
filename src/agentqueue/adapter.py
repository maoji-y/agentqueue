"""The OpenAI-compatible chat adapter: request body, record mode and replay mode.

`POST <url>/v1/chat/completions` is the one wire format. Ollama, vLLM, Groq and OpenRouter
all speak it. Three modes, picked by `AGENTQUEUE_MODEL_MODE`:

- `live` (default): call the provider.
- `record`: call the provider and append each reply to the cache file `AGENTQUEUE_CACHE`.
- `replay`: read only the cache. No network and no rate budget. A request with no entry
  fails the job, so a number can always be rerun offline for free.

The cache is JSON lines, optionally gzipped. Writers use one `O_APPEND` write per line, so
several worker processes can record into one file. With two entries for one key, the first wins.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from agentqueue.errors import PermanentError
from agentqueue.ratelimit import Limits

MODES = ("live", "record", "replay")
_LOADED: dict[tuple[str, float], dict[str, dict[str, Any]]] = {}


def mode() -> str:
    m = os.environ.get("AGENTQUEUE_MODEL_MODE", "live")
    if m not in MODES:
        raise ValueError(f"AGENTQUEUE_MODEL_MODE must be one of {MODES}, got {m!r}")
    return m


def cache_path() -> str:
    p = os.environ.get("AGENTQUEUE_CACHE")
    if not p:
        raise PermanentError("record and replay mode need AGENTQUEUE_CACHE")
    return p


def request_body(lim: Limits, prompt: str, max_tokens: int) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": lim.model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "temperature": lim.temperature,
    }
    if lim.seed is not None:
        body["seed"] = lim.seed
    return body


def cache_key(body: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def _read(path: str) -> dict[str, dict[str, Any]]:
    opener = gzip.open if path.endswith(".gz") else open
    out: dict[str, dict[str, Any]] = {}
    with opener(path, "rt", encoding="utf-8") as f:
        for line in f:
            if line.strip():
                e = json.loads(line)
                out.setdefault(e["key"], e)
    return out


def lookup(body: dict[str, Any]) -> dict[str, Any]:
    path = cache_path()
    try:
        stamp = (path, os.stat(path).st_mtime)
    except OSError:
        raise PermanentError(f"replay cache {path!r} cannot be read") from None
    if stamp not in _LOADED:
        _LOADED.clear()
        _LOADED[stamp] = _read(path)
    entry = _LOADED[stamp].get(cache_key(body))
    if entry is None:
        raise PermanentError(
            f"replay cache has no entry for this request (model {body['model']!r})"
        )
    return entry


def record(
    body: dict[str, Any], text: str, total_tokens: int | None, latency_s: float, provider: str
) -> None:
    entry = {
        "key": cache_key(body),
        "provider": provider,
        "model": body["model"],
        "request": body,
        "text": text,
        "total_tokens": total_tokens,
        "latency_s": round(latency_s, 4),
    }
    line = (json.dumps(entry, sort_keys=True) + "\n").encode()
    Path(cache_path()).parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(cache_path(), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)

"""The record lane: run one system on a real model while workers are killed, and log everything.

One run is one system (agentqueue on SQLite or on Postgres, a naive retry loop, or huey), one
model and one chaos seed.
The parent process is never killed. It hosts three things and writes a raw log for each:

- a receiver for the side effect (the fake email). It dedupes on `Idempotency-Key` when a
  request has one, and logs every delivery to `receiver.jsonl`
- a proxy in front of the model that logs every request to `provider.jsonl`, whatever system
  sent it, so the count of repeated paid calls does not depend on the system's own counters
- the chaos loop, which SIGKILLs a random worker every `kill_min` to `kill_max` seconds
  (seeded), restarts it, and logs each kill to `chaos.jsonl`

`scripts/check_history.py` reads these logs and nothing else. The agentqueue run also writes
the store's history table to `history.jsonl`, and a replay cache to `cache.jsonl`.
"""

from __future__ import annotations

import gzip
import json
import os
import random
import re
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import IO, Any, TypeVar

from agentqueue import adapter
from agentqueue.store import Store, open_store
from agentqueue.worker import Context, job

T = TypeVar("T")
SYSTEMS = ("agentqueue", "agentqueue-pg", "naive", "huey")
OURS = ("agentqueue", "agentqueue-pg")
_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))
TICKET_TAG = re.compile(r"\[ticket (\d+)\]")

# ---- the workload -----------------------------------------------------------------------

PRODUCTS = ["the mobile app", "the billing page", "the export tool", "the login form", "the API"]
PROBLEMS = [
    "keeps crashing when I open it",
    "charged me twice this month",
    "does not let me reset my password",
    "shows the wrong total on my invoice",
    "is much slower than last week",
    "has no button to cancel my plan",
    "sends me the same email every hour",
    "lost the data I saved yesterday",
]
TONES = [
    "I am a bit annoyed.",
    "Please help soon.",
    "This is the third time I write.",
    "No rush, but I would like an answer.",
    "My team cannot work without it.",
]


def make_tickets(n: int, seed: int = 0) -> list[str]:
    """Synthetic support tickets. Made by code, no real people or data."""
    rng = random.Random(seed)
    return [
        f"Customer {1000 + i} writes: {rng.choice(PRODUCTS)} {rng.choice(PROBLEMS)}. {rng.choice(TONES)}"
        for i in range(n)
    ]


def summarize_prompt(n: int, text: str) -> str:
    return f"[ticket {n}] Summarize this support ticket in 20 words or fewer: {text}"


def classify_prompt(n: int, text: str) -> str:
    return (
        f"[ticket {n}] Classify this support ticket as billing, bug, question or other."
        f" Reply with one word only: {text}"
    )


@job("ticket")
def ticket(ctx: Context, payload: dict[str, Any]) -> dict[str, Any]:
    """Three steps: summarize, classify, then queue a fake email through the outbox."""
    n, text = payload["n"], payload["text"]
    prov = payload.get("provider", "ollama")
    summary = ctx.step(
        "summarize", lambda: ctx.model(summarize_prompt(n, text), max_tokens=48, provider=prov)
    )
    label = ctx.step(
        "classify", lambda: ctx.model(classify_prompt(n, text), max_tokens=4, provider=prov)
    )

    def notify() -> str:
        ctx.emit(payload["target"], {"job": n, "summary": summary, "label": label})
        return "queued"

    ctx.step("notify", notify)
    return {"n": n, "summary": summary, "label": label}


# ---- the plain system: the same work with no durability layer ---------------------------


def chat(
    url: str, model: str, prompt: str, max_tokens: int, seed: int, timeout: float = 300.0
) -> str:
    body = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "temperature": 0.0,
        "seed": seed,
    }
    req = urllib.request.Request(
        url.rstrip("/") + "/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with _NO_PROXY.open(req, timeout=timeout) as resp:
        text: str = json.loads(resp.read())["choices"][0]["message"]["content"]
        return text


def post_effect(target: str, payload: dict[str, Any], timeout: float = 10.0) -> None:
    """The side effect with no dedupe key, as a plain script would send it."""
    req = urllib.request.Request(
        target,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with _NO_PROXY.open(req, timeout=timeout) as resp:
        resp.read()


def retrying(fn: Callable[[], T], tries: int = 5) -> T:
    """A plain retry loop with backoff. This is what a script without a queue does."""
    for i in range(tries):
        try:
            return fn()
        except (OSError, urllib.error.URLError, ValueError, KeyError):
            if i == tries - 1:
                raise
            time.sleep(min(2**i * 0.5, 8.0))
    raise AssertionError("unreachable")


def run_ticket_plain(cfg: dict[str, Any], n: int) -> None:
    text = cfg["tickets"][n]
    summary = retrying(
        lambda: chat(cfg["url"], cfg["model"], summarize_prompt(n, text), 48, cfg["model_seed"])
    )
    label = retrying(
        lambda: chat(cfg["url"], cfg["model"], classify_prompt(n, text), 4, cfg["model_seed"])
    )
    retrying(lambda: post_effect(cfg["target"], {"job": n, "summary": summary, "label": label}))


def naive_worker(cfg_path: str, index: int, of: int) -> int:
    """Handle jobs with n % of == index, in order. A job is done when its flag is written.

    After a kill the loop starts again and redoes every job that has no flag, from the top.
    """
    cfg = json.loads(Path(cfg_path).read_text())
    db = sqlite3.connect(cfg["naive_db"], timeout=30, isolation_level=None)
    db.execute("CREATE TABLE IF NOT EXISTS done (n INTEGER PRIMARY KEY)")
    for n in range(index, cfg["jobs"], of):
        if db.execute("SELECT 1 FROM done WHERE n = ?", (n,)).fetchone():
            continue
        try:
            run_ticket_plain(cfg, n)
        except Exception as e:  # keep going. The next pass of the loop does not exist, so log it
            print(f"job {n} gave up: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
            continue
        db.execute("INSERT OR IGNORE INTO done VALUES (?)", (n,))
    return 0


# ---- the logging receiver and the logging proxy -----------------------------------------


class JsonlLog:
    def __init__(self, path: Path):
        self.f = open(path, "a", encoding="utf-8")  # noqa: SIM115
        self.lock = threading.Lock()

    def write(self, obj: dict[str, Any]) -> None:
        with self.lock:
            self.f.write(json.dumps(obj, sort_keys=True) + "\n")
            self.f.flush()

    def close(self) -> None:
        self.f.close()


def _serve(handler_cls: type[BaseHTTPRequestHandler]) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


class Receiver:
    """The side-effect receiver. Dedupes on Idempotency-Key, logs every delivery."""

    def __init__(self, log: JsonlLog, latency_s: float = 0.0, seed: int = 0):
        """`latency_s` is the time a real email provider takes to answer. The effect is applied
        when the request arrives and the answer comes later, so a worker killed in between has
        sent the email without knowing it. The wait is `latency_s` times a seeded 0.5 to 1.5."""
        self.seen: set[str] = set()
        self.lock = threading.Lock()
        self.rng = random.Random(seed)
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a: Any) -> None:
                pass

            def do_POST(self) -> None:
                n = int(self.headers.get("Content-Length") or 0)
                data = json.loads(self.rfile.read(n) or b"{}")
                key = self.headers.get("Idempotency-Key")
                with outer.lock:
                    applied = not key or key not in outer.seen
                    if key:
                        outer.seen.add(key)
                    log.write(
                        {"t": time.time(), "key": key, "job": data.get("job"), "applied": applied}
                    )
                    wait = latency_s * outer.rng.uniform(0.5, 1.5)
                time.sleep(wait)  # the effect is applied. The answer comes later
                body = b'{"ok": true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = _serve(H)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/receive"


class Proxy:
    """Forwards chat requests to the real model and logs each one."""

    def __init__(self, upstream: str, log: JsonlLog):
        outer = self
        self.upstream = upstream.rstrip("/")

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a: Any) -> None:
                pass

            def do_POST(self) -> None:
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n)
                t0 = time.time()
                rec: dict[str, Any] = {"t": t0, "completed": False, "status": None}
                try:
                    body = json.loads(raw)
                    prompt = " ".join(m.get("content", "") for m in body.get("messages", []))
                    m = TICKET_TAG.search(prompt)
                    rec.update(
                        job=int(m.group(1)) if m else None,
                        prompt_hash=adapter.cache_key(body),
                        tokens=len(prompt) // 4 + 1 + int(body.get("max_tokens", 0)),
                    )
                except ValueError:
                    pass
                req = urllib.request.Request(
                    outer.upstream + self.path,
                    data=raw,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                code, out = 502, b'{"error": "upstream failed"}'
                try:
                    with _NO_PROXY.open(req, timeout=600) as resp:
                        code, out = resp.status, resp.read()
                    rec["completed"] = code == 200
                    if rec["completed"]:
                        rec["total_tokens"] = (json.loads(out).get("usage") or {}).get(
                            "total_tokens"
                        )
                except urllib.error.HTTPError as e:
                    code, out = e.code, e.read()
                except (OSError, ValueError):
                    pass
                rec.update(status=code, t_end=time.time())
                log.write(rec)  # logged before we answer, so a client that left is still counted
                try:
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(out)))
                    self.end_headers()
                    self.wfile.write(out)
                except OSError:
                    pass

        self.server = _serve(H)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"


# ---- the run ----------------------------------------------------------------------------


@dataclass
class RunConfig:
    system: str
    model: str
    seed: int
    jobs: int = 200
    workers: int = 2
    upstream: str = "http://127.0.0.1:11434"
    kill_min_s: float = 20.0
    kill_max_s: float = 60.0
    deadline_s: float = 3000.0
    quiet_s: float = 30.0
    limits: dict[str, Any] = field(
        default_factory=lambda: {"rpm": 20, "rpd": 1000, "tpm": 20000, "burst_requests": 5}
    )
    model_seed: int = 42
    ticket_seed: int = 0
    lease_s: float = 20.0
    send_latency_s: float = 0.4  # how long the fake email provider takes to answer
    mode: str = "record"  # record: call the model and fill the cache. replay: cache only
    pg_url: str = ""  # agentqueue-pg only: an empty Postgres database or schema


def _limits_toml(cfg: RunConfig, url: str) -> str:
    lim = {**cfg.limits, "url": url, "model": cfg.model, "seed": cfg.model_seed, "timeout_s": 300}
    lines = ["[providers.ollama]"]
    for k, v in lim.items():
        lines.append(f'{k} = "{v}"' if isinstance(v, str) else f"{k} = {v}")
    return "\n".join(lines) + "\n"


def _spawn(cmd: list[str], env: dict[str, str], log: IO[bytes]) -> subprocess.Popen[bytes]:
    return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=log, env=env)


def _gz(src: Path) -> None:
    if src.exists():
        with open(src, "rb") as f, gzip.open(str(src) + ".gz", "wb", compresslevel=9) as g:
            g.write(f.read())
        src.unlink()


def export_history(store: Store, out: Path) -> None:
    with open(out, "w", encoding="utf-8") as f:
        for seq, t, event, job_id, data in store.conn.execute(
            "SELECT seq, t, event, job_id, data FROM history ORDER BY seq"
        ):
            f.write(
                json.dumps(
                    {
                        "seq": seq,
                        "t": t,
                        "event": event,
                        "job_id": job_id,
                        "data": json.loads(data),
                    },
                    sort_keys=True,
                )
                + "\n"
            )


def _database_version(store: Store) -> str:
    """The database engine and version, for the meta line. Never the URL: it may hold a key."""
    if store.backend == "postgres":
        return "PostgreSQL " + str(store.conn.execute("SHOW server_version").fetchone()[0])
    return f"SQLite {sqlite3.sqlite_version}"


def _env(base: dict[str, str], **extra: object) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k != "AGENTQUEUE_CRASH_AT"}
    env.update(base)
    env.update({k: str(v) for k, v in extra.items()})
    return env


def run(cfg: RunConfig, out: Path, progress: Callable[[str], object] = print) -> dict[str, Any]:
    """Run one system to the end (or the deadline). Writes the raw logs into `out`."""
    if cfg.system not in SYSTEMS:
        raise ValueError(f"system must be one of {SYSTEMS}")
    ours: Store | None = None
    if cfg.system in OURS:
        if cfg.system == "agentqueue-pg" and not cfg.pg_url:
            raise ValueError("agentqueue-pg needs pg_url (--pg-url or AGENTQUEUE_PG_URL)")
        db = cfg.pg_url if cfg.system == "agentqueue-pg" else str(out / "work" / "q.sqlite")
        if cfg.system == "agentqueue-pg":
            ours = open_store(db)
            if ours.counts():
                raise ValueError("this database already holds jobs. Give each run an empty one.")

    out.mkdir(parents=True, exist_ok=True)
    work = out / "work"
    work.mkdir(exist_ok=True)
    for old in out.glob("*.jsonl*"):
        old.unlink()
    rng = random.Random(cfg.seed)
    tickets = make_tickets(cfg.jobs, cfg.ticket_seed)
    chaos = JsonlLog(out / "chaos.jsonl")
    rlog, plog = JsonlLog(out / "receiver.jsonl"), JsonlLog(out / "provider.jsonl")
    recv = Receiver(rlog, cfg.send_latency_s, cfg.seed)
    proxy = Proxy(cfg.upstream, plog)
    meta = {
        "event": "meta",
        "system": cfg.system,
        "model": cfg.model,
        "seed": cfg.seed,
        "jobs": cfg.jobs,
        "workers": cfg.workers,
        "limits": cfg.limits,
        "kill_interval_s": [cfg.kill_min_s, cfg.kill_max_s],
        "model_seed": cfg.model_seed,
        "send_latency_s": cfg.send_latency_s,
        "mode": cfg.mode,
        "started": time.time(),
        "upstream": _upstream_info(cfg.upstream),
    }
    if cfg.system in OURS:
        ours = ours or open_store(db)
        meta["database"] = _database_version(ours)
    chaos.write(meta)
    wlog = open(work / "workers.log", "ab")  # noqa: SIM115
    (work / "limits.toml").write_text(_limits_toml(cfg, proxy.url))
    procs: list[subprocess.Popen[bytes]] = []
    t0 = time.time()

    if ours is not None:
        st = ours
        for n, text in enumerate(tickets):
            st.submit(
                "ticket", {"n": n, "text": text, "target": recv.url}, f"ticket-{n}", max_attempts=12
            )
        base_env = {"AGENTQUEUE_MODEL_MODE": cfg.mode, "AGENTQUEUE_CACHE": str(out / "cache.jsonl")}
        cmd = [
            sys.executable, "-m", "agentqueue", "work", "--db", db, "--jobs", "agentqueue.record",
            "--limits", str(work / "limits.toml"), "--until-empty", "--poll", "0.05",
            "--lease", str(cfg.lease_s),
        ]  # fmt: skip

        def finished() -> bool:
            n = st.conn.execute("SELECT COUNT(*) FROM outbox WHERE state = 'pending'").fetchone()[0]
            return st.all_terminal() and n == 0

    else:
        pcfg = {
            "url": proxy.url, "model": cfg.model, "model_seed": cfg.model_seed, "jobs": cfg.jobs,
            "target": recv.url, "tickets": tickets, "naive_db": str(work / "naive.sqlite"),
        }  # fmt: skip
        (work / "plain.json").write_text(json.dumps(pcfg))
        base_env = {}
        if cfg.system == "naive":
            cmd = [
                sys.executable,
                "-m",
                "agentqueue.record",
                "naive-worker",
                str(work / "plain.json"),
            ]

            def finished() -> bool:
                c = sqlite3.connect(work / "naive.sqlite", timeout=30)
                try:
                    return bool(c.execute("SELECT COUNT(*) FROM done").fetchone()[0] >= cfg.jobs)
                except sqlite3.OperationalError:
                    return False
                finally:
                    c.close()

        else:
            base_env = {
                "AGENTQUEUE_PLAIN_CFG": str(work / "plain.json"),
                "HUEY_DB": str(work / "huey.sqlite"),
            }
            from agentqueue import record_huey

            record_huey.enqueue_all(str(work / "huey.sqlite"), cfg.jobs)
            cmd = [
                sys.executable,
                "-m",
                "huey.bin.huey_consumer",
                "agentqueue.record_huey.huey",
                "-w",
                "1",
                "-q",
            ]

            def finished() -> bool:
                """huey drops a task when it takes it, so a killed task is gone for good. Done
                means: the queue is empty and no request or delivery has happened for quiet_s."""
                if record_huey.pending(str(work / "huey.sqlite")) > 0:
                    return False
                last = max(t0, _last_activity(out))
                return time.time() - last > cfg.quiet_s

    def start(i: int) -> subprocess.Popen[bytes]:
        extra = [str(i), str(cfg.workers)] if cfg.system == "naive" else []
        p = _spawn(cmd + extra, _env(base_env, AGENTQUEUE_WORKER=i), wlog)
        chaos.write({"event": "start", "t": time.time(), "worker": i, "pid": p.pid})
        return p

    reason = "deadline"
    try:
        procs = [start(i) for i in range(cfg.workers)]
        next_kill = time.time() + rng.uniform(cfg.kill_min_s, cfg.kill_max_s)
        while time.time() - t0 < cfg.deadline_s:
            if finished():
                reason = "finished"
                break
            now = time.time()
            if now >= next_kill:
                i = rng.randrange(cfg.workers)
                if procs[i].poll() is None:
                    pid = procs[i].pid
                    procs[i].send_signal(signal.SIGKILL)
                    procs[i].wait(timeout=10)
                    chaos.write({"event": "kill", "t": time.time(), "worker": i, "pid": pid})
                    progress(f"killed worker {i} (pid {pid}) at {now - t0:.0f} s")
                next_kill = time.time() + rng.uniform(cfg.kill_min_s, cfg.kill_max_s)
            for i, p in enumerate(procs):
                if p.poll() is not None and not finished():
                    if p.returncode not in (0, -signal.SIGKILL):
                        chaos.write(
                            {"event": "exit", "t": time.time(), "worker": i, "code": p.returncode}
                        )
                    time.sleep(0.3)
                    procs[i] = start(i)
            time.sleep(0.2)
    finally:
        for p in procs:
            if p.poll() is None:
                p.send_signal(signal.SIGKILL)
            p.wait(timeout=10)
        wlog.close()
    wall = time.time() - t0
    chaos.write({"event": "end", "t": time.time(), "wall_s": wall, "reason": reason})
    results = {}
    if ours is not None:
        export_history(st, out / "history.jsonl")
        for r in st.conn.execute("SELECT id, state, result FROM jobs ORDER BY id"):
            results[r["id"]] = {
                "state": r["state"],
                "result": json.loads(r["result"]) if r["result"] else None,
            }
        st.close()
        (out / "results.json").write_text(json.dumps(results, sort_keys=True))
    for log in (chaos, rlog, plog):
        log.close()
    for name in ("chaos", "receiver", "provider", "history", "cache"):
        _gz(out / f"{name}.jsonl")
    tail = (work / "workers.log").read_text(errors="replace").splitlines()[-50:]
    (out / "workers_tail.txt").write_text("\n".join(tail) + "\n")
    for f in work.glob("*"):
        f.unlink()
    work.rmdir()
    return {"wall_s": wall, "reason": reason, "out": str(out)}


def _last_activity(out: Path) -> float:
    last = 0.0
    for name in ("receiver.jsonl", "provider.jsonl"):
        p = out / name
        if p.exists():
            last = max(last, p.stat().st_mtime)
    return last


def _upstream_info(url: str) -> dict[str, Any]:
    """Best effort: the Ollama version and the model digests, for the results file."""
    info: dict[str, Any] = {}
    for path, key in (("/api/version", "version"), ("/api/tags", "models")):
        try:
            with _NO_PROXY.open(url.rstrip("/") + path, timeout=5) as r:
                data = json.loads(r.read())
            info[key] = (
                data.get("version")
                if key == "version"
                else [
                    {"name": m.get("name"), "digest": m.get("digest"), "size": m.get("size")}
                    for m in data.get("models", [])
                ]
            )
        except (OSError, ValueError):
            pass
    return info


# ---- replay -----------------------------------------------------------------------------


def replay(
    run_dir: Path, jobs: int | None = None, kill_every_s: float = 1.0, seed: int = 0
) -> dict[str, Any]:
    """Rerun a recorded agentqueue run offline from its cache, with kills, and compare results.

    No network and no model. Every job result must equal the recorded one, and the receiver
    must apply each effect once.
    """
    import tempfile

    recorded = json.loads((run_dir / "results.json").read_text())
    chaos = [json.loads(x) for x in gzip.open(run_dir / "chaos.jsonl.gz", "rt")]
    meta = chaos[0]
    n_jobs = min(jobs or meta["jobs"], meta["jobs"])
    tickets = make_tickets(meta["jobs"], 0)
    rng = random.Random(seed)
    with tempfile.TemporaryDirectory(prefix="aq-replay-") as tmp:
        d = Path(tmp)
        rlog = JsonlLog(d / "receiver.jsonl")
        recv = Receiver(rlog)
        cfg = RunConfig(
            system="agentqueue", model=meta["model"], seed=0, model_seed=meta["model_seed"]
        )
        (d / "limits.toml").write_text(_limits_toml(cfg, "http://127.0.0.1:1"))
        st = Store(d / "q.sqlite")
        for n in range(n_jobs):
            st.submit(
                "ticket",
                {"n": n, "text": tickets[n], "target": recv.url},
                f"ticket-{n}",
                max_attempts=12,
            )
        env = _env(
            {"AGENTQUEUE_MODEL_MODE": "replay", "AGENTQUEUE_CACHE": str(run_dir / "cache.jsonl.gz")}
        )
        cmd = [
            sys.executable, "-m", "agentqueue", "work", "--db", str(d / "q.sqlite"), "--jobs",
            "agentqueue.record", "--limits", str(d / "limits.toml"), "--until-empty", "--poll", "0.02",
        ]  # fmt: skip
        procs = [
            subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(2)
        ]
        kills, t0 = 0, time.time()
        next_kill = t0 + rng.uniform(0.5, kill_every_s)
        try:
            while time.time() - t0 < 300:
                n_out = st.conn.execute(
                    "SELECT COUNT(*) FROM outbox WHERE state = 'pending'"
                ).fetchone()[0]
                if st.all_terminal() and n_out == 0:
                    break
                if time.time() >= next_kill:
                    i = rng.randrange(2)
                    if procs[i].poll() is None:
                        procs[i].send_signal(signal.SIGKILL)
                        procs[i].wait(timeout=10)
                        kills += 1
                    next_kill = time.time() + rng.uniform(0.5, kill_every_s)
                for i, p in enumerate(procs):
                    if p.poll() is not None:
                        procs[i] = subprocess.Popen(
                            cmd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                        )
                time.sleep(0.05)
        finally:
            for p in procs:
                if p.poll() is None:
                    p.send_signal(signal.SIGKILL)
                p.wait(timeout=10)
        mismatches = []
        for r in st.conn.execute("SELECT id, state, result FROM jobs ORDER BY id"):
            want = recorded[str(r["id"])]
            got = {"state": r["state"], "result": json.loads(r["result"]) if r["result"] else None}
            if want != got:
                mismatches.append(r["id"])
        st.close()
        rlog.close()
        applied = [json.loads(x) for x in open(d / "receiver.jsonl")]
    duplicates, effects = count_effects(applied)
    return {
        "jobs": n_jobs,
        "kills": kills,
        "result_mismatches": mismatches,
        "duplicate_effects": duplicates,
        "effects": effects,
    }


def count_effects(receipts: list[dict[str, Any]]) -> tuple[int, int]:
    """(effects applied twice or more, jobs with an effect). Each job sends one email.

    Counted per job and not per key: the receiver never applies a key twice, so a second
    email under another key is what could go wrong.
    """
    per_job = Counter(r["job"] for r in receipts if r["applied"])
    return sum(n - 1 for n in per_job.values()), len(per_job)


if __name__ == "__main__":
    if len(sys.argv) >= 5 and sys.argv[1] == "naive-worker":
        raise SystemExit(naive_worker(sys.argv[2], int(sys.argv[3]), int(sys.argv[4])))
    raise SystemExit("usage: python -m agentqueue.record naive-worker CFG INDEX OF")

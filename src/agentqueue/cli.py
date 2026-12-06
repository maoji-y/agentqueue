"""The command line: submit, work, dispatch, status, requeue, prune, bench, killtest, readme."""

from __future__ import annotations

import argparse
import importlib
import json
import os
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from agentqueue import outbox, ratelimit, worker
from agentqueue.store import IdempotencyConflict, Store, open_store

DEFAULT_DB = "agentqueue.sqlite"


def _limits(path: str | None) -> dict[str, ratelimit.Limits]:
    return ratelimit.load_limits(path) if path else {}


def _load_jobs(mods: str) -> None:
    # The console script does not put the current folder on sys.path, and a job module usually
    # lives there. It goes last, so it cannot shadow an installed module.
    if mods and os.getcwd() not in sys.path:
        sys.path.append(os.getcwd())
    for m in filter(None, mods.split(",")):
        importlib.import_module(m.strip())


def cmd_submit(a: argparse.Namespace) -> int:
    st = open_store(a.db)
    try:
        jid, created = st.submit(a.kind, json.loads(a.payload), a.key, a.max_attempts, a.priority)
    except IdempotencyConflict as e:
        print(f"conflict: {e}", file=sys.stderr)
        return 2
    print(json.dumps({"job_id": jid, "created": created}))
    return 0


def cmd_work(a: argparse.Namespace) -> int:
    _load_jobs(a.jobs)
    st = open_store(a.db)
    n = worker.work(
        st,
        _limits(a.limits),
        dispatch=not a.no_dispatch,
        until_empty=a.until_empty,
        poll_s=a.poll,
        seed=a.seed,
        lease_s=a.lease,
    )
    print(f"ran {n} job attempts")
    return 0


def cmd_dispatch(a: argparse.Namespace) -> int:
    import random

    st = open_store(a.db)
    rng = random.Random(a.seed)
    n = 0
    while outbox.dispatch_once(st, rng):
        n += 1
    print(f"dispatched {n} outbox attempts, {outbox.outbox_pending(st)} pending")
    return 0


def status_text(st: Store, limits: dict[str, Any]) -> str:
    now = st.clock.now()
    counts = st.counts()
    lines = ["queue:"]
    for s in ("queued", "waiting", "running", "succeeded", "failed", "dead"):
        lines.append(f"  {s:<10} {counts.get(s, 0)}")
    lines.append(f"  outbox pending {outbox.outbox_pending(st)}")
    dead_out = outbox.outbox_dead(st)
    lines.append(f"  outbox dead {len(dead_out)}")
    lines.append("rates (last 60 s, last 24 h):")
    provs = {r[0] for r in st.conn.execute("SELECT DISTINCT provider FROM calls")} | set(limits)
    for p in sorted(provs):
        m = st.conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(tokens), 0) FROM calls WHERE provider = ? AND reserved_at > ?",
            (p, now - 60),
        ).fetchone()
        d = st.conn.execute(
            "SELECT COUNT(*) FROM calls WHERE provider = ? AND reserved_at > ?", (p, now - 86400)
        ).fetchone()[0]
        lim = limits.get(p)
        cap = f" of {lim.rpm} rpm, {lim.tpm} tpm, {lim.rpd} rpd" if lim else ""
        br = st.conn.execute(
            "SELECT breaker, paused_until FROM providers WHERE provider = ?", (p,)
        ).fetchone()
        extra = ""
        if br:
            extra = f", breaker {br['breaker']}"
            if br["paused_until"] > now:
                extra += f", paused {br['paused_until'] - now:.1f} s"
        lines.append(f"  {p}: {m[0]} req/min, {m[1]} tok/min, {d} req/day{cap}{extra}")
    dl = st.dead_letters()
    lines.append(f"dead letters: {len(dl)}")
    for r in dl:
        lines.append(
            f"  job {r['job_id']} [{r['state']}] {r['kind']} key={r['idem_key']}: {r['error']}"
        )
    if dead_out:
        lines.append(f"dead outbox entries: {len(dead_out)}")
    for r in dead_out:
        lines.append(f"  outbox {r['dedupe_key']} to {r['target']}: {r['last_error']}")
    return "\n".join(lines)


def cmd_status(a: argparse.Namespace) -> int:
    print(status_text(open_store(a.db), _limits(a.limits)))
    return 0


def cmd_requeue(a: argparse.Namespace) -> int:
    st = open_store(a.db)
    if a.outbox:
        print(f"requeued {st.requeue_outbox()} outbox entries")
        return 0
    ids = [r["job_id"] for r in st.dead_letters()] if a.all else a.job_ids
    done = [j for j in ids if st.requeue(j)]
    print(f"requeued {len(done)} jobs: {done}")
    return 0 if len(done) == len(ids) else 1


def _age(text: str) -> float:
    """'45s', '90m', '12h' or '30d' in seconds."""
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([smhd])", text)
    if not m:
        raise argparse.ArgumentTypeError(f"{text!r} is not an age such as 30d, 12h, 90m or 45s")
    return float(m[1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[m[2]]


def cmd_prune(a: argparse.Namespace) -> int:
    n = open_store(a.db).prune(a.older_than)
    print(f"pruned {n} job{'' if n == 1 else 's'}")
    return 0


def _seeds(text: str) -> list[int]:
    if "-" in text:
        a, b = text.split("-")
        return list(range(int(a), int(b) + 1))
    return [int(x) for x in text.split(",")]


def cmd_bench(a: argparse.Namespace) -> int:
    from agentqueue import chaos

    def progress(r: dict[str, Any]) -> None:
        print(
            f"{r['level']:<7}{' naive' if r['naive'] else ''} seed {r['seed']}: "
            f"{r['succeeded']}/{r['jobs']} done, {r['kills']} kills, "
            f"{r['wasted_calls']} wasted, {r['duplicate_effects']} dup effects, "
            f"{len(r['limit_violations'])} limit violations, {r['wall_s']:.1f} s",
            flush=True,
        )

    res = chaos.bench_suite(
        a.levels.split(","),
        _seeds(a.seeds),
        n_jobs=a.jobs,
        naive_levels=[x for x in a.naive.split(",") if x],
        progress=progress,
    )
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(res, indent=2) + "\n")
    print(f"wrote {a.out}")
    return 0


def cmd_killtest(a: argparse.Namespace) -> int:
    from agentqueue import chaos

    res = chaos.kill_suite(a.runs, a.seed)
    res["meta"] = chaos.machine()
    keep = {k: v for k, v in res.items() if k != "per_run"}
    print(json.dumps(keep, indent=2))
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(json.dumps(keep, indent=2) + "\n")
    ok = res["bad_end_states"] == 0 and res["finished_step_reruns"] == 0 and not res["hung_workers"]
    return 0 if ok and res["missing_effects"] == 0 else 1


def cmd_record(a: argparse.Namespace) -> int:
    from agentqueue import record

    if a.action == "replay":
        res = record.replay(Path(a.out), jobs=a.jobs, seed=a.seed)
        print(json.dumps(res, indent=2))
        return 0 if not res["result_mismatches"] and res["duplicate_effects"] == 0 else 1
    cfg = record.RunConfig(
        system=a.system,
        model=a.model,
        seed=a.seed,
        jobs=a.jobs,
        workers=a.workers,
        upstream=a.upstream,
        kill_min_s=a.kill_min,
        kill_max_s=a.kill_max,
        deadline_s=a.deadline,
        quiet_s=a.quiet,
        send_latency_s=a.send_latency,
        pg_url=a.pg_url,
    )
    cfg.limits = {**cfg.limits, "rpm": a.rpm, "burst_requests": min(5, a.rpm - 1)}
    res = record.run(cfg, Path(a.out))
    print(json.dumps(res))
    return 0 if res["reason"] == "finished" else 1


def cmd_readme(a: argparse.Namespace) -> int:
    from agentqueue import report

    return report.main(check=a.check)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="agentqueue", description=__doc__)
    from agentqueue import __version__

    p.add_argument("--version", action="version", version=f"agentqueue {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(
        name: str, fn: Callable[[argparse.Namespace], int], help_: str
    ) -> argparse.ArgumentParser:
        sp = sub.add_parser(name, help=help_)
        sp.set_defaults(fn=fn)
        if name not in ("bench", "killtest", "readme", "record"):
            sp.add_argument("--db", default=DEFAULT_DB, help="SQLite file or postgresql:// URL")
        return sp

    s = add("submit", cmd_submit, "submit a job with an idempotency key")
    s.add_argument("--kind", required=True)
    s.add_argument("--key", required=True, help="idempotency key")
    s.add_argument("--payload", default="{}", help="JSON")
    s.add_argument("--max-attempts", type=int, default=8)
    s.add_argument("--priority", type=int, default=0, help="higher is claimed first")

    w = add("work", cmd_work, "run the worker loop (and the dispatcher)")
    w.add_argument("--limits", help="TOML file with provider limits")
    w.add_argument("--jobs", default="agentqueue.examples", help="modules that register jobs")
    w.add_argument("--until-empty", action="store_true")
    w.add_argument("--no-dispatch", action="store_true")
    w.add_argument("--poll", type=float, default=0.05)
    w.add_argument("--lease", type=float, default=30.0)
    w.add_argument("--seed", type=int)

    d = add("dispatch", cmd_dispatch, "send every due outbox entry once")
    d.add_argument("--seed", type=int, default=0)

    s = add("status", cmd_status, "queue depth, current rates, dead letters")
    s.add_argument("--limits")

    r = add("requeue", cmd_requeue, "move dead or failed jobs (or dead outbox entries) back")
    r.add_argument("job_ids", nargs="*", type=int)
    r.add_argument("--all", action="store_true")
    r.add_argument("--outbox", action="store_true", help="resend dead outbox entries instead")

    p_ = add("prune", cmd_prune, "delete old succeeded jobs (their keys are then forgotten)")
    p_.add_argument("--older-than", type=_age, required=True, help="age such as 30d or 12h")

    b = add("bench", cmd_bench, "the chaos benchmark")
    b.add_argument("--levels", default="low,medium,high")
    b.add_argument("--seeds", default="1-5")
    b.add_argument("--jobs", type=int, default=60)
    b.add_argument(
        "--naive", default="medium,high", help="levels to also run the no-outbox baseline"
    )
    b.add_argument("--out", default="results/bench.json")

    k = add("killtest", cmd_killtest, "SIGKILL workers at random points and check the invariants")
    k.add_argument("--runs", type=int, default=200)
    k.add_argument("--seed", type=int, default=0)
    k.add_argument("--out")

    rc = add("record", cmd_record, "run one system on a model with chaos, or replay a recorded run")
    rc.add_argument("action", choices=["run", "replay"])
    rc.add_argument(
        "--system", choices=["agentqueue", "agentqueue-pg", "naive", "huey"], default="agentqueue"
    )
    rc.add_argument(
        "--pg-url",
        default=os.environ.get("AGENTQUEUE_PG_URL", ""),
        help="agentqueue-pg: an empty database",
    )
    rc.add_argument("--model", default="qwen2.5:1.5b")
    rc.add_argument("--seed", type=int, default=1)
    rc.add_argument("--jobs", type=int, default=200)
    rc.add_argument("--workers", type=int, default=2)
    rc.add_argument("--upstream", default="http://127.0.0.1:11434")
    rc.add_argument("--kill-min", type=float, default=20.0)
    rc.add_argument("--kill-max", type=float, default=60.0)
    rc.add_argument("--deadline", type=float, default=3000.0)
    rc.add_argument(
        "--quiet", type=float, default=30.0, help="huey: seconds of silence that end a run"
    )
    rc.add_argument("--rpm", type=int, default=20, help="requests per minute agentqueue may send")
    rc.add_argument(
        "--send-latency", type=float, default=0.4, help="seconds the fake email provider takes"
    )
    rc.add_argument(
        "--out", required=True, help="run directory (run) or recorded run directory (replay)"
    )

    m = add("readme", cmd_readme, "write README.md, docs/results.md and docs/cli.md from results/")
    m.add_argument("--check", action="store_true", help="fail if the files are out of date")
    return p


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    code: int = a.fn(a)
    return code

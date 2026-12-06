#!/usr/bin/env python3
"""Check a recorded run from its raw logs only, in the style of a Jepsen checker.

It uses the standard library and imports nothing from agentqueue, so the runner's own
counters cannot vouch for the runner. A run directory holds these logs (JSON lines, plain or
gzipped). Each one is written by a different part of the harness:

  chaos.jsonl     the chaos runner: a `meta` line (system, limits, job count), then every
                  worker kill and restart with its wall-clock time
  history.jsonl   the agentqueue store's append-only history (agentqueue runs only)
  receiver.jsonl  the side-effect receiver: one line per delivery, with its dedupe key
  provider.jsonl  the proxy in front of the model: one line per model request

Four properties, checked for agentqueue runs (SQLite and Postgres):
  1. every job ends exactly once, and its moves form a valid path through the states
  2. no side effect is applied twice by the deduping receiver (by key, and by job)
  3. no rate window (requests per minute, tokens per minute, requests per day) is exceeded
  4. no step result changes on replay

Usage:
  check_history.py RUN_DIR            check one run, print JSON, exit 1 on a violation
  check_history.py ROOT --all         check every agentqueue run under ROOT
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

TERMINAL = {"succeeded", "failed", "dead"}
OURS = {"agentqueue", "agentqueue-pg"}
SLACK_S = 1.0  # request arrival at the proxy can lag the reservation by a little


def read_log(run: Path, name: str) -> list[dict] | None:
    for suffix in ("", ".gz"):
        p = run / (name + ".jsonl" + suffix)
        if p.exists():
            opener = gzip.open if suffix else open
            with opener(p, "rt", encoding="utf-8") as f:
                return [json.loads(line) for line in f if line.strip()]
    return None


def check_jobs_end_once(history: list[dict], expected_jobs: int | None) -> list[str]:
    bad = []
    moves: dict[int, list[dict]] = defaultdict(list)
    submitted = set()
    for e in history:
        if e["event"] == "submit":
            submitted.add(e["job_id"])
        elif e["event"] == "move":
            moves[e["job_id"]].append(e["data"])
    if expected_jobs is not None and len(submitted) != expected_jobs:
        bad.append(f"{len(submitted)} jobs were submitted, the run planned {expected_jobs}")
    for job in sorted(submitted):
        path = moves[job]
        state = "queued"
        for m in path:
            if m["from"] != state:
                bad.append(f"job {job}: move from {m['from']!r} but it was in {state!r}")
            if state in TERMINAL and m["ev"] != "requeue":
                bad.append(f"job {job}: moved out of {state!r} on {m['ev']!r}")
            state = m["to"]
        ends = sum(m["to"] in TERMINAL for m in path)
        requeues = sum(m["ev"] == "requeue" for m in path)
        if ends != requeues + 1:
            bad.append(f"job {job}: ended {ends} times with {requeues} requeues (state {state!r})")
    return bad


def effect_identity(r: dict):
    return ("key", r["key"]) if r.get("key") else ("job", r["job"])


def check_effects(receipts: list[dict]) -> list[str]:
    applied = Counter()
    by_job = Counter()
    for r in receipts:
        if r["applied"]:
            applied[effect_identity(r)] += 1
            by_job[r["job"]] += 1
    bad = [f"{k[0]} {k[1]!r} applied {n} times" for k, n in applied.items() if n > 1]
    bad += [f"job {j} produced {n} effects" for j, n in by_job.items() if n > 1]
    return bad


def check_rate(requests: list[dict], limits: dict, slack: float = SLACK_S) -> list[str]:
    """Slide a window over request arrival times. Count what the provider actually saw."""
    reqs = sorted(requests, key=lambda r: r["t"])
    bad = []
    for dim, window, key in (("rpm", 60.0, None), ("tpm", 60.0, "tokens"), ("rpd", 86400.0, None)):
        limit = limits.get(dim)
        if limit is None:
            continue
        w = window - slack if window <= 60 else window
        j = total = 0
        for r in reqs:
            total += r[key] if key else 1
            while reqs[j]["t"] < r["t"] - w:
                total -= reqs[j][key] if key else 1
                j += 1
            if total > limit:
                bad.append(
                    f"{dim}: {total} > {limit} in the {w:g} s window ending at t={r['t']:.2f}"
                )
                break
    return bad


def check_replay(history: list[dict]) -> list[str]:
    seen: dict[tuple, str] = {}
    bad = []
    for e in history:
        if e["event"] not in ("step_commit", "step_replay"):
            continue
        k = (e["job_id"], e["data"]["name"])
        h = e["data"]["hash"]
        if k in seen and seen[k] != h:
            bad.append(f"job {k[0]} step {k[1]!r}: result {h} after {seen[k]}")
        seen.setdefault(k, h)
    return bad


def summarize(chaos, receipts, requests) -> dict:
    out: dict = {}
    if chaos:
        meta = chaos[0]
        out["system"] = meta.get("system")
        out["jobs"] = meta.get("jobs")
        out["kills"] = sum(e["event"] == "kill" for e in chaos)
        out["wall_s"] = meta.get("wall_s")
        for e in chaos:
            if e["event"] == "end":
                out["wall_s"] = e.get("wall_s", out["wall_s"])
    if receipts is not None:
        out["jobs_finished"] = len({r["job"] for r in receipts})
        out["deliveries"] = len(receipts)
        out["duplicate_effects"] = sum(
            max(n - 1, 0) for n in Counter(r["job"] for r in receipts if r["applied"]).values()
        )
    if requests is not None:
        done = [r for r in requests if r.get("completed")]
        distinct = len({r["prompt_hash"] for r in done})
        out["model_calls"] = len(done)
        out["distinct_prompts"] = distinct
        out["repeated_calls"] = len(done) - distinct
        out["requests_seen"] = len(requests)
    return out


def check_run(run: Path) -> dict:
    chaos = read_log(run, "chaos")
    history = read_log(run, "history")
    receipts = read_log(run, "receiver")
    requests = read_log(run, "provider")
    meta = chaos[0] if chaos else {}
    props: dict = {}

    def prop(name, logs_ok, fn):
        props[name] = (
            {"ok": None, "violations": [], "skipped": "missing log"} if not logs_ok else None
        )
        if logs_ok:
            v = fn()
            props[name] = {"ok": not v, "violations": v[:20], "violation_count": len(v)}

    prop(
        "jobs_end_once", history is not None, lambda: check_jobs_end_once(history, meta.get("jobs"))
    )
    prop("effects_applied_once", receipts is not None, lambda: check_effects(receipts))
    prop(
        "rate_windows",
        requests is not None and "limits" in meta,
        lambda: check_rate(requests, meta["limits"]),
    )
    prop("replay_stable", history is not None, lambda: check_replay(history))
    ok = all(p["ok"] for p in props.values() if p["ok"] is not None)
    skipped = [k for k, p in props.items() if p["ok"] is None]
    return {
        "run": str(run),
        "ok": ok and not skipped,
        "skipped": skipped,
        "properties": props,
        "summary": summarize(chaos, receipts, requests),
    }


def find_runs(root: Path) -> list[Path]:
    seen = {p.parent for p in root.rglob("chaos.jsonl*")}
    return sorted(seen)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("path")
    ap.add_argument("--all", action="store_true", help="check every agentqueue run under PATH")
    a = ap.parse_args(argv)
    root = Path(a.path)
    runs = find_runs(root) if a.all else [root]
    if a.all and not runs:
        print(f"no runs found under {root}", file=sys.stderr)
        return 1
    failed = 0
    for run in runs:
        res = check_run(run)
        system = res["summary"].get("system")
        if a.all and system not in OURS:
            print(f"info {run}: {system}, {json.dumps(res['summary'], sort_keys=True)}")
            continue
        print(
            json.dumps(res, indent=2) if not a.all else f"{'ok  ' if res['ok'] else 'FAIL'} {run}"
        )
        failed += not res["ok"]
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Turn recorded runs into numbers and tables, from the raw logs only.

A run directory (see `record.py`) holds `chaos.jsonl`, `receiver.jsonl` and `provider.jsonl`,
plain or gzipped. Every number here is counted from those lines, so it can be checked by hand.
Nobody types a number into the README. `report.py` fills the README template from this module.
"""

from __future__ import annotations

import gzip
import itertools
import json
import math
import re
import statistics
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agentqueue.chaos import interval

ROOT = Path(__file__).resolve().parents[2]
RECORD_DIR = ROOT / "results" / "record"
SYSTEMS = ("agentqueue", "agentqueue-pg", "naive", "huey")
BACKENDS = {"agentqueue": "SQLite", "agentqueue-pg": "PostgreSQL"}
SYSTEM_LABEL = {
    "agentqueue": "agentqueue",
    "agentqueue-pg": "agentqueue (Postgres)",
    "naive": "naive retry loop",
    "huey": "huey (SQLite)",
}


def read_log(run: Path, name: str) -> list[dict[str, Any]]:
    for suffix in ("", ".gz"):
        p = run / f"{name}.jsonl{suffix}"
        if p.exists():
            opener = gzip.open if suffix else open
            with opener(p, "rt", encoding="utf-8") as f:
                return [json.loads(line) for line in f if line.strip()]
    return []


def step_latencies(history: list[dict[str, Any]]) -> dict[str, list[float]]:
    """Seconds each saved step took, from the store's history.

    A step is timed from the claim, the replay or the step saved just before it on the same job,
    so a step that was redone after a kill is timed from the new claim. "model" steps made a
    model call. "effect" steps made none and only wrote an outbox entry, so their time is the
    cost of the store's own transaction.
    """
    last: dict[int, float] = {}
    out: dict[str, list[float]] = {"model": [], "effect": []}
    for e in history:
        job, data = e.get("job_id"), e.get("data", {})
        if job is None:
            continue
        if e["event"] == "step_replay" or (e["event"] == "move" and data.get("ev") == "claim"):
            last[job] = e["t"]
        elif e["event"] == "step_commit":
            if job in last:
                if data.get("calls"):
                    out["model"].append(e["t"] - last[job])
                elif data.get("emits"):
                    out["effect"].append(e["t"] - last[job])
            last[job] = e["t"]
    return out


def percentile(values: list[float], q: float) -> float:
    """Nearest rank: the smallest value with at least a share q of the values at or below it."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(q * len(ordered)) - 1)]


def run_metrics(run: Path) -> dict[str, Any]:
    """Count one run's outcomes from its raw logs."""
    chaos = read_log(run, "chaos")
    meta = next(e for e in chaos if e.get("event") == "meta")
    end: dict[str, Any] = next((e for e in reversed(chaos) if e.get("event") == "end"), {})
    kills = sum(1 for e in chaos if e.get("event") == "kill")
    jobs = int(meta["jobs"])

    deliveries = read_log(run, "receiver")
    applied = Counter(d["job"] for d in deliveries if d["applied"])
    duplicates = sum(n - 1 for n in applied.values())
    redeliveries = sum(1 for d in deliveries if not d["applied"])

    requests = read_log(run, "provider")
    distinct = {(r.get("job"), r.get("prompt_hash")) for r in requests}
    repeated = len(requests) - len(distinct)
    wall = float(end.get("wall_s", 0.0))
    return {
        "system": meta["system"],
        "model": meta["model"],
        "seed": int(meta["seed"]),
        "jobs": jobs,
        "completion_rate": len(applied) / jobs if jobs else 0.0,
        "missing_effects": jobs - len(applied),
        "duplicate_effects": duplicates,
        "redeliveries": redeliveries,
        "model_requests": len(requests),
        "repeated_calls": repeated,
        "kills": kills,
        "wall_s": wall,
        "finished": end.get("reason") == "finished",
        "duplicates_per_kill": duplicates / kills if kills else None,
        "repeated_per_kill": repeated / kills if kills else None,
        "upstream": meta.get("upstream", {}),
        "date": _utc_date(meta.get("started")),
        "database": meta.get("database", ""),
        "step_s": step_latencies(read_log(run, "history")),
        "dir": str(run),
    }


def find_runs(record_dir: Path = RECORD_DIR, run_id: str | None = None) -> list[Path]:
    """Run directories under `record_dir/<run_id>/<system>/<slug>/seed<N>`."""
    ids = [run_id] if run_id else sorted(p.name for p in record_dir.glob("*") if p.is_dir())
    out: list[Path] = []
    for rid in ids:
        out += sorted(p.parent for p in (record_dir / rid).glob("*/*/seed*/chaos.jsonl*"))
    return out


def latest_run_id(record_dir: Path = RECORD_DIR) -> str | None:
    """The newest `main-N` run that has recorded runs in it."""
    mains = []
    for p in record_dir.glob("main-*"):
        m = re.fullmatch(r"main-(\d+)", p.name)
        if m and find_runs(record_dir, p.name):
            mains.append((int(m.group(1)), p.name))
    return max(mains)[1] if mains else None


def sign_flip_p(diffs: list[float]) -> float:
    """Exact two-sided paired sign-flip test of "the mean difference is zero".

    With n pairs it tries all 2^n sign patterns. The smallest p it can give is 2 / 2^n."""
    if not diffs or all(d == 0 for d in diffs):
        return 1.0
    obs = abs(sum(diffs))
    hits = sum(
        1
        for signs in itertools.product((1, -1), repeat=len(diffs))
        if abs(sum(s * d for s, d in zip(signs, diffs, strict=True))) >= obs - 1e-12
    )
    return float(hits / 2 ** len(diffs))


def aggregate(runs: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    """Per (model, system): each metric as mean and 95% interval over seeds."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for r in runs:
        groups.setdefault((r["model"], r["system"]), []).append(r)
    out = {}
    for key, rs in sorted(groups.items()):
        row: dict[str, Any] = {"n_runs": len(rs), "seeds": sorted(r["seed"] for r in rs)}
        for m in (
            "completion_rate",
            "duplicate_effects",
            "missing_effects",
            "redeliveries",
            "repeated_calls",
            "model_requests",
            "kills",
            "wall_s",
        ):
            row[m] = interval([float(r[m]) for r in rs])
        rates = [r["duplicates_per_kill"] for r in rs if r["duplicates_per_kill"] is not None]
        row["duplicates_per_kill"] = interval(rates) if rates else None
        calls = [r["repeated_per_kill"] for r in rs if r["repeated_per_kill"] is not None]
        row["repeated_per_kill"] = interval(calls) if calls else None
        row["totals"] = {
            m: sum(r[m] for r in rs)
            for m in ("duplicate_effects", "missing_effects", "repeated_calls", "kills", "jobs")
        }
        out[key] = row
    return out


def paired(
    runs: list[dict[str, Any]], other: str, metric: str = "duplicate_effects"
) -> dict[str, Any] | None:
    """agentqueue against `other` on the same (model, seed). Positive means `other` is worse."""
    by = {(r["model"], r["seed"], r["system"]): r[metric] for r in runs}
    pairs = sorted((m, s) for (m, s, sys_) in by if sys_ == "agentqueue" and (m, s, other) in by)
    if not pairs:
        return None
    diffs = [float(by[m, s, other] - by[m, s, "agentqueue"]) for m, s in pairs]
    return {
        "other": other,
        "metric": metric,
        "pairs": len(diffs),
        "mean_difference": statistics.fmean(diffs),
        "p": sign_flip_p(diffs),
        "min_p": 2 / 2 ** len(diffs),
    }


PAIRED_METRICS = ("duplicate_effects", "missing_effects", "repeated_calls")
METRIC_LABEL = {
    "duplicate_effects": "duplicate effects per run",
    "missing_effects": "missing effects per run",
    "repeated_calls": "repeated model calls per run",
}


def load(run_id: str | None = None, record_dir: Path = RECORD_DIR) -> dict[str, Any] | None:
    rid = run_id or latest_run_id(record_dir)
    if rid is None:
        return None
    runs = [run_metrics(p) for p in find_runs(record_dir, rid)]
    runs = [r for r in runs if r["finished"] or r["kills"] > 0]
    if not runs:
        return None
    return {
        "run_id": rid,
        "runs": runs,
        "table": aggregate(runs),
        "paired": [
            p
            for metric in PAIRED_METRICS
            for o in ("naive", "huey")
            if (p := paired(runs, o, metric))
        ],
        "models": sorted({r["model"] for r in runs}),
        "seeds": sorted({r["seed"] for r in runs}),
        "jobs": runs[0]["jobs"],
    }


def _fmt(m: dict[str, Any] | None, fmt: str = "{:.1f}", scale: float = 1.0, unit: str = "") -> str:
    if m is None:
        return "n/a"
    mean = fmt.format(m["mean"] * scale)
    if m["lo"] is None:
        return mean + unit
    lo = fmt.format(max(m["lo"], 0.0) * scale)
    hi = fmt.format(min(m["hi"] * scale, 100.0) if unit == "%" else m["hi"] * scale)
    if lo == hi == mean:
        return f"{mean}{unit} (same on every seed)"
    return f"{mean}{unit} [{lo}, {hi}]"


def _md(headers: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    lines += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(lines)


def table_rows(data: dict[str, Any]) -> list[list[str]]:
    rows = []
    for (model, system), r in data["table"].items():
        rows.append(
            [
                model,
                SYSTEM_LABEL.get(system, system),
                str(r["n_runs"]),
                _fmt(r["completion_rate"], "{:.1f}", 100, "%"),
                _fmt(r["duplicate_effects"]),
                _fmt(r["missing_effects"]),
                _fmt(r["repeated_calls"]),
                _fmt(r["kills"], "{:.0f}"),
                _fmt(r["duplicates_per_kill"], "{:.2f}"),
                _fmt(r["repeated_per_kill"], "{:.2f}"),
            ]
        )
    return rows


TABLE_HEADERS = [
    "Model",
    "System",
    "Runs",
    "Jobs with an effect",
    "Duplicate effects per run",
    "Missing effects per run",
    "Repeated model calls per run",
    "Kills per run",
    "Duplicates per kill",
    "Repeated calls per kill",
]


def render_table(data: dict[str, Any] | None) -> str:
    if data is None:
        return "No recorded runs yet. See `docs/RUNBOOK.md` to start one."
    return _md(TABLE_HEADERS, table_rows(data))


def render_paired(data: dict[str, Any] | None) -> str:
    if data is None:
        return ""
    lines = []
    for p in data["paired"]:
        lines.append(
            f"- {METRIC_LABEL[p['metric']]}, {SYSTEM_LABEL[p['other']]} minus agentqueue over"
            f" {p['pairs']} paired runs (same model and seed): mean difference"
            f" {p['mean_difference']:.1f}, exact sign-flip p = {p['p']:.3f} (the smallest p this"
            f" many pairs can give is {p['min_p']:.3f})."
        )
    dup = next(
        (p for p in data["paired"] if p["other"] == "naive" and p["metric"] == "duplicate_effects"),
        None,
    )
    if dup:
        verdict = "clears" if dup["p"] < 0.05 else "does not clear"
        lines.append(
            f"\nAn exact sign-flip test on {dup['pairs']} pairs cannot give a p below"
            f" {dup['min_p']:.3f}. The difference in duplicate effects between the naive loop and"
            f" agentqueue ({dup['mean_difference']:.1f} per run, p = {dup['p']:.3f}) {verdict}"
            " the usual 0.05 bar with this many runs."
        )
    return "\n".join(lines)


def _utc_date(started: float | None) -> str:
    return datetime.fromtimestamp(started, UTC).date().isoformat() if started else "date unknown"


def render_meta(data: dict[str, Any] | None, link_base: str = "") -> str:
    if data is None:
        return "No recorded runs yet."
    up = {}
    for r in data["runs"]:
        up[r["model"]] = r["upstream"]
    ver = next((u.get("version") for u in up.values() if u.get("version")), "unknown")
    return (
        f"Run `{data['run_id']}` (real-model lane, {min(r['date'] for r in data['runs'])}):"
        f" {len(data['models'])} models ({', '.join(data['models'])}),"
        f" seeds {', '.join(str(s) for s in data['seeds'])}, {data['jobs']} jobs per run,"
        f" Ollama {ver} on a GitHub-hosted runner, CPU only. Brackets hold a 95% t interval over"
        f" the seeds. Source files: [results/record/{data['run_id']}]({link_base}results/record/"
        f"{data['run_id']}/)."
    )


def system_totals(data: dict[str, Any]) -> dict[str, dict[str, float]]:
    """Counts per system, added over every model and seed."""
    out: dict[str, dict[str, float]] = {}
    for r in data["runs"]:
        t = out.setdefault(
            r["system"],
            {
                "runs": 0,
                "jobs": 0,
                "applied": 0,
                "duplicate_effects": 0,
                "missing_effects": 0,
                "repeated_calls": 0,
                "kills": 0,
            },
        )
        t["runs"] += 1
        t["jobs"] += r["jobs"]
        t["applied"] += r["jobs"] - r["missing_effects"]
        for m in ("duplicate_effects", "missing_effects", "repeated_calls", "kills"):
            t[m] += r[m]
    return out


def summary(data: dict[str, Any]) -> dict[str, Any]:
    """The run's totals, paired tests and median effect-only step, for pages to link to."""
    effect: dict[str, float] = {}
    for system, label in BACKENDS.items():
        values = [v for r in data["runs"] if r["system"] == system for v in r["step_s"]["effect"]]
        if values:
            effect[label] = round(percentile(values, 0.5) * 1000, 3)
    return {
        "run_id": data["run_id"],
        "lane": "real model",
        "date": min(r["date"] for r in data["runs"]),
        "models": data["models"],
        "seeds": data["seeds"],
        "jobs_per_run": data["jobs"],
        "source": "Counted from the raw logs in this folder by agentqueue.record_report.",
        "systems": system_totals(data),
        "paired": data["paired"],
        "effect_step_p50_ms": effect,
    }


def render_headline(data: dict[str, Any] | None) -> str:
    if data is None:
        return "No recorded runs yet."
    t = system_totals(data)
    aq, nv, hu = t.get("agentqueue"), t.get("naive"), t.get("huey")
    pg = t.get("agentqueue-pg")
    parts = []
    if aq:
        parts.append(
            f"**agentqueue** applied {int(aq['duplicate_effects'])} duplicate side effects and"
            f" lost {int(aq['missing_effects'])} of {int(aq['jobs']):,} jobs across"
            f" {int(aq['runs'])} runs and {int(aq['kills'])} worker SIGKILLs."
        )
    if nv:
        per = nv["repeated_calls"] / nv["kills"] if nv["kills"] else 0.0
        parts.append(
            f"A **naive retry loop** applied {int(nv['duplicate_effects'])} duplicate side effects"
            f" and repeated {int(nv['repeated_calls'])} model calls ({per:.1f} per kill)."
        )
    if aq and aq["kills"]:
        parts.append(
            f"agentqueue repeated {int(aq['repeated_calls'])} model calls"
            f" ({aq['repeated_calls'] / aq['kills']:.2f} per kill): a call that was in flight when"
            " its worker died has no saved result, so the step runs again. These repeat counts are"
            " not like for like, because agentqueue sends fewer calls per minute under its own"
            " rate limit and so has fewer in flight at each kill."
        )
    if pg:
        parts.append(
            f"agentqueue on its PostgreSQL backend applied {int(pg['duplicate_effects'])} duplicate side"
            f" effects and lost {int(pg['missing_effects'])} of {int(pg['jobs']):,} jobs across"
            f" {int(pg['runs'])} runs and {int(pg['kills'])} worker SIGKILLs."
        )
    if hu:
        parts.append(
            f"**huey** lost {int(hu['missing_effects'])} of {int(hu['jobs']):,} jobs"
            f" ({100 * hu['missing_effects'] / hu['jobs']:.1f}%)."
        )
    return " ".join(parts)


def render_outside(data: dict[str, Any] | None) -> str:
    if data is None:
        return "No recorded runs yet."
    t = system_totals(data)
    aq, hu, nv = t.get("agentqueue"), t.get("huey"), t.get("naive")
    if not (aq and hu and nv):
        return "The comparison needs agentqueue, huey and the naive loop in the same run."
    aq_pct = 100 * aq["applied"] / aq["jobs"]
    hu_pct = 100 * hu["applied"] / hu["jobs"]
    p_missing = next(
        (p for p in data["paired"] if p["other"] == "huey" and p["metric"] == "missing_effects"),
        None,
    )
    p_text = (
        f" The paired test over {p_missing['pairs']} runs gives p = {p_missing['p']:.3f}."
        if p_missing
        else ""
    )
    return (
        "**Reference: [huey](https://pypi.org/project/huey/) on its SQLite queue, a library this"
        " project did not write.** Same workload, same chaos seeds, same receiver, same model"
        f" proxy. Jobs that ended with a side effect: agentqueue {aq_pct:.1f}%, huey"
        f" {hu_pct:.1f}%. The gap is {aq_pct - hu_pct:.1f} percentage points.{p_text}\n\n"
        "The reason for the gap: huey takes a task off its queue when a worker picks it up. A"
        " worker that is SIGKILLed while it runs the task takes the task with it, and nothing"
        " retries it. agentqueue keeps the job in the file with a lease, so the next worker finds"
        " it when the lease runs out. huey's retries cover exceptions, not a dead process. The"
        f" naive loop has the opposite problem: it never loses a job, and it sent"
        f" {int(nv['duplicate_effects'])} duplicate emails in {int(nv['runs'])} runs because a"
        " worker killed between the send and the next step starts that item again.\n\n"
        "What this does not show: huey is built for a different job. It does not promise to"
        " survive a hard kill, and a supervisor that re-enqueues lost tasks could close much of"
        " the gap. The point of the comparison is the cost of that supervision when you write it"
        " yourself."
    )


NO_BACKENDS = "No recorded run has both backends yet."


def _p50_p99(values: list[float], fmt: str) -> str:
    if not values:
        return "n/a"
    return " / ".join(fmt.format(percentile(values, q) * 1000) for q in (0.5, 0.99))


def render_backends(data: dict[str, Any] | None) -> str:
    """SQLite against PostgreSQL in the same run: throughput and p50 and p99 step latency."""
    if data is None or not set(BACKENDS) <= {r["system"] for r in data["runs"]}:
        return NO_BACKENDS
    rows = []
    for model in data["models"]:
        for system, label in BACKENDS.items():
            rs = [r for r in data["runs"] if r["model"] == model and r["system"] == system]
            if not rs:
                continue
            rate = interval(
                [(r["jobs"] - r["missing_effects"]) / r["wall_s"] * 60 for r in rs if r["wall_s"]]
            )
            model_s = [v for r in rs for v in r["step_s"]["model"]]
            effect_s = [v for r in rs for v in r["step_s"]["effect"]]
            rows.append(
                [
                    model,
                    label,
                    str(len(rs)),
                    _fmt(rate),
                    _p50_p99(model_s, "{:.0f}"),
                    _p50_p99(effect_s, "{:.1f}"),
                ]
            )
    table = _md(
        [
            "Model",
            "Backend",
            "Runs",
            "Jobs per minute",
            "Model step p50 / p99 (ms)",
            "Effect-only step p50 / p99 (ms)",
        ],
        rows,
    )
    versions = sorted({r["database"] for r in data["runs"] if r["database"]})
    on = f" Databases: {', '.join(versions)}." if versions else ""
    return (
        f"{table}\n\n"
        "Both ran in the same workflow run with the same workload, chaos seeds and request"
        " budget, so the budget and the model set the pace and jobs per minute says little about the databases. The"
        " last column is a step with no model call, so it is close to the cost of one store"
        " transaction. It is not a like for like durability test: the SQLite store runs with"
        " `synchronous=NORMAL`, which does not flush to disk on every commit, and PostgreSQL"
        f" does by default.{on}"
    )

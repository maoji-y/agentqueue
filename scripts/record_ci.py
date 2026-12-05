#!/usr/bin/env python3
"""Helpers for .github/workflows/record.yml. Standard library only.

record_ci.py plan REQUEST.json      validate the request, print the job matrix to $GITHUB_OUTPUT
record_ci.py collect ARTIFACTS OUT  file each run's artifact under OUT/<run_id>/... and write status.json
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

SYSTEMS = {"agentqueue", "agentqueue-pg", "naive", "huey"}
# agentqueue-pg needs a Postgres server, so a request has to name it.
DEFAULT_SYSTEMS = ["agentqueue", "huey", "naive"]
MODEL = re.compile(r"^[a-z0-9][a-z0-9._-]{0,40}(:[a-z0-9][a-z0-9._-]{0,20})?$")
RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,40}$")


def slug(model: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", model.lower()).strip("_")


def plan(request: dict) -> dict:
    """Check every field. The values reach shell commands, so only plain tokens pass."""
    if not RUN_ID.match(str(request.get("run_id", ""))):
        raise ValueError("run_id must be letters, digits, dot, dash or underscore")
    models, seeds = request.get("models"), request.get("seeds")
    systems = request.get("systems", DEFAULT_SYSTEMS)
    if not models or not all(isinstance(m, str) and MODEL.match(m) for m in models):
        raise ValueError("models must be a list of Ollama tags such as qwen2.5:1.5b")
    if not seeds or not all(isinstance(s, int) and 0 <= s < 10**6 for s in seeds):
        raise ValueError("seeds must be a list of small integers")
    if not set(systems) <= SYSTEMS:
        raise ValueError(f"systems must be among {sorted(SYSTEMS)}")
    opts = {
        "jobs": 200, "workers": 2, "kill_min_s": 20, "kill_max_s": 60, "rpm": 20,
        "deadline_s": 3000, "quiet_s": 60,
    }  # fmt: skip
    for k, default in opts.items():
        v = request.get(k, default)
        if not isinstance(v, int | float) or v <= 0:
            raise ValueError(f"{k} must be a positive number")
        opts[k] = v
    include = [
        {"system": sy, "model": m, "slug": slug(m), "seed": sd}
        for m in models
        for sd in seeds
        for sy in systems
    ]
    return {"run_id": request["run_id"], "matrix": {"include": include}, "options": opts}


def collect(artifacts: Path, out: Path, run_id: str) -> dict:
    """Move each artifact's files to OUT/RUN_ID/<system>/<model slug>/seed<N>/.

    A run id that is already filed is left alone. A push can start the workflow again without a
    new request (a new branch that carries request.json), and that must not replace results the
    README quotes. "Run workflow" by hand is a deliberate rerun, so it may replace them.
    """
    status = {"run_id": run_id, "runs": [], "failed": []}
    by_hand = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
    if (out / run_id / "status.json").exists() and not by_hand:
        return {**status, "skipped": f"{run_id} is already filed"}
    for art in sorted(p for p in artifacts.iterdir() if p.is_dir()):
        chaos = next(iter(art.glob("chaos.jsonl*")), None)
        job_status = art / "job-status.json"
        info = json.loads(job_status.read_text()) if job_status.exists() else {}
        if chaos is None:
            status["failed"].append({"artifact": art.name, "job": info})
            continue
        import gzip

        opener = gzip.open if chaos.suffix == ".gz" else open
        with opener(chaos, "rt") as f:
            meta = json.loads(f.readline())
        dest = out / run_id / meta["system"] / slug(meta["model"]) / f"seed{meta['seed']}"
        dest.mkdir(parents=True, exist_ok=True)
        for f in art.iterdir():
            if f.name != "job-status.json":
                (dest / f.name).write_bytes(f.read_bytes())
        status["runs"].append({"dir": str(dest.relative_to(out)), "job": info})
    (out / run_id).mkdir(parents=True, exist_ok=True)
    (out / run_id / "status.json").write_text(json.dumps(status, indent=2) + "\n")
    return status


def main(argv: list[str]) -> int:
    if len(argv) >= 3 and argv[1] == "plan":
        p = plan(json.loads(Path(argv[2]).read_text()))
        lines = {k: json.dumps(v) if not isinstance(v, str) else v for k, v in p.items()}
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            for k, v in lines.items():
                f.write(f"{k}={v}\n")
        print(json.dumps(p, indent=2))
        return 0
    if len(argv) >= 4 and argv[1] == "collect":
        s = collect(Path(argv[2]), Path(argv[3]), argv[4] if len(argv) > 4 else "unknown")
        print(json.dumps(s, indent=2))
        return 0 if not s["failed"] else 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

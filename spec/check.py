#!/usr/bin/env python3
"""A small explicit-state model checker for the lease, heartbeat, replay and outbox protocol.

It visits every state that two workers can reach on one job, breadth first, so a reported
counterexample is a shortest one. It is a model of the protocol, not of the code: each action
below stands for one transaction or one network call in `store.py`, `worker.py` and
`outbox.py`. `AgentQueue.tla` describes the same machine.

A worker process runs a job or dispatches one outbox entry, never both, as in `worker.work`.
It can die between any two actions, at most `max_crashes` times in total. A live worker can
stall until its lease ends, at most `max_stalls` times. A dead worker's leases end for free.

Not modelled, so nothing here speaks about them: retries after errors, permanent failure, rate
waits, requeue, failed sends and dead outbox entries, priorities and prune. There is one job.

Checked in every state:
  - no effect is applied twice by the receiver
  - every saved step has an outbox entry, so no effect is lost
  - no entry is marked sent unless the receiver applied it
  - a job succeeds only with every step saved
  - the lease holder's view of the saved steps is current
And over the whole graph: from every reachable state some path still leads to a finished job
(succeeded or dead) with every saved effect sent.

Usage:
  check.py                          print the result of each configuration
  check.py --out results/model.json write them
  check.py --check results/model.json  fail if the file differs from a fresh run
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import deque
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from pathlib import Path

# The job state changes the model uses. A test checks them against agentqueue.states.
USED_TRANSITIONS = (
    ("queued", "claim"),
    ("running", "succeed"),
    ("running", "recover"),
    ("running", "recover_exhaust"),
)


@dataclass(frozen=True)
class Config:
    workers: int = 2
    steps: int = 3
    max_attempts: int = 4
    max_crashes: int = 3
    max_stalls: int = 3
    dedupe: bool = True  # the receiver applies each dedupe key once
    atomic_outbox: bool = True  # step result and outbox entry commit together
    pid_check: bool = True  # SQLite: a dead process loses its lease at once
    recover: bool = True  # claim returns the jobs of dead workers to the queue


# A worker is (what it does, lease token, step or entry index, its outbox lease is live).
IDLE = ("idle", 0, 0, False)
HOLDS_JOB = ("run", "body", "emit")

# job is (state, token, lease is live, attempts)
State = tuple  # (job, saved steps, outbox, applied, workers, crashes, stalls)


def initial(cfg: Config) -> State:
    return (
        ("queued", 0, False, 0),
        0,
        ("none",) * cfg.steps,
        (0,) * cfg.steps,
        (IDLE,) * cfg.workers,
        0,
        0,
    )


def canonical(s: State) -> State:
    """Workers are alike, so states that differ only in which worker is which are one state."""
    return (*s[:4], tuple(sorted(s[4])), *s[5:])


def _set(t: tuple, i: int, v: object) -> tuple:
    return (*t[:i], v, *t[i + 1 :])


def successors(s: State, cfg: Config) -> Iterator[tuple[str, State]]:
    job, saved, outbox, applied, workers, crashes, stalls = s
    state, token, live, attempts = job
    holder = state == "running" and any(w[0] in HOLDS_JOB and w[1] == token for w in workers)

    def make(**kw: object) -> State:
        return (
            kw.get("job", job),
            kw.get("saved", saved),
            kw.get("outbox", outbox),
            kw.get("applied", applied),
            kw.get("workers", workers),
            kw.get("crashes", crashes),
            kw.get("stalls", stalls),
        )

    # Time passes.
    if state == "running" and live:
        if not holder:
            yield "the dead worker's lease ends", make(job=(state, token, False, attempts))
        elif stalls < cfg.max_stalls:
            yield (
                "the worker that holds the job stalls until its lease ends",
                make(job=(state, token, False, attempts), stalls=stalls + 1),
            )

    for n, w in enumerate(workers):
        who = f"worker {chr(ord('A') + n)}"
        pc, tok, i, leased = w
        owns = state == "running" and token == tok

        def to(new: tuple, n: int = n) -> tuple:
            return _set(workers, n, new)

        if pc == "idle":
            if state == "queued":
                a = attempts + 1
                yield (
                    f"{who} claims the job, attempt {a}, with {saved} step(s) already saved",
                    make(job=("running", a, True, a), workers=to(("run", a, saved, False))),
                )
            if cfg.recover and state == "running":
                if not live or (cfg.pid_check and not holder):
                    new = "queued" if attempts < cfg.max_attempts else "dead"
                    yield (
                        f"{who} finds the job's worker gone and moves it to {new}",
                        make(job=(new, 0, False, attempts)),
                    )
            for e in range(cfg.steps):
                taken = any(x[0] in ("send", "mark") and x[2] == e and x[3] for x in workers)
                if outbox[e] == "pending" and not taken:
                    yield (
                        f"{who} takes outbox entry {e + 1}",
                        make(workers=to(("send", 0, e, True))),
                    )
            continue

        if pc == "run":
            if i < cfg.steps:
                yield (
                    f"{who} runs the body of step {i + 1}",
                    make(workers=to(("body", tok, i, False))),
                )
            elif owns:
                yield (
                    f"{who} finishes the job",
                    make(job=("succeeded", 0, False, attempts), workers=to(IDLE)),
                )
            else:
                yield (
                    f"{who} tries to finish, has lost its lease and gives up",
                    make(workers=to(IDLE)),
                )
        elif pc == "body":
            if not owns:
                yield (
                    f"{who} tries to save step {i + 1}, has lost its lease and gives up",
                    make(workers=to(IDLE)),
                )
            else:
                new_job = (state, token, True, attempts)
                if cfg.atomic_outbox:
                    yield (
                        f"{who} saves step {i + 1} and its outbox entry in one transaction",
                        make(
                            job=new_job,
                            saved=i + 1,
                            outbox=_set(outbox, i, "pending"),
                            workers=to(("run", tok, i + 1, False)),
                        ),
                    )
                else:
                    yield (
                        f"{who} saves step {i + 1}, with the outbox entry still to write",
                        make(job=new_job, saved=i + 1, workers=to(("emit", tok, i, False))),
                    )
        elif pc == "emit":
            yield (
                f"{who} writes the outbox entry of step {i + 1}",
                make(outbox=_set(outbox, i, "pending"), workers=to(("run", tok, i + 1, False))),
            )
        elif pc == "send":
            again = " again" if applied[i] else ""
            drops = cfg.dedupe and applied[i] > 0
            effect = "which drops the repeat" if drops else "which applies it"
            yield (
                f"{who} sends effect {i + 1} to the receiver{again}, {effect}",
                make(
                    applied=applied if drops else _set(applied, i, min(applied[i] + 1, 2)),
                    workers=to(("mark", 0, i, leased)),
                ),
            )
        elif pc == "mark":
            yield (
                f"{who} marks entry {i + 1} sent",
                make(outbox=_set(outbox, i, "sent"), workers=to(IDLE)),
            )

        # A live job holder renews its lease (the heartbeat).
        if pc in HOLDS_JOB and owns and not live:
            yield f"{who} renews its lease", make(job=(state, token, True, attempts))
        # A dispatcher's own lease on its entry can end while it stalls.
        if pc in ("send", "mark") and leased and stalls < cfg.max_stalls:
            yield (
                f"{who} stalls until its lease on entry {i + 1} ends",
                make(workers=to((pc, 0, i, False)), stalls=stalls + 1),
            )
        if crashes < cfg.max_crashes:
            where = {
                "run": "between steps",
                "body": f"before step {i + 1} is saved",
                "emit": f"after saving step {i + 1} and before writing its outbox entry",
                "send": f"before sending effect {i + 1}",
                "mark": f"after sending effect {i + 1} and before marking it sent",
            }[pc]
            yield f"{who} dies {where}, and restarts", make(workers=to(IDLE), crashes=crashes + 1)


def violation(s: State, cfg: Config) -> str | None:
    (state, token, _, _), saved, outbox, applied, workers, _, _ = s
    if max(applied) > 1:
        return "an effect was applied twice"
    for i in range(cfg.steps):
        if i < saved and outbox[i] == "none":
            if not any(w[0] == "emit" and w[2] == i for w in workers):
                return "a saved step has no outbox entry, so its effect is lost"
        if outbox[i] == "sent" and not applied[i]:
            return "an effect was marked sent but never applied"
    if state == "succeeded" and saved != cfg.steps:
        return "a job succeeded without every step"
    for w in workers:
        if w[0] in ("run", "body") and state == "running" and w[1] == token and w[2] != saved:
            return "the lease holder's view of the saved steps is stale"
    return None


def done(s: State) -> bool:
    (state, *_), saved, outbox = s[0], s[1], s[2]
    if state == "succeeded":
        return all(e == "sent" for e in outbox)
    return state == "dead" and all(e == "sent" for e in outbox[:saved])


@dataclass
class Result:
    states: int
    transitions: int
    violation: str | None
    trace: list[str]


def check(cfg: Config) -> Result:
    start = initial(cfg)
    first = canonical(start)
    ids = {first: 0}
    parent: list[tuple[int, str]] = [(-1, "")]
    before: list[list[int]] = [[]]
    finished: list[int] = []
    queue = deque([(0, start)])
    transitions = 0

    def trace(k: int) -> list[str]:
        out = []
        while k:
            k, label = parent[k]
            out.append(label)
        return out[::-1]

    while queue:
        k, s = queue.popleft()
        if done(s):
            finished.append(k)
        for label, t in successors(s, cfg):
            transitions += 1
            key = canonical(t)
            j = ids.get(key)
            if j is None:
                j = ids[key] = len(parent)
                parent.append((k, label))
                before.append([])
                bad = violation(t, cfg)
                if bad:
                    return Result(len(ids), transitions, bad, trace(j))
                queue.append((j, t))
            before[j].append(k)

    # Walk backwards from the finished states. A state that is never reached cannot finish.
    can_finish = bytearray(len(parent))
    for k in finished:
        can_finish[k] = 1
    todo = list(finished)
    while todo:
        for k in before[todo.pop()]:
            if not can_finish[k]:
                can_finish[k] = 1
                todo.append(k)
    stuck = can_finish.find(0)
    if stuck >= 0:
        return Result(
            len(ids), transitions, "no path leads to a finished job with every effect sent",
            trace(stuck),
        )  # fmt: skip
    return Result(len(ids), transitions, None, [])


CONFIGS = {
    "as built": Config(),
    "as built, PostgreSQL leases": Config(pid_check=False),
    "no dedupe": Config(dedupe=False),
    "no atomic outbox": Config(atomic_outbox=False),
}
EXPECTED = {
    "as built": None,
    "as built, PostgreSQL leases": None,
    "no dedupe": "an effect was applied twice",
    "no atomic outbox": "a saved step has no outbox entry, so its effect is lost",
}


def run_all() -> dict:
    configs = []
    for name, cfg in CONFIGS.items():
        r = check(cfg)
        d = asdict(cfg)
        bounds = {
            k: d[k] for k in ("workers", "steps", "max_attempts", "max_crashes", "max_stalls")
        }
        configs.append({"name": name, "bounds": bounds, **asdict(r)})
    return {"checker": "spec/check.py", "configs": configs}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--out", help="write the results as JSON")
    ap.add_argument("--check", help="fail if this results file differs from a fresh run")
    a = ap.parse_args(argv)
    data = run_all()
    bad = 0
    for c in data["configs"]:
        ok = c["violation"] == EXPECTED[c["name"]]
        bad += not ok
        print(
            f"{'ok  ' if ok else 'FAIL'} {c['name']}: {c['states']} states, "
            f"{c['violation'] or 'every invariant holds'}"
        )
        for n, line in enumerate(c["trace"], 1):
            print(f"      {n}. {line}")
    text = json.dumps(data, indent=2) + "\n"
    if a.out:
        Path(a.out).write_text(text)
    if a.check and Path(a.check).read_text() != text:
        print(f"{a.check} differs from a fresh run, write it again with --out", file=sys.stderr)
        bad += 1
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())

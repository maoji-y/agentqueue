"""Glue for the in-browser demo. It runs under Pyodide and under plain CPython (the tests do).

The queue, the leases, the steps and the outbox are the real agentqueue package. Only three
things are stand-ins, because a browser tab has no sockets, no threads and no SIGKILL:

  * the "model" is a small function that picks a label, so there is no network call,
  * "crash worker" raises an exception that nothing catches, at the same crash points the real
    kill test uses, which leaves the job half done with its lease still held,
  * time is a fake clock, so "let the lease run out" is one click.
"""

from __future__ import annotations

import json
import os
import random
import tempfile
from typing import Any

from agentqueue import outbox, worker
from agentqueue.clock import FakeClock
from agentqueue.receiver import SqliteReceiver
from agentqueue.store import Store

TICKETS = [
    "I was charged twice this month",
    "The export button crashes the app",
    "Please cancel my plan",
    "My invoice total looks wrong",
    "The login page is very slow",
]
CRASH_POINTS = {
    "after_step_commit": "right after a step is saved",
    "after_step_fn": "while a step runs, before its result is saved",
    "dispatch_after_send": "after an email is sent, before it is marked sent",
}


class SimulatedKill(BaseException):
    """Stands in for SIGKILL. It is a BaseException so no `except Exception` can swallow it."""


class _Crash(worker.Crasher):
    def __init__(self, point: str | None):
        super().__init__(None)
        self.point = point
        self.fired = False

    def hit(self, point: str) -> None:
        if self.point == point and not self.fired:
            self.fired = True
            raise SimulatedKill(point)


class Demo:
    def __init__(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="agentqueue-demo-")
        self.clock = FakeClock()
        self.store = Store(os.path.join(self.dir, "queue.sqlite"), self.clock)
        self.receiver_path = os.path.join(self.dir, "receiver.sqlite")
        self.receiver = SqliteReceiver(self.receiver_path)
        self.rng = random.Random(1)
        self.model_calls = 0
        self.armed: str | None = None
        self.seen_seq = 0
        self.lines: list[str] = []
        self._register()
        for n, text in enumerate(TICKETS):
            self.store.submit("demo_ticket", {"n": n, "text": text}, f"demo-{n}")
        self._pull_history()

    # ---- the job -------------------------------------------------------------------------
    def _register(self) -> None:
        demo = self

        def summarize(text: str) -> str:
            demo.model_calls += 1
            return " ".join(text.split()[:5])

        def classify(summary: str) -> str:
            demo.model_calls += 1
            words = summary.lower()
            return "billing" if any(w in words for w in ("charged", "invoice", "plan")) else "bug"

        @worker.job("demo_ticket")
        def demo_ticket(ctx: worker.Context, payload: dict[str, Any]) -> dict[str, str]:
            summary = ctx.step("summarize", lambda: summarize(payload["text"]))
            label = ctx.step("classify", lambda: classify(summary))
            ctx.step(
                "notify",
                lambda: (
                    ctx.emit(
                        f"sqlite:{demo.receiver_path}", {"ticket": payload["n"], "label": label}
                    )
                    or "queued"
                ),
            )
            return {"label": label}

    # ---- the buttons ---------------------------------------------------------------------
    def arm_crash(self, point: str) -> str:
        if point not in CRASH_POINTS:
            raise ValueError(f"unknown crash point {point!r}")
        self.armed = point
        self.lines.append(f"armed: the worker will die {CRASH_POINTS[point]}")
        return self.snapshot()

    def work(self, max_jobs: int = 1) -> str:
        """Run a worker for up to `max_jobs` jobs, then let the dispatcher send what is due."""
        for _ in range(max_jobs):
            crash = _Crash(self.armed)
            try:
                if not worker.run_once(
                    self.store, {}, self.rng, crash=crash, lease_s=30.0, heartbeat=False
                ):
                    break
            except SimulatedKill as k:
                self.lines.append(f"WORKER KILLED {CRASH_POINTS.get(str(k), str(k))}")
                self.armed = None
                break
            if crash.fired:
                self.armed = None
        self._dispatch()
        return self.snapshot()

    def _dispatch(self) -> None:
        crash = _Crash(self.armed if self.armed == "dispatch_after_send" else None)
        try:
            while outbox.dispatch_once(self.store, self.rng, crash=crash):
                pass
        except SimulatedKill as k:
            self.lines.append(f"DISPATCHER KILLED {CRASH_POINTS.get(str(k), str(k))}")
            self.armed = None

    def expire_leases(self) -> str:
        self.clock.advance(31.0)
        self.lines.append("31 seconds pass: leases run out")
        return self.snapshot()

    # ---- what the page shows -------------------------------------------------------------
    def _pull_history(self) -> None:
        rows = self.store.conn.execute(
            "SELECT seq, event, job_id, data FROM history WHERE seq > ? ORDER BY seq",
            (self.seen_seq,),
        ).fetchall()
        for r in rows:
            self.seen_seq = r["seq"]
            d = json.loads(r["data"])
            j = r["job_id"]
            ev = r["event"]
            if ev == "move":
                text = {
                    "claim": f"worker claims job {j} (attempt {d.get('attempts')})",
                    "succeed": f"job {j} finished",
                    "recover": f"job {j} was held by a dead worker, back in the queue",
                    "retry": f"job {j} will retry",
                }.get(d["ev"])
                if text:
                    self.lines.append(text)
            elif ev == "step_commit":
                self.lines.append(f"job {j}: step '{d['name']}' ran and its result is saved")
            elif ev == "step_replay":
                self.lines.append(f"job {j}: step '{d['name']}' SKIPPED, saved result reused")
            elif ev == "send_attempt":
                self.lines.append(f"outbox: sending effect for job {j} (try {d['attempt']})")
            elif ev == "sent":
                self.lines.append(f"outbox: effect for job {j} marked sent")

    def snapshot(self) -> str:
        self._pull_history()
        jobs = []
        for r in self.store.conn.execute("SELECT id, state, attempts FROM jobs ORDER BY id"):
            jobs.append(
                {
                    "id": r["id"],
                    "state": r["state"],
                    "attempts": r["attempts"],
                    "steps": self.store.step_names(r["id"]),
                }
            )
        stats = self.receiver.stats()
        out = {
            "jobs": jobs,
            "model_calls": self.model_calls,
            "effects": stats["effects"],
            "deliveries": stats["deliveries"],
            "armed": self.armed,
            "log": self.lines[-400:],
        }
        return json.dumps(out)


_demo: Demo | None = None


def reset() -> str:
    global _demo
    _demo = Demo()
    return _demo.snapshot()


def call(method: str, *args: Any) -> str:
    if _demo is None:
        raise RuntimeError("call reset() first")
    return str(getattr(_demo, method)(*args))

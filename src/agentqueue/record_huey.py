"""The huey side of the comparison: the same ticket work as a huey task on a SQLite queue.

Run by `huey_consumer agentqueue.record_huey.huey`. Needs the optional `huey` package.
huey takes a task off its queue before it runs it, so a task that dies with its worker is not
retried. The comparison reports that behaviour as it is. It follows from how huey is built, and the
recorded runs show it.
"""

from __future__ import annotations

import json
import os

from huey import SqliteHuey

from agentqueue.record import run_ticket_plain

NAME = "agentqueue-compare"
huey = SqliteHuey(NAME, filename=os.environ.get("HUEY_DB", "huey.sqlite"))


@huey.task(retries=2, retry_delay=1)  # type: ignore[untyped-decorator]  # huey ships no type hints
def ticket_task(n: int) -> int:
    with open(os.environ["AGENTQUEUE_PLAIN_CFG"]) as f:
        cfg = json.load(f)
    run_ticket_plain(cfg, n)
    return n


def enqueue_all(db_path: str, jobs: int) -> None:
    """Put every job on the queue before any consumer starts."""
    h = SqliteHuey(NAME, filename=db_path)
    task = h.task(retries=2, retry_delay=1, name="ticket_task")(lambda n: n)
    for n in range(jobs):
        task(n)


def pending(db_path: str) -> int:
    n: int = SqliteHuey(NAME, filename=db_path).pending_count()
    return n

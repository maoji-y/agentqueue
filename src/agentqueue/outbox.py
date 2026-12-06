"""The outbox dispatcher: send each pending side effect with its dedupe key.

A step records its side effects in the outbox in the same transaction as its result. This
module sends them afterwards. A send can crash before or after the receiver applied the
effect, so delivery is at least once. The receiver's dedupe check makes the effect happen once.
"""

from __future__ import annotations

import json
import os
import random
from typing import TYPE_CHECKING, Any

from agentqueue import receiver
from agentqueue.errors import PermanentError, backoff
from agentqueue.store import Store, plain_text

if TYPE_CHECKING:
    from agentqueue.worker import Crasher

OUTBOX_MAX_ATTEMPTS = 20


def dispatch_once(
    store: Store, rng: random.Random, crash: Crasher | None = None, lease_s: float = 10.0
) -> bool:
    """Send one pending outbox entry. Returns False when nothing was due."""
    with store.tx() as c:
        now = store.clock.now()
        # Due entries, plus entries held by a dispatcher whose process is gone.
        rows = c.execute(
            "SELECT * FROM outbox WHERE state = 'pending' AND (lease_until <= ? OR owner_pid"
            " IS NOT NULL) ORDER BY lease_until <= ? DESC, id LIMIT 50 /*skip_locked*/",
            (now, now),
        ).fetchall()
        row = next(
            (r for r in rows if r["lease_until"] <= now or not store.owner_alive(r["owner_pid"])),
            None,
        )
        if row is None:
            return False
        c.execute(
            "UPDATE outbox SET lease_until = ?, attempts = attempts + 1, owner_pid = ? WHERE id = ?",
            (now + lease_s, os.getpid(), row["id"]),
        )
        store.log(
            c, "send_attempt", row["job_id"], key=row["dedupe_key"], attempt=row["attempts"] + 1
        )
    try:
        receiver.send(row["target"], row["dedupe_key"], json.loads(row["payload"]))
    except Exception as e:
        attempts = row["attempts"] + 1
        give_up = isinstance(e, PermanentError) or attempts >= OUTBOX_MAX_ATTEMPTS
        delay = backoff(attempts, rng, base=0.2, cap=10.0)
        with store.tx() as c:
            c.execute(
                # Only a pending entry: a faster dispatcher may have sent it in the meantime. The
                # key too: after a prune SQLite can give this row id to a new entry.
                "UPDATE outbox SET last_error = ?, lease_until = ?, owner_pid = NULL, state = ?"
                " WHERE id = ? AND dedupe_key = ? AND state = 'pending'",
                (
                    plain_text(f"{type(e).__name__}: {e}"),
                    store.clock.now() + delay,
                    "dead" if give_up else "pending",
                    row["id"],
                    row["dedupe_key"],
                ),
            )
        return True
    if crash:
        crash.hit("dispatch_after_send")
    with store.tx() as c:
        c.execute(
            "UPDATE outbox SET state = 'sent', sent_at = ?, owner_pid = NULL"
            " WHERE id = ? AND dedupe_key = ?",
            (store.clock.now(), row["id"], row["dedupe_key"]),
        )
        store.log(c, "sent", row["job_id"], key=row["dedupe_key"])
    if crash:
        crash.hit("dispatch_after_mark")
    return True


def outbox_pending(store: Store) -> int:
    n: int = store.conn.execute("SELECT COUNT(*) FROM outbox WHERE state = 'pending'").fetchone()[0]
    return n


def outbox_dead(store: Store) -> list[Any]:
    """Outbox entries the dispatcher gave up on: a permanent error or too many attempts."""
    rows: list[Any] = store.conn.execute(
        "SELECT id, job_id, dedupe_key, target, attempts, last_error FROM outbox"
        " WHERE state = 'dead' ORDER BY id"
    ).fetchall()
    return rows

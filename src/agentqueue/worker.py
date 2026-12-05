"""The worker: claim a job, replay its finished steps, run the next step, commit.

A job is a plain function `fn(ctx, payload)`. Inside it, `ctx.step(name, fn)` runs `fn` once
and saves its result. After a crash the same job function runs again from the top, and every
`ctx.step` that already finished returns its saved result without calling `fn`. This only
works if the job function makes the same calls in the same order every time, so it must not
read the clock or a random number outside a step.
"""

from __future__ import annotations

import json
import os
import random
import signal
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any, TypeVar

from agentqueue import adapter, ratelimit
from agentqueue.errors import (
    JobError,
    PermanentError,
    ServerError,
    TransientError,
    classify_status,
)
from agentqueue.outbox import dispatch_once, outbox_pending
from agentqueue.ratelimit import Limits, RateWait
from agentqueue.receiver import NoRedirect
from agentqueue.store import Job, LostLease, Store

# A rate wait inside a step that already sent a model call is waited out in place, up to this
# many seconds, so the step does not throw away (and pay again for) the calls it already made.
MAX_INLINE_WAIT_S = 120.0
# After an attempt that found no rate budget, the worker waits up to this long before it claims
# again. Without the pause it claims every other runnable job, each finds the same empty bucket
# and goes back, which writes tens of thousands of rows for a few hundred steps. The cap keeps
# jobs for another provider from waiting long behind an exhausted one.
RATE_PAUSE_S = 1.0

F = TypeVar("F", bound=Callable[..., Any])
REGISTRY: dict[str, Callable[..., Any]] = {}


_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


def job(kind: str) -> Callable[[F], F]:
    """Register a job function under a kind name."""

    def deco(fn: F) -> F:
        REGISTRY[kind] = fn
        return fn

    return deco


class Crasher:
    """Test hook. With AGENTQUEUE_CRASH_AT=k the process SIGKILLs itself at the k-th crash point.

    Crash points sit at every boundary that matters: after a claim, before and after a step
    function, after a step commit, before the finish, and on both sides of an outbox send.
    """

    def __init__(self, at: int | None = None):
        env = os.environ.get("AGENTQUEUE_CRASH_AT")
        self.at = at if at is not None else (int(env) if env else None)
        self.hits = 0

    def hit(self, point: str) -> None:
        if self.at is None:
            return
        self.hits += 1
        if self.hits == self.at:
            os.kill(os.getpid(), signal.SIGKILL)


class DuplicateStep(Exception):
    """Two ctx.step calls with the same name in one job: replay could not tell them apart."""


class ReplayMismatch(PermanentError):
    """The job code runs its steps in another order than the order saved for this job."""


class NestedStep(PermanentError):
    """ctx.step called inside another step. The outer step's effects would be lost."""


class Context:
    def __init__(
        self, store: Store, jb: Job, limits: dict[str, Limits], crash: Crasher, lease_s: float
    ):
        self.store = store
        self.job = jb
        self.limits = limits
        self.crash = crash
        self.lease_s = lease_s
        self.done = store.load_steps(jb.id)
        # Which call saved each step. A step that raised leaves a gap in these positions.
        self.saved = store.step_positions(jb.id)
        self.where = {name: pos for pos, name in self.saved.items()}
        self.pos = 0
        self.seen: set[str] = set()
        self._calls: list[int] | None = None
        self._step: str | None = None
        self._outbox: list[tuple[str, object]] | None = None
        self.replayed = 0
        self.ran = 0

    def step(self, name: str, fn: Callable[[], Any]) -> Any:
        if self._calls is not None:
            raise NestedStep(f"step {name!r} was called inside another step")
        if name in self.seen:
            raise DuplicateStep(name)
        self.seen.add(name)
        i, self.pos = self.pos, self.pos + 1
        there, was = self.saved.get(i, name), self.where.get(name, i)
        if there != name or was != i:
            found = f"{there!r} there" if there != name else f"{name!r} at call {was}"
            raise ReplayMismatch(
                f"step order changed: call {i} is {name!r} but this job saved {found}. The job"
                " code changed after the job started, or it took another path than before."
            )
        if name in self.done:
            self.replayed += 1
            self.store.log_replay(self.job.id, name, self.done[name])
            return self.done[name]
        self._calls, self._outbox, self._step = [], [], name
        try:
            self.crash.hit("before_step")
            # Results must be JSON. The round trip happens now, so the first run sees exactly
            # what a replay will see (string keys, lists for tuples).
            result = json.loads(json.dumps(fn()))
            if any(pos > i for pos in self.saved):
                # A later step is saved, so this one raised before and the job went another
                # way. Saving it now would send both paths' effects. The buffer is dropped.
                raise ReplayMismatch(
                    f"step order changed: step {name!r} failed when this job first ran it and"
                    " succeeded now, after later steps were saved. Nothing from this run of"
                    " it was saved or sent."
                )
            self.crash.hit("after_step_fn")
            self.store.commit_step(
                self.job.id, self.job.lease_token, name, result, self._calls, self._outbox,
                self.lease_s, position=i,
            )  # fmt: skip
        finally:
            self._calls, self._outbox = None, None
        self.crash.hit("after_step_commit")
        self.done[name] = result
        self.ran += 1
        return result

    def emit(self, target: str, payload: object) -> None:
        """Record a side effect. It commits with the step result and the dispatcher sends it."""
        if self._outbox is None:
            raise RuntimeError("ctx.emit must run inside ctx.step")
        self._outbox.append((target, payload))

    def model(self, prompt: str, max_tokens: int = 64, provider: str = "fake") -> str:
        """Call an OpenAI-style chat endpoint inside the rate budget. Must run inside a step."""
        if self._calls is None:
            raise RuntimeError("ctx.model must run inside ctx.step")
        lim = self.limits[provider]
        if not lim.url.startswith(("http://", "https://")):
            raise PermanentError(f"provider {provider!r} needs an http or https url")
        body = adapter.request_body(lim, prompt, max_tokens)
        if (
            adapter.mode() == "replay"
        ):  # no network and no budget: the cache answers or the job fails
            return str(adapter.lookup(body)["text"])
        tokens = len(prompt) // 4 + 1 + max_tokens
        call_id = self._acquire(lim, tokens)
        req = urllib.request.Request(
            lim.url.rstrip("/") + "/v1/chat/completions",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", **_auth_header(lim.url)},
            method="POST",
        )
        t0 = time.monotonic()
        try:
            with _NO_PROXY.open(req, timeout=lim.timeout_s) as resp:
                raw = resp.read()
                headers = dict(resp.headers.items())
        except urllib.error.HTTPError as e:
            headers = dict(e.headers.items()) if e.headers else {}
            err = classify_status(
                e.code,
                e.read().decode(errors="replace"),
                ratelimit.parse_duration(headers.get("retry-after") or headers.get("Retry-After")),
            )
            ratelimit.report(self.store, lim, call_id, err.outcome, headers)
            raise err from None
        except (TimeoutError, OSError, urllib.error.URLError) as e:
            ratelimit.report(self.store, lim, call_id, "timeout")
            raise TransientError(f"call failed: {type(e).__name__}: {e}") from None
        try:
            data = json.loads(raw)
            text: str = data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as e:
            # The provider answered, but not with a chat reply. Count it as a server fault.
            ratelimit.report(self.store, lim, call_id, "server_error", headers)
            raise ServerError(f"bad reply: {type(e).__name__}: {e}") from None
        used = (data.get("usage") or {}).get("total_tokens")
        ratelimit.report(self.store, lim, call_id, "ok", headers, provider_tokens=used)
        if adapter.mode() == "record":
            adapter.record(body, text, used, time.monotonic() - t0, lim.provider)
        self._calls.append(call_id)
        return text

    def _acquire(self, lim: Limits, tokens: int) -> int:
        """Take rate budget for one call, and renew the lease, since the call may take a while.

        With no call sent yet in this step, a RateWait ends the attempt and the job waits in the
        queue. Once a call went out, giving up would throw that call away and make the replay
        send it again, which can loop for ever when one step needs more than one burst. So the
        wait happens here, in place, up to MAX_INLINE_WAIT_S. A longer wait uses an attempt.
        """
        waited = 0.0
        while True:
            self.store.renew(self.job.id, self.job.lease_token, self.lease_s)
            try:
                return ratelimit.acquire(self.store, lim, tokens, self.job.id, self._step)
            except RateWait as w:
                if not self._calls:
                    raise
                if waited + w.wait > MAX_INLINE_WAIT_S:
                    w.charged = True
                    raise
                self.store.renew(self.job.id, self.job.lease_token, self.lease_s + w.wait)
                self.store.clock.sleep(w.wait + 0.001)
                waited += w.wait + 0.001


def key_is_safe(url: str) -> bool:
    """Send the key only over https, or over http to this machine."""
    parts = urllib.parse.urlsplit(url)
    return parts.scheme == "https" or parts.hostname in {"localhost", "127.0.0.1", "::1"}


def _auth_header(url: str) -> dict[str, str]:
    key = os.environ.get("AGENTQUEUE_API_KEY")
    return {"Authorization": f"Bearer {key}"} if key and key_is_safe(url) else {}


class Heartbeat:
    """Renews a job's lease from a thread while its attempt runs.

    A step can run longer than the lease (a slow model call). Without this the lease would
    expire and a second worker would take the job. The thread has its own connection, since
    one SQLite connection must not be used from two threads at once. It stops by itself when
    the job is no longer ours.
    """

    def __init__(self, store: Store, job_id: int, token: str, lease_s: float):
        self.store, self.job_id, self.token, self.lease_s = store, job_id, token, lease_s
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name=f"aq-heartbeat-{job_id}", daemon=True
        )

    def __enter__(self) -> Heartbeat:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _run(self) -> None:
        conn = self.store.new_connection()
        try:
            while not self._stop.wait(self.lease_s / 3):
                with self.store.tx(conn) as c:
                    n = c.execute(
                        "UPDATE jobs SET lease_until = ? WHERE id = ? AND state = 'running'"
                        " AND lease_token = ?",
                        (self.store.clock.now() + self.lease_s, self.job_id, self.token),
                    ).rowcount
                if n == 0:
                    return
        finally:
            conn.close()


def run_once(
    store: Store,
    limits: dict[str, Limits],
    rng: random.Random,
    crash: Crasher | None = None,
    lease_s: float = 30.0,
    heartbeat: bool = True,
    rate_waits: list[float] | None = None,
) -> bool:
    """Claim and run one job. Returns False when nothing was runnable.

    If the attempt ends because the rate budget is gone, the wait in seconds is appended to
    `rate_waits`."""
    crash = crash or Crasher(None)
    jb = store.claim(lease_s)
    if jb is None:
        return False
    crash.hit("after_claim")
    ctx = Context(store, jb, limits, crash, lease_s)
    try:
        if heartbeat:
            with Heartbeat(store, jb.id, jb.lease_token, lease_s):
                wait = _run(store, jb, ctx, rng, crash)
        else:
            wait = _run(store, jb, ctx, rng, crash)
        if wait is not None and rate_waits is not None:
            rate_waits.append(wait)
    except LostLease:
        pass  # another worker owns the job now. Its replay picks up our committed steps.
    return True


def _run(store: Store, jb: Job, ctx: Context, rng: random.Random, crash: Crasher) -> float | None:
    """Run one attempt and record how it ended. Returns the wait if the budget was gone."""
    now = store.clock.now
    try:
        fn = REGISTRY.get(jb.kind)
        if fn is None:
            raise PermanentError(f"no job function for kind {jb.kind!r}")
        result = fn(ctx, jb.payload)
        try:
            json.dumps(result)
        except (TypeError, ValueError) as e:
            raise PermanentError(f"the job result is not JSON: {e}") from None
        crash.hit("before_finish")
        store.finish(jb.id, jb.lease_token, "succeed", result=result)
    except LostLease:
        raise
    except RateWait as w:
        if getattr(w, "charged", False):  # a long wait after calls went out uses an attempt
            _fail(store, jb, TransientError(str(w), retry_after=w.wait), rng, now)
        else:
            store.finish(jb.id, jb.lease_token, "rate_wait", error=str(w), run_after=now() + w.wait)
            return w.wait
    except JobError as e:
        _fail(store, jb, e, rng, now)
    except DuplicateStep as e:
        store.finish(jb.id, jb.lease_token, "fail", error=f"duplicate step name {e}")
    except Exception as e:  # a bug or a local error: retry, the attempt limit stops a loop
        _fail(store, jb, TransientError(f"{type(e).__name__}: {e}"), rng, now)
    return None


def _fail(
    store: Store, jb: Job, err: JobError, rng: random.Random, now: Callable[[], float]
) -> None:
    from agentqueue.errors import retry_delay

    msg = f"{type(err).__name__}: {err}"
    if not err.retryable:
        store.finish(jb.id, jb.lease_token, "fail", error=msg)
    elif jb.attempts >= jb.max_attempts:
        store.finish(jb.id, jb.lease_token, "exhaust", error=msg)
    else:
        delay = retry_delay(err, jb.attempts, rng)
        store.finish(jb.id, jb.lease_token, "retry", error=msg, run_after=now() + delay)


def work(
    store: Store,
    limits: dict[str, Limits],
    *,
    dispatch: bool = True,
    until_empty: bool = False,
    poll_s: float = 0.02,
    max_loops: int | None = None,
    seed: int | None = None,
    lease_s: float = 30.0,
) -> int:
    """The worker loop. Returns the number of jobs it ran."""
    rng = random.Random(seed if seed is not None else os.getpid())
    crash = Crasher()
    ran = loops = 0
    while max_loops is None or loops < max_loops:
        loops += 1
        waits: list[float] = []
        did = run_once(store, limits, rng, crash, lease_s, rate_waits=waits)
        ran += did
        sent = dispatch and dispatch_once(store, rng, crash)
        if waits and not sent:
            # The extra millisecond keeps a wait that rounds to nothing from spinning.
            store.clock.sleep(min(waits[0], RATE_PAUSE_S) + 0.001)
        if did or sent:
            continue
        if until_empty and store.all_terminal() and (not dispatch or outbox_pending(store) == 0):
            break
        store.clock.sleep(poll_s)
    return ran

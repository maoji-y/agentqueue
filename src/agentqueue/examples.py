"""Example jobs. Each one is deterministic between steps, so replay works."""

from __future__ import annotations

from typing import Any

from agentqueue.worker import Context, job


@job("summarize")
def summarize(ctx: Context, payload: dict[str, Any]) -> Any:
    """Summarize each document with the model, then join the summaries."""
    parts: list[str] = []
    for i, doc in enumerate(payload["docs"]):

        def one(d: str = doc) -> str:
            return ctx.model(f"Summarize in one line: {d}")

        parts.append(ctx.step(f"summarize-{i}", one))
    return ctx.step("join", lambda: " | ".join(parts))


@job("classify")
def classify(ctx: Context, payload: dict[str, Any]) -> Any:
    """Classify a ticket with the model and map the reply to a fixed label set."""
    labels = ["billing", "bug", "question"]
    reply = ctx.step("ask", lambda: ctx.model(f"Label this ticket: {payload['ticket']}"))
    label = ctx.step("label", lambda: labels[sum(map(ord, reply)) % len(labels)])
    return {"label": label}


@job("send_email")
def send_email(ctx: Context, payload: dict[str, Any]) -> Any:
    """Draft an email with the model, then send it through the outbox."""
    body = ctx.step("draft", lambda: ctx.model(f"Write a short email about {payload['topic']}"))

    def queue_send() -> str:
        ctx.emit(payload["target"], {"to": payload["to"], "body": body})
        return "queued"

    return ctx.step("send", queue_send)


@job("bench")
def bench(ctx: Context, payload: dict[str, Any]) -> Any:
    """The chaos benchmark job: some model steps, then one side effect through the outbox."""
    out: list[str] = []
    for i in range(payload["model_steps"]):

        def call(i: int = i) -> str:
            return ctx.model(f"job {payload['n']} step {i}")

        out.append(ctx.step(f"m{i}", call))

    def notify() -> str:
        ctx.emit(payload["target"], {"job": payload["n"], "summary": out[-1] if out else ""})
        return "queued"

    ctx.step("notify", notify)
    return len(out)


@job("bench_naive")
def bench_naive(ctx: Context, payload: dict[str, Any]) -> Any:
    """The baseline: the same work, but the side effect is sent inline with no dedupe key."""
    import json
    import urllib.request

    from agentqueue.receiver import _NO_PROXY  # the same no-proxy opener the outbox uses

    out: list[str] = []
    for i in range(payload["model_steps"]):

        def call(i: int = i) -> str:
            return ctx.model(f"job {payload['n']} step {i}")

        out.append(ctx.step(f"m{i}", call))

    def notify_inline() -> str:
        req = urllib.request.Request(
            payload["target"],
            data=json.dumps({"job": payload["n"]}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with _NO_PROXY.open(req, timeout=5) as r:
            r.read()
        return "sent"

    ctx.step("notify", notify_inline)
    return len(out)

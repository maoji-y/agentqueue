# Design

This is the design document for agentqueue v0.2. It says what the project is for, what it leaves out on purpose, how it works, which other designs were weighed and what the design costs.

## Context

A job that calls a language model fails in the middle more often than most jobs. The provider returns 429 or 5xx, the call times out, the laptop sleeps or the process gets killed. A runner that keeps no record of finished work starts over after each failure. It pays for the model calls again and it sends the emails again.

Free tiers add a second constraint. They cap requests per minute, requests per day and tokens per minute. A worker that restarts and forgets what it already spent can break the cap and lose its key.

The builder this is for has one machine, one free-tier key and a side effect or two (an email, a webhook). Heavy tools such as Temporal assume a cluster and a team. A bare retry loop assumes nothing fails halfway.

## Goals

1. A job survives a SIGKILL of its worker at any point and resumes after its last finished step.
2. A finished step never runs again, so its model call is not paid for twice.
3. A side effect happens once, as long as the receiver checks the dedupe key.
4. Requests stay inside the provider's limits across restarts.
5. By default all state lives in one SQLite file and the runtime uses only the Python standard library. PostgreSQL is an optional backend behind the same interface.
6. A recorded run can be checked from its raw logs by a program that shares no code with the runner (`scripts/check_history.py`). It checks that jobs end once, no effect is applied twice, no rate window is exceeded and no replayed step result changes. It does not look for lost effects. Those are counted from the receiver log by `record_report.py`, which is part of the project.

## Non-goals

- Many machines on SQLite. Workers share a file and spot a dead worker by its process id, which does not work across containers. The PostgreSQL backend relies on leases alone, so it is meant for that case, but it has only been tested on one machine.
- Exactly-once delivery to a receiver that cannot dedupe. No sender can promise it.
- A web UI, workflow versioning or weeks-long timers.
- Speed. The limit is the provider's rate budget, not the queue.

## Design

### Store

One SQLite file in WAL mode. Tables: `jobs`, `steps`, `outbox`, `calls`, `buckets`, `dead_letters`, `meta` and `history`. A claim runs inside `BEGIN IMMEDIATE`, so two workers cannot take the same job. The claim returns a lease token. Every later write for that job checks that the job is still running under that token. A worker whose job was taken back gets `LostLease`.

### PostgreSQL backend

`PostgresStore` reuses the SQL of the SQLite store. SQLite lets one writer in at a time, and PostgreSQL does not, so every read that decides a write takes a row lock. The queries carry comment marks that SQLite ignores and `pg.py` turns into `FOR UPDATE` and `FOR UPDATE SKIP LOCKED`. A dead worker's job comes back when its lease ends, since a process id means nothing on another host. The alternative, a second store with its own SQL, was refused because the two would drift apart.

### Priorities and prune

A job has an integer priority, and a claim takes the highest first. `agentqueue prune` deletes old succeeded jobs with their steps and sent outbox entries. It keeps the history, a job with an unsent entry and the job with the highest id, because SQLite would hand that id out again and the receiver would then drop the new effect as a repeat.

### Model of the protocol

`spec/check.py` visits every state of a small model of claim, lease, heartbeat, replay and outbox, and shows a counterexample when the dedupe check or the atomic outbox is removed. It is a model written for this project, not a proof about the code.

### State machine

Job states and the events that move between them are one table in `src/agentqueue/states.py`. Every state change goes through `next_state`. An event the table does not list raises. The history table records each move in the same transaction as the move itself, so the log cannot disagree with the state.

### Durable steps and replay

`ctx.step(name, fn)` returns the saved result when the step finished before. Otherwise it runs `fn` and commits the result. After a crash the worker runs the job function from the top and the finished steps return at once. Since v0.2 the store also keeps each step's order. If the job code asks for steps in a different order than the saved one, replay raises `ReplayMismatch`, and the message names both steps. That turns a silent wrong answer into a clear error.

The order is the number of the `ctx.step` call that saved each step, so a step that raised leaves a gap. This lets job code catch a failed step and run a fallback. The failed step runs again on replay, so catch only errors that happen every time. If it succeeds the second time and a later step is already saved, nothing from that run of it is saved or sent, and the step raises `ReplayMismatch`. This stops a job from sending the effects of both paths. A handler that catches every exception also catches this one and so keeps the first path.

A step result goes through JSON before the job code sees it, so the first run and every replay get the same value: dict keys become strings and tuples become lists. A step cannot be called inside another step.

### Heartbeat

A step can run longer than its lease. A heartbeat thread, with its own database connection, renews the lease while the step runs. A worker that dies stops renewing, and the lease runs out as before.

### Outbox

A step records a side effect in the outbox in the same transaction as its result. The dispatcher sends it afterwards with the key `store:job:step:index`. The store part is a random id made when the file is created, so a reset database never reuses a key. A crash after the send and before the mark means a second send. The receiver drops the repeated key. Delivery is at least once, and the effect happens once.

The key travels in the `Idempotency-Key` header. A key that is not printable Latin-1, which takes an unusual step name, is sent as `utf8''` and its percent-encoded UTF-8. A redirect is not followed. It would turn the POST into a GET with no body, so the entry goes `dead` with the status instead.

### Rate budgets

Each provider has a token bucket for requests per minute, requests per day and tokens per minute, kept in the same file. A call takes its budget first. If the budget is gone the job waits and no attempt is used. Header pauses from the provider and a circuit breaker add to the buckets. Every request is logged, and an audit replays the log against the limits.

### Model adapter and record and replay

The model call goes through an adapter with three modes. Live calls the provider. Record calls it and saves each request and reply. Replay answers from the saved file and makes no network call, so a test or a demo can run the real replies offline.

### The record lane

The record lane runs real open models with Ollama on a hosted runner. A parent process that is never killed hosts a deduping receiver and a proxy in front of the model. A seeded chaos loop SIGKILLs a random worker every 20 to 60 seconds. The same workload runs on agentqueue, on a naive retry loop and on huey. The parent writes the receiver log, the provider log and the kill log, and the checker reads only those.

## Alternatives weighed

| Option | Why not |
| --- | --- |
| Temporal, DBOS, Restate | Right for a team and a cluster. Too much to run for one builder on one machine. |
| A retry decorator | Cannot resume. A restart repeats every finished call. |
| A message broker with acks | Adds a service. An ack before the work loses the task, and an ack after it repeats the task. huey's SQLite queue shows the first case. |
| Two-phase commit with the receiver | The receiver is a third party. It will not join. |
| Exactly-once by sending inside the step | The crash window between the send and the save is the problem itself. |

## Trade-offs

- SQLite keeps the setup small and gives atomic commits, at the price of one machine.
- The PostgreSQL backend costs more per transaction and one more service to run. It recovers a dead worker only after the lease ends.
- `synchronous=NORMAL` survives a process crash and can lose the last commits in a power cut.
- Replay needs deterministic job code between steps. The order check catches one kind of break and not all of them.
- A fake email receiver with simulated latency makes the duplicate window visible. A real provider has its own timing.
- Small CPU models are not frontier models. The runner does not depend on the model, and the numbers about model behaviour do.

## Risks

- A receiver that does not check the key defeats goal 3. The README says so first.
- On SQLite, a worker in another container breaks the process id check and may take a live job.
- Without strict FIFO and with priorities, a steady stream of high priority jobs can starve low ones.
- The record lane depends on a model download from the Ollama registry and on shared runners, so run times vary.
- Mutation testing covers `store.py` and `outbox.py` only. Other modules are tested by examples and properties.
## Glossary

- **Durable step:** a unit of work whose result is saved once it finishes. It never runs again after that.
- **Replay:** running the job function again after a crash. Finished steps return their saved results.
- **Idempotency key:** a name the caller picks for a job. The same key always means the same job.
- **Outbox:** a table of side effects waiting to be sent. Entries commit with the step that made them.
- **Dedupe key:** the name of one side effect, `store:job:step:index`. The store part is a random id made when the SQLite file is created, so a reset database never reuses a key. The receiver ignores a key it has seen.
- **Token bucket:** a counter that refills at a steady rate up to a cap. Each request takes from it.
- **Full jitter:** a retry wait picked at random between zero and an exponential cap.
- **Circuit breaker:** a switch that stops calls to a provider after repeated failures, then lets one trial call through.
- **Dead letter:** a job that ran out of attempts or hit a permanent error, kept with its last error.
- **Lease:** a claim on a job that runs out. If the worker dies, another worker can take the job.

## Related work

Temporal, Inngest, DBOS, Restate, LangGraph checkpointers, Hatchet and Trigger.dev all offer durable execution. Each one stores its step record in a different place ([a comparison](https://hackernoon.com/durable-execution-for-ai-agents-langgraph-dbos-inngest-and-temporal-compared)). A short public post shows that a SQLite step wrapper fits in about 150 lines, and describes a restart without durable state that re-billed about $19 of finished LLM calls ([the post](https://hackernoon.com/you-dont-need-temporal-yet-durable-execution-for-ai-agents-in-150-lines)).

agentqueue adds rate budgets per provider that survive restarts, an outbox with dedupe keys, a dead-letter flow and a public chaos benchmark.

Use Temporal or DBOS instead when you run workers across many machines in production, when you need workflows that last for weeks with versioned code, when you want a web UI and history search, or when a team will run it in production. agentqueue is for one builder with free-tier limits.


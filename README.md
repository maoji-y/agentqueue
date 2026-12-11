# agentqueue

[![CI](https://github.com/shreyas-tech7/agentqueue/actions/workflows/ci.yml/badge.svg)](https://github.com/shreyas-tech7/agentqueue/actions/workflows/ci.yml)
[![Quality](https://github.com/shreyas-tech7/agentqueue/actions/workflows/quality.yml/badge.svg)](https://github.com/shreyas-tech7/agentqueue/actions/workflows/quality.yml)

![A recorded chaos run replayed offline](docs/demo.svg)

agentqueue runs LLM jobs that survive crashes, stay inside free-tier rate limits and never apply a side effect twice, as long as the receiver checks the dedupe key. All of its state lives in one SQLite file, and then it needs only the Python standard library. With the `postgres` extra the state can live in PostgreSQL instead.

**Status:** v0.2.0. The numbers below come from real open models run on GitHub Actions. The owner's own checks are listed at the end.

## The problem

Agent runs fail in the middle. A provider returns 429, a call times out, the laptop sleeps, the process gets killed. A runner that keeps no record of finished work starts the job over. It pays for every model call again and it sends every email again.

agentqueue saves each finished step, so a restart repeats only the step that was running. It writes a side effect to an outbox in the same transaction as the step result, and a dispatcher sends it with a dedupe key. It keeps token buckets for the provider's limits in the same file, so a restarted worker cannot forget what it spent.

## Results with real models

The workload is 200 support tickets per run. Each ticket takes two model calls (summarize, then classify) and one email. A parent process SIGKILLs a random worker every 20 to 60 seconds and restarts it. The same workload runs on agentqueue, a naive retry loop and huey. Run `main-3` (real-model lane, 2026-12-05): 2 models (llama3.2:1b, qwen2.5:1.5b), seeds 1, 2, 3, 200 jobs per run, Ollama 0.40.21 on a GitHub-hosted runner, CPU only. Brackets hold a 95% t interval over the seeds. Source files: [results/record/main-3](results/record/main-3/).

**agentqueue** applied 0 duplicate side effects and lost 0 of 1,200 jobs across 6 runs and 130 worker SIGKILLs. A **naive retry loop** applied 4 duplicate side effects and repeated 66 model calls (1.3 per kill). agentqueue repeated 11 model calls (0.08 per kill): a call that was in flight when its worker died has no saved result, so the step runs again. These repeat counts are not like for like, because agentqueue sends fewer calls per minute under its own rate limit and so has fewer in flight at each kill. agentqueue on its PostgreSQL backend applied 0 duplicate side effects and lost 0 of 1,200 jobs across 6 runs and 129 worker SIGKILLs. **huey** lost 41 of 1,200 jobs (3.4%).

| Model | System | Runs | Jobs with an effect | Duplicate effects per run | Missing effects per run | Repeated model calls per run | Kills per run | Duplicates per kill | Repeated calls per kill |
|---|---|---|---|---|---|---|---|---|---|
| llama3.2:1b | agentqueue | 3 | 100.0% (same on every seed) | 0.0 (same on every seed) | 0.0 (same on every seed) | 2.3 [0.9, 3.8] | 22 [18, 25] | 0.00 (same on every seed) | 0.11 [0.04, 0.17] |
| llama3.2:1b | agentqueue (Postgres) | 3 | 100.0% (same on every seed) | 0.0 (same on every seed) | 0.0 (same on every seed) | 3.3 [0.0, 9.6] | 22 [18, 25] | 0.00 (same on every seed) | 0.16 [0.00, 0.48] |
| llama3.2:1b | huey (SQLite) | 3 | 96.0% [94.8, 97.2] | 0.0 (same on every seed) | 8.0 [5.5, 10.5] | 0.0 (same on every seed) | 9 [8, 11] | 0.00 (same on every seed) | 0.00 (same on every seed) |
| llama3.2:1b | naive retry loop | 3 | 100.0% (same on every seed) | 1.0 [0.0, 3.5] | 0.0 (same on every seed) | 12.0 [3.0, 21.0] | 8 [5, 12] | 0.12 [0.00, 0.43] | 1.42 [1.02, 1.82] |
| qwen2.5:1.5b | agentqueue | 3 | 100.0% (same on every seed) | 0.0 (same on every seed) | 0.0 (same on every seed) | 1.3 [0.0, 4.2] | 22 [18, 25] | 0.00 (same on every seed) | 0.06 [0.00, 0.19] |
| qwen2.5:1.5b | agentqueue (Postgres) | 3 | 100.0% (same on every seed) | 0.0 (same on every seed) | 0.0 (same on every seed) | 1.0 (same on every seed) | 21 [18, 25] | 0.00 (same on every seed) | 0.05 [0.04, 0.06] |
| qwen2.5:1.5b | huey (SQLite) | 3 | 97.2% [96.4, 97.9] | 0.0 (same on every seed) | 5.7 [4.2, 7.1] | 0.0 (same on every seed) | 8 [4, 11] | 0.00 (same on every seed) | 0.00 (same on every seed) |
| qwen2.5:1.5b | naive retry loop | 3 | 100.0% (same on every seed) | 0.3 [0.0, 1.8] | 0.0 (same on every seed) | 10.0 [1.4, 18.6] | 8 [1, 15] | 0.04 [0.00, 0.20] | 1.24 [1.05, 1.44] |

Brackets are a 95% t interval over three seeds, so they are wide. "Same on every seed" means the interval has no width. Kills per run differ between systems because their wall time differs: agentqueue paces itself to 30 requests per minute and so runs longer, and it meets more kills. Per-kill columns divide that out. A repeated model call is a request beyond the first for the same job and prompt. The models are small (1 to 1.5 billion parameters) and run on CPU, so they are not frontier models. They exercise the runner, and they say little about how a larger model answers.

Paired comparisons on the same model and seed:

- duplicate effects per run, naive retry loop minus agentqueue over 6 paired runs (same model and seed): mean difference 0.7, exact sign-flip p = 0.250 (the smallest p this many pairs can give is 0.031).
- duplicate effects per run, huey (SQLite) minus agentqueue over 6 paired runs (same model and seed): mean difference 0.0, exact sign-flip p = 1.000 (the smallest p this many pairs can give is 0.031).
- missing effects per run, naive retry loop minus agentqueue over 6 paired runs (same model and seed): mean difference 0.0, exact sign-flip p = 1.000 (the smallest p this many pairs can give is 0.031).
- missing effects per run, huey (SQLite) minus agentqueue over 6 paired runs (same model and seed): mean difference 6.8, exact sign-flip p = 0.031 (the smallest p this many pairs can give is 0.031).
- repeated model calls per run, naive retry loop minus agentqueue over 6 paired runs (same model and seed): mean difference 9.2, exact sign-flip p = 0.031 (the smallest p this many pairs can give is 0.031).
- repeated model calls per run, huey (SQLite) minus agentqueue over 6 paired runs (same model and seed): mean difference -1.8, exact sign-flip p = 0.062 (the smallest p this many pairs can give is 0.031).

An exact sign-flip test on 6 pairs cannot give a p below 0.031. The difference in duplicate effects between the naive loop and agentqueue (0.7 per run, p = 0.250) does not clear the usual 0.05 bar with this many runs.

Every agentqueue run passes `scripts/check_history.py`, a checker that reads only the raw logs and shares no code with the runner. It checks that each job ends once, that the receiver applies no key twice, that no rate window is exceeded and that no step result changes on replay. CI runs it on the committed logs. Any agentqueue run replays offline from its cache with `agentqueue record replay`.

## SQLite and Postgres

| Model | Backend | Runs | Jobs per minute | Model step p50 / p99 (ms) | Effect-only step p50 / p99 (ms) |
|---|---|---|---|---|---|
| llama3.2:1b | SQLite | 3 | 12.6 [12.5, 12.6] | 807 / 2193 | 0.1 / 1.5 |
| llama3.2:1b | PostgreSQL | 3 | 12.5 [12.3, 12.7] | 878 / 1928 | 1.2 / 9.3 |
| qwen2.5:1.5b | SQLite | 3 | 12.6 [12.5, 12.7] | 731 / 1857 | 0.1 / 0.3 |
| qwen2.5:1.5b | PostgreSQL | 3 | 12.6 (same on every seed) | 898 / 2990 | 1.3 / 4.8 |

Both ran in the same workflow run with the same workload, chaos seeds and request budget, so the budget and the model set the pace and jobs per minute says little about the databases. The last column is a step with no model call, so it is close to the cost of one store transaction. It is not a like for like durability test: the SQLite store runs with `synchronous=NORMAL`, which does not flush to disk on every commit, and PostgreSQL does by default. Databases: PostgreSQL 16.16 (Debian 16.16-1.pgdg13+1), SQLite 3.46.1.

## Outside check

**Reference: [huey](https://pypi.org/project/huey/) on its SQLite queue, a library this project did not write.** Same workload, same chaos seeds, same receiver, same model proxy. Jobs that ended with a side effect: agentqueue 100.0%, huey 96.6%. The gap is 3.4 percentage points. The paired test over 6 runs gives p = 0.031.

The reason for the gap: huey takes a task off its queue when a worker picks it up. A worker that is SIGKILLed while it runs the task takes the task with it, and nothing retries it. agentqueue keeps the job in the file with a lease, so the next worker finds it when the lease runs out. huey's retries cover exceptions, not a dead process. The naive loop has the opposite problem: it never loses a job, and it sent 4 duplicate emails in 6 runs because a worker killed between the send and the next step starts that item again.

What this does not show: huey is built for a different job. It does not promise to survive a hard kill, and a supervisor that re-enqueues lost tasks could close much of the gap. The point of the comparison is the cost of that supervision when you write it yourself.

## Before and after

| Measure | v0.1.0-rc1 | v0.2.0 |
| --- | --- | --- |
| Tests | 165 | 449 |
| Line coverage of `src/` | 90% | 90.8% |
| Mutation score (`store.py`, `outbox.py`, mutmut) | not measured | 80.2% (820 of 1022 mutants killed) |
| `mypy --strict src` | 115 errors | clean |
| Hypothesis tests (properties and a state machine) | 0 | 10 |
| Supply-chain checks | 0 | 5 |
| Real models, run `main-3`: duplicate and missing effects | no real model was run | 0 and 0 in 1,200 jobs |
| Scripted: completion at low, medium and high faults | 100%, 100%, 99.7% | 100%, 100%, 100% |
| Scripted: worker SIGKILLs in the 200-run kill test | 499 | 584 |

The first six rows come from `results/quality.json`, written by `scripts/quality_numbers.py`. The last three come from the real run, `results/bench.json` and `results/killtest.json`, and their v0.1 values from [the baseline](docs/build/v2/BASELINE.md). The two scripted runs used machines with different core counts, recorded in each result file, so the scripted rows show that both versions finish their jobs and are not a like for like comparison. The mutation run covers `src/agentqueue/store.py` and `src/agentqueue/outbox.py`. Most surviving mutants there only change the case of an SQL keyword, which SQLite ignores.

## How it works

```mermaid
flowchart LR
    c[Your code or the CLI] -->|submit with a key| db[(SQLite file or PostgreSQL<br/>jobs, steps, outbox,<br/>rate buckets, history)]
    w[Workers replay saved steps<br/>and run the next one] <-->|claim, lease, commit| db
    w -->|within the rate limits| m[Model provider]
    d[Outbox dispatcher<br/>inside each worker] <-->|pending entries| db
    d -->|send with a dedupe key| r[Receiver drops<br/>a repeated key]
```

```mermaid
sequenceDiagram
    participant C as Client
    participant S as Store (SQLite or PostgreSQL)
    participant W as Worker
    participant P as Model provider
    participant D as Dispatcher
    participant R as Receiver
    C->>S: submit(kind, payload, idempotency key)
    W->>S: claim next runnable job (write lock or SKIP LOCKED)
    W->>S: load finished steps
    Note over W: replay: finished steps return saved results
    W->>S: take rate budget (token buckets)
    W->>P: model call
    P-->>W: reply, or 429 / 5xx / timeout
    W->>S: commit step result + outbox entries (one transaction)
    D->>S: take a pending outbox entry
    D->>R: send with dedupe key store:job:step:index
    R-->>D: ok (a repeat key is ignored)
    D->>S: mark sent
```

A worker claims a job inside `BEGIN IMMEDIATE`, or with `FOR UPDATE SKIP LOCKED` on PostgreSQL, and gets a lease token. A heartbeat thread renews the lease while a long step runs. The job function runs from the top, and each finished `ctx.step` returns its saved result. If the job code asks for steps in a different order than the saved one, replay raises `ReplayMismatch`. Every state change goes through the table in [src/agentqueue/states.py](src/agentqueue/states.py), and the same transaction appends it to a history log. The full reasoning, the alternatives and the risks are in [docs/DESIGN.md](docs/DESIGN.md).

![A worker is killed right after it sends an email. A second worker sends it again and the receiver drops the repeat](docs/demo-crash.gif)
Real output, drawn by [scripts/make_crash_gif.py](scripts/make_crash_gif.py): a worker dies between the send and the record of it.

## What the model checker found

`spec/check.py` is a small model of the lease, replay and outbox protocol, written for this project. It has one job of 3 steps and 2 workers, with up to 3 kills, 3 stalls that outlast a lease and 4 attempts, and it visits every state of that model. It checks that no effect is applied twice, that no saved step is left without its outbox entry and that the job can still finish. It leaves out retries after errors, permanent failure, rate waits, requeue, failed sends, priorities and prune. It is not a proof about the code. TLC checks the TLA+ model in `spec/AgentQueue.tla` in CI. `AgentQueue.cfg` passes its invariants and eventual-finish property. `NoDedupe.cfg` produces a counterexample to `NoDoubleEffect`.

| Configuration | States visited | Result |
| --- | --- | --- |
| as built | 287,110 | every check holds |
| as built, PostgreSQL leases | 287,110 | every check holds |
| no dedupe | 463 | an effect was applied twice |
| no atomic outbox | 22 | a saved step has no outbox entry, so its effect is lost |

A run that stops at a violation visits fewer states. With the receiver's dedupe check switched off, this is a shortest way to a duplicate:

1. Worker A claims the job, attempt 1, with 0 step(s) already saved.
2. Worker A runs the body of step 1.
3. Worker A saves step 1 and its outbox entry in one transaction.
4. Worker B takes outbox entry 1.
5. Worker B sends effect 1 to the receiver, which applies it.
6. Worker B dies after sending effect 1 and before marking it sent, and restarts.
7. Worker B takes outbox entry 1.
8. Worker B sends effect 1 to the receiver again, which applies it.

The effect reached the receiver, and the worker died before it could write that down. The entry still looked unsent, so it was sent again. A sender cannot close this gap, so the receiver has to drop the repeat. The table comes from [results/model.json](results/model.json), which `spec/check.py` writes.

## Scripted benchmark (fake provider)

### Scripted harness checks

Lane: scripted. These numbers come from a local fake provider with injected faults, not from a model. They show how the runner reacts to 429s, 500s, timeouts and kills at three fault levels, and they are kept apart from the real results above. Cells are the mean over five seeds with a 95% t interval.

Run on 2026-12-05 on Intel(R) Xeon(R) Processor @ 2.10GHz, 2 cores, Python 3.13.18. Model: none: the local fake provider, no real model. Seeds: 1, 2, 3, 4, 5. Each run: 60 jobs, 3 model steps and 1 side effect per job, 4 worker processes, limits 900 requests per minute and 60000 tokens per minute.

| Fault level | Completion rate | Wasted calls per run | Duplicate effects | p50 job latency | p95 job latency | Requests per min, whole run (can top the limit on runs under a minute) | Limit breaks | Worker kills per run |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| low | 100.0% (same on every seed) | 2.8 [0.4, 5.2] | 0 (same on every seed) | 9.2 s [9.0 s, 9.5 s] | 12.1 s [11.9 s, 12.3 s] | 946 [907, 984] | 0 | 2.6 [0.7, 4.5] |
| medium | 100.0% (same on every seed) | 4.0 [2.5, 5.5] | 0 (same on every seed) | 9.9 s [9.4 s, 10.3 s] | 13.4 s [12.8 s, 14.0 s] | 835 [647, 1022] | 0 | 10.8 [5.1, 16.5] |
| high | 100.0% (same on every seed) | 16.4 [10.7, 22.1] | 0 (same on every seed) | 12.1 s [11.6 s, 12.7 s] | 16.7 s [16.0 s, 17.4 s] | 434 [211, 657] | 0 | 49.2 [30.4, 68.0] |

The [results page](docs/results.md) also compares the outbox with an inline send that has no dedupe key. Inline duplicates are rare there, because a duplicate needs a kill in the short gap between the send and the step commit. The kill test aims crash points at that gap on purpose. `agentqueue killtest` ran 200 runs on 2026-12-05 (seeds 0 to 199). 200 runs lost a worker to SIGKILL, 584 kills in all. 600 jobs succeeded and 0 went dead. Jobs left in another state: 0. Workers that hung: 0. Finished steps that ran again: 0. Unfinished steps that ran again after a kill: 127. Side effects missing at the receiver: 0. Redeliveries the receiver caught by dedupe key: 21.

The fault rates per model request and the worker kills:

| Level | 429 | 500 | Timeout | Slow | Dropped | Worker SIGKILL |
| --- | --- | --- | --- | --- | --- | --- |
| low | 2% | 2% | 1% | 2% | 1% | parent kill every 4 s on average, crash point 1 to 3000 |
| medium | 5% | 5% | 2% | 5% | 2% | parent kill every 2 s on average, crash point 1 to 1000 |
| high | 10% | 10% | 5% | 10% | 5% | parent kill every 1 s on average, crash point 1 to 400 |

What a job costs in model requests is on the results page. Source files: [results/bench.json](results/bench.json), [results/killtest.json](results/killtest.json), and the results page, [docs/results.md](docs/results.md).

## Run it in 10 minutes

You need Python 3.11 or newer and git. No keys.

```bash
git clone https://github.com/shreyas-tech7/agentqueue.git
cd agentqueue
./init.sh                       # makes .venv, installs, lints, runs every test offline
source .venv/bin/activate

# Submit a job twice with the same key. You get one job.
agentqueue submit --kind classify --key ticket-1 --payload '{"ticket": "I was charged twice"}'
agentqueue submit --kind classify --key ticket-1 --payload '{"ticket": "I was charged twice"}'

# Replay a recorded real-model run offline, then check every run from its raw logs.
agentqueue record replay --out results/record/main-3/agentqueue/qwen2_5_1_5b/seed1 --jobs 200 --seed 1
python scripts/check_history.py results/record --all

# Run the kill test: 200 runs that SIGKILL the worker at random points.
agentqueue killtest --runs 200
agentqueue status
```

To run your own jobs, write a function and register it:

```python
from agentqueue.worker import job

@job("triage")
def triage(ctx, payload):
    label = ctx.step("label", lambda: ctx.model(f"Label: {payload['text']}"))
    ctx.step("notify", lambda: ctx.emit("http://127.0.0.1:8000/receive", {"label": label}) or "queued")
    return label
```

Save it as `mymodule.py`. The fake provider stands in for both the model and the receiver, and [examples/limits.toml](examples/limits.toml) points at it. `--jobs` lists both modules, so the `classify` job from above still has its function:

```bash
python -m agentqueue.fakeprovider --port 8000 &
agentqueue submit --kind triage --key t-1 --payload '{"text": "charged twice"}'
agentqueue work --jobs agentqueue.examples,mymodule --limits examples/limits.toml --until-empty
```

## Limits

- On SQLite, one machine only. Workers share one file and spot a dead worker by its lease or its process id. Do not point workers in separate containers at one file.
- On PostgreSQL a dead worker is spotted by its lease alone. It has been tested with workers on one machine only.
- Job code must be deterministic between steps. Anything that varies, such as the clock or a random number, belongs inside a step.
- A side effect happens once only if the receiver checks the dedupe key. No sender can promise exactly once delivery to a receiver that cannot dedupe.
- A model call that was in flight when its worker died has no saved result, so it runs again. The results above count these repeats.
- `synchronous=NORMAL` in WAL mode survives a process crash. A power cut can lose the last few commits.
- `agentqueue prune` forgets the idempotency keys of the jobs it deletes. Submitting such a key again makes a new job, which sends its effects again.
- The token estimate for a call is the prompt length divided by four plus `max_tokens`. Set `tpm` lower for languages that need more tokens.
- The real runs use two small CPU models and three seeds. The scripted runs use a fake provider.

## More

[Docs site](https://shreyas-tech7.github.io/agentqueue/) with an in-browser demo, [design](docs/DESIGN.md), [runbook](docs/RUNBOOK.md), [write-up](docs/writeup.md), [walkthrough of every file](docs/WALKTHROUGH.md), [changelog](CHANGELOG.md), [contributing](CONTRIBUTING.md) and [security policy](SECURITY.md).

## How this was built

AI agents wrote most of the code, the tests and the docs under the owner's direction. The briefs are saved word for word in [docs/build/v1/BUILD_PROMPT.md](docs/build/v1/BUILD_PROMPT.md) and [docs/build/v2/UPGRADE_PROMPT.md](docs/build/v2/UPGRADE_PROMPT.md). Every measured number in this README is written by `agentqueue readme` from the files in `results/`, and a test fails if the two disagree. Check them with `agentqueue readme --check`. Decisions and their reasons are in [docs/build/v2/DECISIONS.md](docs/build/v2/DECISIONS.md).

Checks only the owner can do:

- Read the diff of `src/agentqueue/store.py` and `src/agentqueue/worker.py`.
- Run `./init.sh` and `agentqueue killtest` on your own machine.
- Run one job against a real free provider.

MIT license. See [LICENSE](LICENSE).

## Part of the agent reliability stack

- agentqueue (this repo, [more from the owner](https://github.com/shreyas-tech7)): can an agent job crash without repeating paid calls or side effects?
- [toolshape](https://github.com/shreyas-tech7/toolshape): which tool shape lets an agent use tools well?
- [gatedmind](https://github.com/shreyas-tech7/gatedmind): do answers stay inside what each person may read?
- [tracefault](https://github.com/shreyas-tech7/tracefault): which agent runs failed, and what do they have in common?
- [calibra-eval](https://github.com/shreyas-tech7/calibra-eval): has the judge been checked before it measures the agent?

# Results

Every table on this page is written by `agentqueue readme` from the files in `results/`.

## Real models, chaos run

Run `main-3` (real-model lane, 2026-12-05): 2 models (llama3.2:1b, qwen2.5:1.5b), seeds 1, 2, 3, 200 jobs per run, Ollama 0.40.21 on a GitHub-hosted runner, CPU only. Brackets hold a 95% t interval over the seeds. Source files: [results/record/main-3](https://github.com/shreyas-tech7/agentqueue/tree/main/results/record/main-3/).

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

Paired comparisons on the same model and seed:

- duplicate effects per run, naive retry loop minus agentqueue over 6 paired runs (same model and seed): mean difference 0.7, exact sign-flip p = 0.250 (the smallest p this many pairs can give is 0.031).
- duplicate effects per run, huey (SQLite) minus agentqueue over 6 paired runs (same model and seed): mean difference 0.0, exact sign-flip p = 1.000 (the smallest p this many pairs can give is 0.031).
- missing effects per run, naive retry loop minus agentqueue over 6 paired runs (same model and seed): mean difference 0.0, exact sign-flip p = 1.000 (the smallest p this many pairs can give is 0.031).
- missing effects per run, huey (SQLite) minus agentqueue over 6 paired runs (same model and seed): mean difference 6.8, exact sign-flip p = 0.031 (the smallest p this many pairs can give is 0.031).
- repeated model calls per run, naive retry loop minus agentqueue over 6 paired runs (same model and seed): mean difference 9.2, exact sign-flip p = 0.031 (the smallest p this many pairs can give is 0.031).
- repeated model calls per run, huey (SQLite) minus agentqueue over 6 paired runs (same model and seed): mean difference -1.8, exact sign-flip p = 0.062 (the smallest p this many pairs can give is 0.031).

An exact sign-flip test on 6 pairs cannot give a p below 0.031. The difference in duplicate effects between the naive loop and agentqueue (0.7 per run, p = 0.250) does not clear the usual 0.05 bar with this many runs.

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

The effect reached the receiver, and the worker died before it could write that down. The entry still looked unsent, so it was sent again. A sender cannot close this gap, so the receiver has to drop the repeat.

## Scripted benchmark (fake provider)

### Scripted harness checks

These numbers come from a local fake provider with injected faults, so they measure the runner and not any model.

Run on 2026-12-05 on Intel(R) Xeon(R) Processor @ 2.10GHz, 2 cores, Python 3.13.18. Model: none: the local fake provider, no real model. Seeds: 1, 2, 3, 4, 5. Each run: 60 jobs, 3 model steps and 1 side effect per job, 4 worker processes, limits 900 requests per minute and 60000 tokens per minute.

| Fault level | Completion rate | Wasted calls per run | Duplicate effects | p50 job latency | p95 job latency | Requests per min, whole run (can top the limit on runs under a minute) | Limit breaks | Worker kills per run |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| low | 100.0% (same on every seed) | 2.8 [0.4, 5.2] | 0 (same on every seed) | 9.2 s [9.0 s, 9.5 s] | 12.1 s [11.9 s, 12.3 s] | 946 [907, 984] | 0 | 2.6 [0.7, 4.5] |
| medium | 100.0% (same on every seed) | 4.0 [2.5, 5.5] | 0 (same on every seed) | 9.9 s [9.4 s, 10.3 s] | 13.4 s [12.8 s, 14.0 s] | 835 [647, 1022] | 0 | 10.8 [5.1, 16.5] |
| high | 100.0% (same on every seed) | 16.4 [10.7, 22.1] | 0 (same on every seed) | 12.1 s [11.6 s, 12.7 s] | 16.7 s [16.0 s, 17.4 s] | 434 [211, 657] | 0 | 49.2 [30.4, 68.0] |

Fault rates per model request and the worker kills:

| Level | 429 | 500 | Timeout | Slow | Dropped | Worker SIGKILL |
| --- | --- | --- | --- | --- | --- | --- |
| low | 2% | 2% | 1% | 2% | 1% | parent kill every 4 s on average, crash point 1 to 3000 |
| medium | 5% | 5% | 2% | 5% | 2% | parent kill every 2 s on average, crash point 1 to 1000 |
| high | 10% | 10% | 5% | 10% | 5% | parent kill every 1 s on average, crash point 1 to 400 |

The outbox against an inline send:

| Fault level | Side effect path | Duplicate effects per run | Redeliveries per run |
| --- | --- | --- | --- |
| medium | outbox, dedupe key | 0 (same on every seed) | 0.0 (same on every seed) |
| medium | inline send, no key | 0.0 (same on every seed) | not tracked |
| high | outbox, dedupe key | 0 (same on every seed) | 0.4 [0.0, 1.1] |
| high | inline send, no key | 0.6 [0.0, 1.3] | not tracked |

What a job costs in model requests, which is what a free tier counts:

| Fault level | Model calls a job needs | Requests sent per finished job | Wasted calls per finished job |
| --- | --- | --- | --- |
| low | 3 | 3.24 | 0.05 |
| medium | 3 | 3.52 | 0.07 |
| high | 3 | 4.33 | 0.27 |

## Kill test

`agentqueue killtest` ran 200 runs on 2026-12-05 (seeds 0 to 199). 200 runs lost a worker to SIGKILL, 584 kills in all. 600 jobs succeeded and 0 went dead. Jobs left in another state: 0. Workers that hung: 0. Finished steps that ran again: 0. Unfinished steps that ran again after a kill: 127. Side effects missing at the receiver: 0. Redeliveries the receiver caught by dedupe key: 21.

## Engineering numbers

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

Source files: `results/bench.json`, `results/killtest.json`, `results/quality.json`, `results/model.json` and `results/record/`.

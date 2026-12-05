# Results

Every table on this page is written by `agentqueue readme` from the files in `results/`.

## Real models, chaos run

Run `main-2`: 2 models (llama3.2:1b, qwen2.5:1.5b), seeds 1, 2, 3, 200 jobs per run, Ollama 0.40.20 on a GitHub-hosted runner, CPU only. Brackets hold a 95% t interval over the seeds. Source files: [results/record/main-2](https://github.com/shreyas-tech7/agentqueue/tree/main/results/record/main-2/).

**agentqueue** applied 0 duplicate side effects and lost 0 of 1,200 jobs across 6 runs and 132 worker SIGKILLs. A **naive retry loop** applied 5 duplicate side effects and repeated 69 model calls (1.4 per kill). agentqueue repeated 30 model calls (0.23 per kill): a call that was in flight when its worker died has no saved result, so the step runs again. These repeat counts are not like for like, because agentqueue sends fewer calls per minute under its own rate limit and so has fewer in flight at each kill. **huey** lost 35 of 1,200 jobs (2.9%).

| Model | System | Runs | Jobs with an effect | Duplicate effects per run | Missing effects per run | Repeated model calls per run | Kills per run | Duplicates per kill | Repeated calls per kill |
|---|---|---|---|---|---|---|---|---|---|
| llama3.2:1b | agentqueue | 3 | 100.0% (same on every seed) | 0.0 (same on every seed) | 0.0 (same on every seed) | 6.3 [0.0, 14.3] | 22 [17, 27] | 0.00 (same on every seed) | 0.29 [0.00, 0.66] |
| llama3.2:1b | huey (SQLite) | 3 | 96.7% [94.8, 98.6] | 0.0 (same on every seed) | 6.7 [2.9, 10.5] | 0.0 (same on every seed) | 10 [7, 14] | 0.00 (same on every seed) | 0.00 (same on every seed) |
| llama3.2:1b | naive retry loop | 3 | 100.0% (same on every seed) | 1.0 (same on every seed) | 0.0 (same on every seed) | 11.3 [3.3, 19.3] | 8 [3, 14] | 0.13 [0.04, 0.21] | 1.37 [0.81, 1.93] |
| qwen2.5:1.5b | agentqueue | 3 | 100.0% (same on every seed) | 0.0 (same on every seed) | 0.0 (same on every seed) | 3.7 [0.0, 7.5] | 22 [17, 27] | 0.00 (same on every seed) | 0.17 [0.00, 0.37] |
| qwen2.5:1.5b | huey (SQLite) | 3 | 97.5% [95.3, 99.7] | 0.0 (same on every seed) | 5.0 [0.7, 9.3] | 0.0 (same on every seed) | 7 [2, 13] | 0.00 (same on every seed) | 0.00 (same on every seed) |
| qwen2.5:1.5b | naive retry loop | 3 | 100.0% (same on every seed) | 0.7 [0.0, 2.1] | 0.0 (same on every seed) | 11.7 [1.6, 21.7] | 8 [0, 18] | 0.12 [0.00, 0.43] | 1.47 [0.86, 2.09] |

Paired comparisons on the same model and seed:

- duplicate effects per run, naive retry loop minus agentqueue over 6 paired runs (same model and seed): mean difference 0.8, exact sign-flip p = 0.062 (the smallest p this many pairs can give is 0.031).
- duplicate effects per run, huey (SQLite) minus agentqueue over 6 paired runs (same model and seed): mean difference 0.0, exact sign-flip p = 1.000 (the smallest p this many pairs can give is 0.031).
- missing effects per run, naive retry loop minus agentqueue over 6 paired runs (same model and seed): mean difference 0.0, exact sign-flip p = 1.000 (the smallest p this many pairs can give is 0.031).
- missing effects per run, huey (SQLite) minus agentqueue over 6 paired runs (same model and seed): mean difference 5.8, exact sign-flip p = 0.031 (the smallest p this many pairs can give is 0.031).
- repeated model calls per run, naive retry loop minus agentqueue over 6 paired runs (same model and seed): mean difference 6.5, exact sign-flip p = 0.031 (the smallest p this many pairs can give is 0.031).
- repeated model calls per run, huey (SQLite) minus agentqueue over 6 paired runs (same model and seed): mean difference -5.0, exact sign-flip p = 0.031 (the smallest p this many pairs can give is 0.031).

## SQLite and Postgres

No recorded run has both backends yet.

## Outside check

**Reference: [huey](https://pypi.org/project/huey/) on its SQLite queue, a library this project did not write.** Same workload, same chaos seeds, same receiver, same model proxy. Jobs that ended with a side effect: agentqueue 100.0%, huey 97.1%. The gap is 2.9 percentage points. The paired test over 6 runs gives p = 0.031.

The reason for the gap: huey takes a task off its queue when a worker picks it up. A worker that is SIGKILLed while it runs the task takes the task with it, and nothing retries it. agentqueue keeps the job in the file with a lease, so the next worker finds it when the lease runs out. huey's retries cover exceptions, not a dead process. The naive loop has the opposite problem: it never loses a job, and it sent 5 duplicate emails in 6 runs because a worker killed between the send and the next step starts that item again.

What this does not show: huey is built for a different job. It does not promise to survive a hard kill, and a supervisor that re-enqueues lost tasks could close much of the gap. The point of the comparison is the cost of that supervision when you write it yourself.

## What the model checker found

`spec/check.py` is a small model of the lease, replay and outbox protocol, written for this project. It has one job of 3 steps and 2 workers, with up to 3 kills, 3 stalls that outlast a lease and 4 attempts, and it visits every state of that model. It checks that no effect is applied twice, that no saved step is left without its outbox entry and that the job can still finish. It leaves out retries after errors, permanent failure, rate waits, requeue, failed sends, priorities and prune. It is not a proof about the code. A TLA+ version of the same machine is in `spec/AgentQueue.tla`. It has not been run through TLC.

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

These numbers come from a local fake provider with injected faults, so they measure the runner and not any model.

Run on 2026-11-21 on Intel(R) Xeon(R) Processor @ 2.10GHz, 4 cores, Python 3.13.18. Model: none: the local fake provider, no real model. Seeds: 1, 2, 3, 4, 5. Each run: 60 jobs, 3 model steps and 1 side effect per job, 4 worker processes, limits 900 requests per minute and 60000 tokens per minute.

| Fault level | Completion rate | Wasted calls per run | Duplicate effects | p50 job latency | p95 job latency | Requests per min, whole run (can top the limit on runs under a minute) | Limit breaks | Worker kills per run |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| low | 100.0% (same on every seed) | 3.0 [0.7, 5.3] | 0 (same on every seed) | 9.2 s [8.6 s, 9.7 s] | 12.0 s [11.8 s, 12.3 s] | 956 [947, 964] | 0 | 10.2 [6.5, 13.9] |
| medium | 100.0% (same on every seed) | 3.6 [1.5, 5.7] | 0 (same on every seed) | 9.8 s [9.5 s, 10.2 s] | 13.3 s [12.6 s, 14.0 s] | 870 [781, 958] | 0 | 32.6 [29.0, 36.2] |
| high | 99.7% [98.7%, 100.0%] | 15.8 [9.3, 22.3] | 0 (same on every seed) | 12.0 s [11.4 s, 12.6 s] | 20.1 s [19.1 s, 21.1 s] | 279 [220, 338] | 0 | 134.8 [122.7, 146.9] |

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
| medium | inline send, no key | 0.2 [0.0, 0.8] | not tracked |
| high | outbox, dedupe key | 0 (same on every seed) | 0.2 [0.0, 0.8] |
| high | inline send, no key | 0.2 [0.0, 0.8] | not tracked |

## Kill test

`agentqueue killtest` ran 200 runs on 2026-11-21 (seeds 0 to 199). 200 runs lost a worker to SIGKILL, 499 kills in all. 600 jobs succeeded and 0 went dead. Jobs left in another state: 0. Workers that hung: 0. Finished steps that ran again: 0. Unfinished steps that ran again after a kill: 121. Side effects missing at the receiver: 0. Redeliveries the receiver caught by dedupe key: 19.

## Engineering numbers

| Measure | v0.1.0-rc1 | v0.2.0 |
| --- | --- | --- |
| Tests | 165 | 333 |
| Line coverage of `src/` | 90% | 89.3% |
| Mutation score (`store.py`, `outbox.py`, mutmut) | not measured | 82.4% (703 of 853 mutants killed) |
| `mypy --strict src` | 115 errors | clean |
| Hypothesis tests (properties and a state machine) | 0 | 10 |
| Supply-chain checks | 0 | 5 |

Source files: `results/bench.json`, `results/killtest.json`, `results/quality.json`, `results/model.json` and `results/record/`.

# What exactly-once means for LLM jobs, measured

We built agentqueue to answer one narrow question. If you SIGKILL the workers of a job runner at random while it talks to a real model, does anything get lost or done twice? This page is our plain account of how we tested that, what the numbers say and where they stop being trustworthy.

## The question

An LLM job has two kinds of cost. A model call costs time and rate limit. A side effect, such as sending an email, cannot be taken back. A crash between doing something and writing down that you did it is the dangerous moment. If the runner redoes the work, the email may go out twice. If the runner assumes the work was done, it may never go out.

No sender can close that gap by itself. So when we say exactly-once, we mean something precise and smaller than it sounds. A finished step is saved once. Its side effect is written to an outbox in the same transaction. The effect is then sent at least once, with a key that never changes, and the receiver drops a key it has already seen. The effect happens once because two parties cooperate. A model call that was in flight when its worker died is not covered at all. It runs again.

## The setup

We ran three systems on one workload. The first is agentqueue, once with its [SQLite store](https://github.com/shreyas-tech7/agentqueue/blob/main/src/agentqueue/store.py) and once with its [PostgreSQL store](https://github.com/shreyas-tech7/agentqueue/blob/main/src/agentqueue/pg.py). The second is a naive loop that retries each call, has no outbox and marks a job done only when all of it is done. The third is [huey](https://pypi.org/project/huey/), a task queue we did not write, on its SQLite backend with `retries=2` and a one second retry delay.

Each run has 200 support tickets. A ticket takes two model calls, one to summarize and one to classify, and then one email to a fake receiver. The models are qwen2.5:1.5b and llama3.2:1b, served by Ollama on a GitHub Actions runner, on CPU, with three seeds each. A seeded loop kills a random worker with SIGKILL every 20 to 60 seconds and starts a new one. The run request is in [record/request.json](https://github.com/shreyas-tech7/agentqueue/blob/main/record/request.json) and the outcome of every matrix job is in [status.json](https://github.com/shreyas-tech7/agentqueue/blob/main/results/record/main-3/status.json).

The parent process, which is never killed, runs the receiver and a logging proxy in front of the model. Every count comes from those logs, such as [this receiver log](https://github.com/shreyas-tech7/agentqueue/blob/main/results/record/main-3/agentqueue/qwen2_5_1_5b/seed1/receiver.jsonl.gz). A separate script, [check_history.py](https://github.com/shreyas-tech7/agentqueue/blob/main/scripts/check_history.py), imports nothing from agentqueue and checks that jobs end once, no key is applied twice, no rate window is exceeded and no step result changes on replay.

## What the kills showed

agentqueue had [0 duplicate effects and 0 missing effects in 1,200 jobs](https://github.com/shreyas-tech7/agentqueue/blob/main/results/record/main-3/summary.json) on each backend, through [130 kills on SQLite and 129 on PostgreSQL](https://github.com/shreyas-tech7/agentqueue/blob/main/results/record/main-3/summary.json). The kills were not free. Workers called the model again for work a dead worker had started, [11 times on SQLite and 13 times on PostgreSQL](https://github.com/shreyas-tech7/agentqueue/blob/main/results/record/main-3/summary.json). A repeated call is cheap and a repeated email is not, so we accept that cost.

The receiver also saw a few keys a second time and dropped them. Those are the cases the dedupe key exists for. Without the check, each one would have been a second email.

The naive loop sent [4 duplicate emails](https://github.com/shreyas-tech7/agentqueue/blob/main/results/record/main-3/summary.json) and made [66 repeated model calls](https://github.com/shreyas-tech7/agentqueue/blob/main/results/record/main-3/summary.json). The repeated calls are not a like for like comparison. agentqueue was held to [30 requests per minute](https://github.com/shreyas-tech7/agentqueue/blob/main/record/request.json) by its own limiter, so it had fewer calls in flight at each kill. The duplicate emails are also weaker evidence than they look: a paired sign-flip test over six runs gives [p = 0.250](https://github.com/shreyas-tech7/agentqueue/blob/main/results/record/main-3/summary.json), so we do not claim a measured difference in duplicates.

huey never sent anything twice, and [41 of its 1,200 jobs](https://github.com/shreyas-tech7/agentqueue/blob/main/results/record/main-3/summary.json) never produced an email. It takes a task off its queue before running it, so a task held by a killed worker is gone. That is a design choice, not a defect. Of the comparisons, this gap is one that clears the usual bar, with [p = 0.031](https://github.com/shreyas-tech7/agentqueue/blob/main/results/record/main-3/summary.json), the smallest value six pairs can give.

## What the model checker showed

A chaos run samples a few hundred kills. It cannot say that no timing breaks the protocol. So we wrote a small [explicit-state checker](https://github.com/shreyas-tech7/agentqueue/blob/main/spec/check.py): one job of three steps, two workers, a few kills and a few stalls that outlast a lease. As built, it visited [287,110 states](https://github.com/shreyas-tech7/agentqueue/blob/main/results/model.json) and every check held.

A checker that never complains proves nothing, so we broke the design on purpose. With the receiver's dedupe check off, it found this in [eight steps](https://github.com/shreyas-tech7/agentqueue/blob/main/results/model.json): a worker sends an email, dies before it marks the entry sent, and the next dispatcher sends it again. With the outbox entry written after the step instead of with it, a kill between the two loses the email in [four steps](https://github.com/shreyas-tech7/agentqueue/blob/main/results/model.json). These are the windows that the dedupe key and the outbox exist for, found without waiting for luck.

The limits matter. This is a model that we wrote, of code that we wrote. It leaves out retries after errors, permanent failures, rate waits, requeue, failed sends and prune. TLC verifies the TLA+ model's invariants and eventual completion with deduplication. When the receiver applies repeats, TLC finds a trace that violates `NoDoubleEffect` after a worker dies between sending and marking an effect. [TLA+ model](https://github.com/shreyas-tech7/agentqueue/blob/main/spec/AgentQueue.tla)

## SQLite and PostgreSQL

On both backends the rate budget set the pace, so jobs per minute came out the same and says nothing about the databases. A step with no model call is close to the cost of one store transaction, and there PostgreSQL took longer, [about a millisecond against a tenth of one at the median](https://github.com/shreyas-tech7/agentqueue/blob/main/results/record/main-3/summary.json). The [results table](https://github.com/shreyas-tech7/agentqueue/blob/main/docs/results.md) has the p50 and p99, counted from the [history logs of the run](https://github.com/shreyas-tech7/agentqueue/tree/main/results/record/main-3). It is not a fair durability race: our SQLite store does not flush to disk on every commit, and PostgreSQL does by default.

## What surprised us

The first [smoke run](https://github.com/shreyas-tech7/agentqueue/tree/main/results/record/smoke-1) showed almost no duplicates for the naive loop. With an instant fake email receiver, a kill almost never landed between the send and the save. Adding a short send delay opened a window that any real provider has. A chaos test without a realistic window can pass a broken system.

The recorded logs also showed a bug that no test had. In the [earlier full run](https://github.com/shreyas-tech7/agentqueue/blob/main/results/record/main-2/status.json), a worker with no rate budget left claimed every waiting job only to put it back, [tens of thousands of times in a run](https://github.com/shreyas-tech7/agentqueue/blob/main/results/record/main-2/agentqueue/llama3_2_1b/seed1/history.jsonl.gz). Nothing failed, so nothing complained. The worker now pauses after such an attempt.

A review of the PostgreSQL and prune work found a way to lose an email that the chaos run could not have found. After a prune, SQLite can give a new outbox entry the row number of a deleted one, and a dispatcher that had stalled could then mark the new entry sent. The fix is to match the dedupe key too. The model leaves prune out, so it could not see this either.

## Limits

These are small models on CPU. We tested one workload with one kind of side effect, and a fake receiver that does what we ask. Three seeds per model is a small sample. The huey result describes huey with these settings, not every way to run it. We wrote the runner, the comparison harness and the model, so read the [harness](https://github.com/shreyas-tech7/agentqueue/blob/main/src/agentqueue/record.py) before trusting the comparison. PostgreSQL was tested with all workers on one machine.

On the engineering side, this release has [449 tests](https://github.com/shreyas-tech7/agentqueue/blob/main/results/quality.json) with [90.8 percent line coverage](https://github.com/shreyas-tech7/agentqueue/blob/main/results/quality.json). A mutation run on the store and the dispatcher killed [820 of 1022 mutants](https://github.com/shreyas-tech7/agentqueue/blob/main/results/quality.json).

## What to try next

Run it yourself. The [quickstart](quickstart.md) gets a queue running in ten minutes, and the [browser demo](browser-demo.md) lets you crash a worker and watch the replay without installing anything. To repeat the real-model run, change the run id in `record/request.json` and push.

Next we would like to repeat the runs with more seeds, add a side effect that is harder to dedupe than an email, and run PostgreSQL workers on separate machines.

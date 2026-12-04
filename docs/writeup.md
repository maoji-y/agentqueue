# What happens to an LLM job queue when you kill its workers

We built agentqueue to answer one narrow question. If you SIGKILL the workers of a job runner at random while it talks to a real model, does anything get lost or done twice? This page is the plain account of how we tested that, what the numbers say, and where they stop being trustworthy.

## The question

An LLM job has two kinds of cost. A model call costs time and rate limit. A side effect, such as sending an email, cannot be taken back. A crash between the two is the dangerous moment. If the runner retries the whole job, the model is called again and the email may go out twice. If the runner drops the job, the email never goes out.

agentqueue keeps each step result in SQLite and writes outgoing effects to an outbox with a dedupe key. We claim that a killed worker costs at most a repeated model call and never a duplicate or missing effect, as long as the receiver checks the key. We wanted evidence for that claim from something other than our own unit tests.

## The setup

We ran three systems on the same workload. The first is agentqueue. The second is a naive retry loop that runs a job, retries on failure and has no outbox. The third is [huey](https://pypi.org/project/huey/), a widely used task queue, run with its defaults except `retries=2` and a one second retry delay.

Each run submits 200 jobs. A job makes one model call and then sends one email through a fake provider that records every delivery. The model is a real small model served by Ollama on a GitHub Actions runner, on CPU. We used two models, qwen2.5:1.5b and llama3.2:1b, and three seeds each. That is 18 runs and 3,600 jobs across all systems. The run request is in [record/request.json](https://github.com/shreyas-tech7/agentqueue/blob/main/record/request.json) and the status of the run is in [status.json](https://github.com/shreyas-tech7/agentqueue/blob/main/results/record/main-2/status.json).

A seeded chaos loop kills a random worker with SIGKILL every 20 to 60 seconds. The parent process hosts the receiver and a logging proxy in front of Ollama, so every count comes from logs that the systems under test cannot edit. The receiver adds a small send delay, because without one the window between "sent" and "recorded" is too short to hit.

The counts are made by [record_report.py](https://github.com/shreyas-tech7/agentqueue/blob/main/src/agentqueue/record_report.py) from the raw logs, such as [this receiver log](https://github.com/shreyas-tech7/agentqueue/blob/main/results/record/main-2/agentqueue/qwen2_5_1_5b/seed1/receiver.jsonl.gz). A separate script, [check_history.py](https://github.com/shreyas-tech7/agentqueue/blob/main/scripts/check_history.py), reads only those raw logs and checks four properties without importing agentqueue. Jobs end once, no key is applied twice, no rate window is exceeded and no step result changes on replay.

## What the numbers show

Across 6 agentqueue runs, 1,200 jobs and 132 kills, we saw [0 duplicate effects and 0 missing effects](https://github.com/shreyas-tech7/agentqueue/blob/main/docs/results.md). Killed workers did cost something. The model was called again [30 times](https://github.com/shreyas-tech7/agentqueue/blob/main/docs/results.md) for work that a dead worker had already started, which is 0.23 repeated calls per kill. A repeated call is cheap and a repeated email is not, so we accept this cost. The repeated-call counts are not like for like, though. Because of the limiter, agentqueue has fewer calls in flight at the moment of a kill, and the kills follow the clock. We do not call the gap between 0.23 and 1.4 a design effect.

The naive retry loop did worse in both ways. Across its runs it produced [5 duplicate effects](https://github.com/shreyas-tech7/agentqueue/blob/main/docs/results.md) and made [69 repeated model calls](https://github.com/shreyas-tech7/agentqueue/blob/main/docs/results.md) over 50 kills, about 1.4 per kill.

Huey behaved differently. It had no duplicates and no repeated calls, but it lost work. [35 of its 1,200 jobs never produced an effect](https://github.com/shreyas-tech7/agentqueue/blob/main/docs/results.md), which is 2.9 percent, over 53 kills. This matches how huey works. It pops a task before it runs it, so a task held by a killed worker is gone. We make no claim that huey is badly designed. Its defaults trade lost tasks for never repeating work, and our workload is the one that exposes that trade.

We also ran a paired sign-flip test across seeds. The p-values are in the [results table](https://github.com/shreyas-tech7/agentqueue/blob/main/docs/results.md). Huey's missing effects against agentqueue gave p = 0.031, and repeated calls against the naive loop gave p = 0.031. The duplicate effects of the naive loop gave p = 0.062, which is not below 0.05. With three seeds per model the smallest possible p-value of this test is small but not tiny, so we read the duplicate result as a direction and not a proven difference.

## What surprised us

The first smoke run, kept in [results/record/smoke-1](https://github.com/shreyas-tech7/agentqueue/tree/main/results/record/smoke-1), showed almost no duplicates for the naive loop or huey. We had expected the naive loop to fail often. The reason was timing. With an instant fake email provider the kill almost never landed between "sent" and "recorded". Adding a send delay widened that window to something a real provider has anyway, and the duplicates appeared. The lesson is that a chaos test without a realistic window can pass a broken system.

The first full run, [main-1](https://github.com/shreyas-tech7/agentqueue/blob/main/results/record/main-1/status.json), failed in about 60 seconds. Every job died with an `AttributeError` because the command line had no flag for the send delay. We fixed the flag, added a regression test and reran as main-2. We left the failed run in the repository on purpose.

The most useful bug of this upgrade came from a Hypothesis property test. It generated the string `NAN` as a retry-after header value, and our duration parser returned a float NaN. A NaN pause compares false against everything, so a provider could have pushed the pause logic into undefined behaviour. The fix is in [ratelimit.py](https://github.com/shreyas-tech7/agentqueue/blob/main/src/agentqueue/ratelimit.py) and the regression tests are in the test suite.

Wall time also differed. An agentqueue run took about 960 seconds, while naive runs took between 195 and 441 seconds and huey runs between 256 and 466 seconds. Because kills are timed by the clock, slower runs get more kills. The per-kill rates in the table adjust for the number of kills, but not for how many calls were in flight.

## Limits

These are small models on CPU, so each call is slow. agentqueue was held to 30 requests per minute by its own limiter and sent about 25. The naive loop and huey have no limiter in this setup and sent 56 to 80 per minute. That is why agentqueue runs took about 960 seconds and the others far less. We tested one workload with one kind of side effect. Three seeds per model is a small sample, and a longer run could find a rare failure that 132 kills did not. The huey result describes huey with these settings and not every way to configure it. We wrote the three runners ourselves, and while the checker reads only logs, a reader should still look at the [runner code](https://github.com/shreyas-tech7/agentqueue/blob/main/src/agentqueue/record.py) before trusting the comparison.

The result is also bounded by the receiver. Exactly-once effects need a receiver that checks the dedupe key. Without that, agentqueue gives at-least-once delivery with a stable key and nothing more.

On the engineering side, the same release has [321 tests, 89.3 percent line coverage and a clean mypy strict run](https://github.com/shreyas-tech7/agentqueue/blob/main/results/quality.json). A mutation run killed 703 of 853 mutants, which is 82.4 percent. The mutants cover only `store.py` and `outbox.py`, and the run leaves out the slow tests. Of the 150 survivors, 147 are case changes of SQL keywords and row keys that SQLite ignores, so no test can kill them.

## What to try next

Run it yourself. The [quickstart](quickstart.md) gets a queue running in ten minutes, and the [browser demo](browser-demo.md) lets you crash a worker and watch the recovery without installing anything. To repeat the real-model experiment, edit `record/request.json` and push. A GitHub Actions run produces a new directory under `results/record/`.

The next questions we would like answered are a longer run with more seeds, a second kind of side effect such as a database write that is not idempotent, and a larger model where a call takes long enough for the lease logic to matter.

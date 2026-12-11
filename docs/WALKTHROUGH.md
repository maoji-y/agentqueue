# Walkthrough

A tour of every file. Short sentences, one idea each.

## The big picture

You submit a job. The job waits in a SQLite file. A worker takes it. The worker runs the job one step at a time. Each finished step is saved. If the worker dies, another worker starts the job again. The saved steps are skipped. Side effects wait in an outbox. A dispatcher sends them. The receiver ignores repeats.

## src/agentqueue

- `__init__.py` holds the version.
- `py.typed` tells type checkers that the package ships its own types.
- `__main__.py` lets you run `python -m agentqueue`.
- `clock.py` has two clocks. `RealClock` reads real time. `FakeClock` moves only when a test says so. Every part of the code asks a clock for time, so tests run fast.
- `states.py` is the state machine. It is one table: a state and an event give the next state. `next_state` raises an error for any move that is not in the table.
- `store.py` is the SQLite store. `connect` turns on WAL mode. `Store.tx` opens `BEGIN IMMEDIATE`, which takes the write lock at once. `submit` uses `ON CONFLICT DO NOTHING` on the idempotency key. `claim` first recovers jobs whose worker died, then takes the next runnable job and hands out a lease token. `commit_step` saves a step result and its outbox entries together. `finish` moves the job to its next state. `requeue` brings a dead job back, and `requeue_outbox` resends dead outbox entries. `prune` deletes old finished jobs. `open_store` picks SQLite or PostgreSQL from the target. Every write checks the lease token first. The `meta` table holds a random store id that starts every dedupe key.
- `pg.py` is the PostgreSQL store. It reuses the SQL of `store.py`. It turns `?` into `%s` and turns comment marks into `FOR UPDATE` and `FOR UPDATE SKIP LOCKED`. A job whose worker died comes back when its lease ends, because a process id means nothing on another host.
- `worker.py` runs jobs. `@job("kind")` registers a function. `Context.step` returns a saved result or runs the step and saves it. `Context.model` calls the provider inside the rate budget. `Context.emit` adds an outbox entry to the current step. `run_once` claims one job and sorts out what happened. `Context._acquire` renews the lease and takes rate budget. If the step already sent a call, it waits for budget in place instead of throwing the step away. `dispatch_once` sends one outbox entry, and moves it to the dead list after a permanent error or 20 tries. `work` loops over both. `Crasher` is the test hook that kills the process at a chosen point.
- `ratelimit.py` keeps the limits. `Limits` holds one provider's numbers, and `check_limits` refuses a burst that is not below its limit. `acquire` takes one request and some tokens from three buckets, or raises `RateWait`. `report` records how the call ended and moves the circuit breaker. `pause_from_headers` reads `retry-after` and `x-ratelimit-*`. `audit_calls` replays a request log through the buckets and the windows.
- `record.py` is the record lane. `run` starts a receiver and a logging proxy, runs one system (agentqueue, a naive retry loop or huey) on a model, kills a random worker every 20 to 60 s and writes raw logs. `replay` reruns a recorded run offline from its cache.
- `record_huey.py` is the huey side of the comparison: the same ticket work as a huey task.
- `outbox.py` is the dispatcher. `dispatch_once` takes one pending outbox entry, sends it with its dedupe key and marks it sent. It moved out of `worker.py` in v0.2.
- `adapter.py` builds the OpenAI-style request and runs record and replay mode. `AGENTQUEUE_MODEL_MODE=record` saves every reply to the cache file. `replay` reads only that file, so a number can be rerun offline.
- `errors.py` names the error classes. `classify_status` turns an HTTP status into one. `backoff` picks a full-jitter wait. `retry_delay` makes `retry-after` a floor.
- `receiver.py` sends outbox entries. `send` posts to an HTTP target with an `Idempotency-Key` header, or writes to a SQLite receiver. `SqliteReceiver` applies each key once and counts deliveries.
- `fakeprovider.py` is the fake model server. `Faults` holds the fault rates. `FakeProvider` serves on 127.0.0.1. It also has a receiver at `/receive` and counters at `/stats`. Run it by hand with `python -m agentqueue.fakeprovider`.
- `examples.py` has the example jobs: `summarize`, `classify`, `send_email`, `bench` and the baseline `bench_naive`.
- `chaos.py` holds the kill test and the benchmark. `killtest` is a job that logs each step run and whether its result was already saved. `kill_run` runs one seed and kills workers. `kill_suite` runs many seeds in parallel. `bench_run` runs one benchmark run with the fake provider and four workers. `bench_suite` runs the grid. `interval` makes the 95% t interval.
- `record_report.py` counts one recorded run from its raw logs (duplicate effects, missing effects, repeated model calls, kills), averages over seeds with a t interval and runs the exact paired sign-flip test. It also writes the sentences for the README headline and the outside check.
- `report.py` writes README.md and docs/results.md from `results/`. `main(check=True)` fails if they are out of date.
- `cli.py` is the command line: `submit`, `work`, `dispatch`, `status`, `requeue`, `prune`, `bench`, `killtest`, `record` and `readme`.

## tests

- `conftest.py` blocks any connection that is not local. It also puts each test in a temp folder.
- `helpers.py` makes a store with a fake clock and a set of limits.
- `test_network_guard.py` proves the guard blocks a remote host.
- `test_record_report.py`, `test_store_details.py`, `test_outbox_details.py`, `test_stateful.py`, `test_properties.py`: counting from logs, exact store and outbox values from the mutation run, the Hypothesis state machine and the property tests.
- `test_postgres.py` runs the store, the state machine and the record lane on a real PostgreSQL server. It skips unless `AGENTQUEUE_TEST_PG` is set. `test_priority.py`, `test_prune.py`, `test_rate_backoff.py` and `test_clock_under_lock.py` cover priorities, pruning and two fixed bugs.
- `test_record.py`, `test_adapter.py`, `test_history.py`, `test_check_history.py`, `test_replay_order.py`, `test_heartbeat.py`: the v0.2 additions.
- `test_clock.py`, `test_store.py`, `test_states.py`, `test_steps.py`, `test_idempotency.py`, `test_outbox.py`, `test_ratelimit.py`, `test_retry.py`, `test_fakeprovider.py`, `test_cli.py`: one file per area.
- `test_kill.py` runs the 200 kill runs. It also proves the rerun detector works on a broken replay.
- `test_bench.py` runs a small live benchmark and checks the shipped results file.
- `test_readme.py` checks that the README matches the results.
- `test_repo.py` checks the files, the README order, the writing rules and the CI shape.
- `test_auth.py` checks that the API key goes only to safe URLs and never follows a redirect.
- `test_demo_page.py` runs the browser demo's glue under CPython and checks the page.
- `test_record_ci.py` checks the request validator and the artifact collector of the record workflow.
- `test_release_review.py` holds one regression test for each defect the v0.2.0 release review found.
- `test_writeup.py` keeps the write-up inside its word budget and checks that its numbers link to the result files they match.

## Other files

- `init.sh` is the one command that sets up and tests everything.
- `examples/limits.toml` shows the limits format.
- `spec/check.py` visits every state of a model of the protocol and writes `results/model.json`. `spec/AgentQueue.tla` with `AgentQueue.cfg` and `NoDedupe.cfg` is the same machine in TLA+, not yet run through TLC. `tests/test_model.py` checks that the good configuration holds and the broken ones fail.
- `tests/test_adversarial.py` holds the scenarios of an agent that got only the README and the code and tried to break each promise: kills, lease races, bad receivers, odd step names and values, and rate limits across restarts.
- `scripts/check_history.py` checks a recorded run from its raw logs only: each job ends once, no key is applied twice, no rate window is exceeded, no step result changes on replay. `scripts/record_ci.py` plans the record matrix and files the results. `scripts/quality_numbers.py` writes `results/quality.json`.
- `scripts/check_links.py` checks links in the docs. `scripts/make_social_preview.py` draws the social preview with no image library.
- `scripts/make_demo.py` records a real replay run as the animated SVG in the README. `scripts/make_crash_gif.py` draws the crash and restart GIF from a real run. It needs Pillow.
- `docs/demo/index.html` is the browser demo. `docs/demo/demo_glue.py` runs the real package under Pyodide with stand-ins for sockets, threads and SIGKILL.
- `mkdocs.yml` builds the docs site. `.github/workflows/docs.yml` publishes it to GitHub Pages once the owner turns Pages on.
- `docs/templates/README.md.tmpl` is the README with blanks for the numbers.
- `results/` holds the benchmark and kill test results, the model checker output and the quality numbers. `results/record/` holds the raw logs of real-model runs, and `summary.json` in a run folder holds the counts that `agentqueue readme` made from them.
- `.github/workflows/ci.yml` runs `init.sh` on Python 3.11 and smoke-tests the built wheel. `quality.yml` runs mypy, coverage, the history checker, pip-audit, actionlint, zizmor and gitleaks. `record.yml` runs the real-model chaos lane. `release.yml`, `codeql.yml` and `scorecard.yml` do what their names say. `bench.yml` runs the benchmark by hand.

# Changelog

## v0.2.0 (unreleased)

Release commit: filled in by the owner when the tag is made.

Real-model evidence, an outside check, a shippable package and a docs site.

- Real-model record lane. A GitHub Actions run hosts Ollama, a deduping receiver and a logging proxy, SIGKILLs a random worker every 20 to 60 seconds and compares agentqueue, a naive retry loop and huey. Results are in `results/record/main-3/` (SQLite and PostgreSQL, 4 workers) and `docs/results.md`.
- `scripts/check_history.py`, an independent checker that reads only raw logs and checks four properties.
- `record_report.py` builds every real-model number from raw logs, with a t interval and an exact paired sign-flip test.
- Fix: `AGENTQUEUE_API_KEY` went to any http URL and could follow a redirect to another host. It now goes only over https or to this machine, and the model client refuses redirects. Ported from the December cleanup branch, with `tests/test_auth.py`.
- Fix: `parse_duration` returned NaN for `nan` and a header of `inf` paused a provider for ever. Found by Hypothesis.
- Fix: `record run` took no `--send-latency` flag, so the first full run (`main-1`) failed at once. The flag now exists.
- Hypothesis property tests and a stateful `RuleBasedStateMachine`. 449 tests, 90.8 percent coverage, mypy strict clean, mutation score 80.2 percent on `store.py` and `outbox.py`. The PostgreSQL tests are not part of the mutation run, so mutants in the code only they reach survive.
- Workflows pinned to commit SHAs with least permissions: CI, quality, CodeQL, Scorecard, docs, bench, record and release. Dependabot for pip and actions.
- Package: `py.typed`, classifiers and URLs, wheel build and smoke test in CI, a release workflow with PyPI trusted publishing gated on the repo variable `PUBLISH_PYPI`.
- Docs: mkdocs site with a generated results page, a write-up, a design page, a runbook, a quickstart and a Pyodide browser demo that runs the real wheel. New `SECURITY.md` and `CITATION.cff`.
- Store: state moves only touch an allowlist of columns.
- PostgreSQL backend (`postgres` extra) with `FOR UPDATE SKIP LOCKED`. `--db` takes a `postgresql://` URL.
- Job priorities (`submit --priority`) and `agentqueue prune --older-than`.
- `spec/check.py`, an explicit-state model checker for the lease, replay and outbox protocol, run in CI, and an unchecked TLA+ spec of the same machine.
- Fix: under a rate limit a worker claimed every runnable job only to put it back. It now pauses.
- Fix: the clock was read before the write lock, so a lock wait shortened leases.
- Fix: a slow dispatcher could mark an entry that another dispatcher had sent as pending or dead.
- Fix: after a prune, a stalled dispatcher could mark a new outbox entry as sent. It now matches the dedupe key as well as the row id.
- An agent that saw only the README and the code wrote `tests/test_adversarial.py` to break each promise. The fixes below came from it.
- Fix: a receiver that redirected (301, 302 or 303) was marked sent although nothing was applied. Redirects are now refused and the entry goes dead.
- Fix: a job that caught a failed step and ran a fallback step failed with `ReplayMismatch` on its next replay.
- Fix: the first run saw a step's raw result and a replay saw its JSON form. Both now see the JSON form.
- Fix: a step name outside Latin-1 made its effects undeliverable.
- Fix: a step inside a step silently dropped the outer step's effects. It is now refused.
- Fix: a lone surrogate in a job error crashed the worker loop.
- Release review fixes:
  - A failed step that succeeded on a replay, after a fallback was saved, sent the effects of both paths. It now raises `ReplayMismatch` before anything is saved.
  - The browser demo loaded Pyodide from a URL parameter, so a link could run another host's script. The parameter is gone.
  - `work --jobs` could not import a module from the current folder.
  - Two processes upgrading a v0.1 database at once could crash with `duplicate column name`.
  - `record replay` counted duplicate effects per key, which could never be above zero. It counts per job.
- Issues 6, 7, 10 and 11 track the next ideas.

## v0.1.0-rc1 (2026-11-21)

Release commit: ab8aa98bf69ecda7356b430535650077755cb05a (the commit after it only writes this SHA into CHANGELOG.md, docs/HUMAN_STEPS.md and feature_list.json)

First release candidate.

- SQLite job store in WAL mode with idempotency keys and leases fenced by a token.
- Job state machine as an explicit table.
- Durable steps with replay. The replay key is the job ID plus the step name.
- Outbox committed with each step, dispatcher with dedupe keys `store:job:step:index`, and a dead list for entries that cannot be sent.
- Token buckets per provider for requests per minute, requests per day and tokens per minute, kept in the store. Pauses from `retry-after` and `x-ratelimit-*` headers.
- Retries by error class with full-jitter backoff, a circuit breaker per provider, a dead-letter table and `requeue`.
- Fake provider with seeded fault injection, on 127.0.0.1.
- Kill test (200 SIGKILL runs) and the chaos benchmark with a no-outbox baseline.
- Commands: submit, work, dispatch, status, requeue, bench, killtest, readme.

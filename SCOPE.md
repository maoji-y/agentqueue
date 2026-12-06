# Scope

agentqueue runs LLM jobs from a SQLite or Postgres queue. Jobs call a model endpoint and queue side effects in an outbox.

## What it may do

- Claim jobs, run their steps and save each step result in the SQLite file.
- Call the model endpoints named in the limits file, inside the rate budget.
- Send outbox entries to the targets a job names, each with a dedupe key.
- Start and kill its own worker processes during the kill test and the benchmark.

## What it must never do

- Send `AGENTQUEUE_API_KEY` over plain http to another host. `key_is_safe` in `worker.py` blocks it.
- Follow a redirect from a model endpoint. `NoRedirect` in `receiver.py` refuses it, so the key stays with the first host.
- Move a job to a state the table in `states.py` does not allow.
- Send a side effect inline outside the outbox, except in the `bench_naive` baseline job.
- Reach a non-local host during tests. `tests/conftest.py` blocks it.

## Steps that need a human yes

- Running against a real paid or free provider. A person sets the key and the limits file.
- Requeueing a `failed` or `dead` job. `agentqueue requeue` is a manual command.
- Pointing the outbox at a real receiver, for example a mail sender. The job author picks the target.
- Publishing a release.

## How we check it

`evals/cases.jsonl` lists state changes and their expected result. `tests/test_evals.py` runs every case.

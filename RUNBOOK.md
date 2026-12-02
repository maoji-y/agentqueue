# Runbook

agentqueue is a command line tool and a Python library. It has no hosted service.

## Start

1. Run `./init.sh`. It makes `.venv`, installs, lints and runs every test.
2. Run `source .venv/bin/activate`.
3. Submit a job with `agentqueue submit --kind classify --key ticket-1 --payload '{"ticket": "hi"}'`.
4. Start a worker with `agentqueue work --jobs mymodule --limits examples/limits.toml`.

## Stop

Press Ctrl-C in the worker terminal. A worker that dies mid-job leaves a lease. The next worker recovers the job when the lease runs out.

## Deploy

There is no deploy. Run workers on one machine that shares one SQLite file. A release is a git tag made by the owner.

## Roll back

1. Open a pull request that reverts the bad merge commit on `main`.
2. Wait for CI to pass, then merge.
3. The SQLite schema has no migrations. If a release changed the schema, start from a fresh queue file.

## Check health

- `agentqueue status` shows how many jobs sit in each state.
- Jobs stuck in `running` with an old lease are recovered by the next claim.
- `failed` and `dead` jobs are listed in the `dead_letters` table. Requeue them with `agentqueue requeue`.

## Rotate a key (owner does this)

Only a live run uses `AGENTQUEUE_API_KEY`. It lives in your shell, never in the repo.

1. Make a new key on the provider's site.
2. Delete the old key there.
3. Set the new value with `export AGENTQUEUE_API_KEY=...` and restart the workers.

## Common errors

- `BadTransition`: code tried a state change the table does not allow. Fix the caller, not the table.
- `IdempotencyConflict`: a job key was reused with other input. Use a new key.
- `readme --check` fails: results changed. Run `agentqueue readme` and commit the output.
- A job fails with a 3xx error: the provider sent a redirect. Put the final URL in the limits file.
- No `Authorization` header reaches the provider: the URL is plain http to another host. Use https.

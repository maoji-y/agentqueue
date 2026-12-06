# Runbook

How to run agentqueue, how to rerun the record lane and what to do when something breaks.

## Run it

Your own jobs need `--jobs yourmodule`, which loads that module in place of the examples.

```bash
./init.sh                        # venv, install, lint, link check, every test offline
source .venv/bin/activate
python -m agentqueue.fakeprovider --port 8000 &   # the provider named in examples/limits.toml
agentqueue submit --kind classify --key ticket-1 --payload '{"ticket": "charged twice"}'
agentqueue work --limits examples/limits.toml --until-empty   # runs the example jobs
agentqueue dispatch              # send pending outbox entries
agentqueue status                # counts by state, dead letters, pending outbox
```

## Run on PostgreSQL

```bash
pip install "agentqueue[postgres]"     # from a clone: pip install -e ".[postgres]"
export DB=postgresql://user@localhost/agentqueue
agentqueue submit --db "$DB" --kind classify --key ticket-1 --payload '{"ticket": "charged twice"}'
agentqueue work --db "$DB" --limits examples/limits.toml --until-empty
```

To run the PostgreSQL tests, point `AGENTQUEUE_TEST_PG` at a throwaway server. Each test makes and drops its own schema.

## Priorities and old jobs

```bash
agentqueue submit --kind classify --key urgent-1 --payload '{"ticket": "down"}' --priority 10
agentqueue prune --older-than 30d      # old succeeded jobs only, history stays
```

## Replay a recorded run offline

```bash
agentqueue record replay --out results/record/main-3/agentqueue/qwen2_5_1_5b/seed1 --jobs 200 --seed 1
```

Use the job count and seed of the recorded run. The command exits with 1 if any result differs from the recording or any effect lands twice.

Replay needs no network and no rate budget. It answers each model call from the saved cache, so it shows the real replies without the real wait.

## Rerun the record lane

1. Edit `record/request.json`. Change `run_id` to a new value such as `main-4`. The fields are `models`, `seeds`, `systems`, `jobs`, `workers`, `kill_min_s`, `kill_max_s`, `rpm`, `deadline_s` and `quiet_s`.
2. Commit and push the branch. A push that touches `record/request.json` starts the `record` workflow. You can also use "Run workflow" on the Actions tab.
3. Each system, model and seed is one matrix job. A job pulls the model, warms it up and records one run. Expect from 15 minutes to under an hour for a job.
4. The `collect` job commits `record: <run_id>` to the same branch with the results under `results/record/<run_id>/`.
5. Pull, then check the logs and rebuild the README:

```bash
git pull
python scripts/check_history.py results/record --all
agentqueue readme
```

## Recover from known failures

| Symptom | Cause | Fix |
| --- | --- | --- |
| Jobs stay `running` after a crash | The lease has not run out | Wait for the lease, or start another worker. The next claim recovers stale jobs. |
| Job is `dead` | Attempts used up | Read `agentqueue status`, fix the cause, then `agentqueue requeue ID` (or `--all`). It resumes after its last finished step. |
| Outbox entries are `dead` | A permanent error, a redirect or 20 failed sends | Fix the target, then `agentqueue requeue --outbox`. A redirect (301 to 308) means the target URL is wrong or asks for a login. The target is stored with the entry, so a moved route has to be restored at the old address. |
| `ReplayMismatch` | The job code changed its step order | Restore the old order, or finish the old jobs before the change. A new idempotency key starts fresh. |
| `LostLease` in a worker log | The step ran longer than its lease and the heartbeat could not renew | Raise `lease_s`, or check that the machine did not sleep. Another worker may have run the step, which is safe. |
| Model calls wait forever | The rate budget is spent | Check `status`. The job waits with no attempt used. Raise the limit in the limits file only if the provider allows it. |
| `record` job fails in under a minute | A flag or import error in the CLI | Open the job log. The `collect` job still files a `status.json` with the log tail. Fix and use a new `run_id`. |
| Ollama pull fails in a record job | The registry was down | Rerun with a new `run_id`. The model files cache between runs. |
| `check_history.py` reports a violation | A real bug or a damaged log | Read the message. It names the property and the job. Do not edit the log. |
| `readme --check` fails in CI | Results changed and the README did not | Run `agentqueue readme` and commit. |

## Release

1. `./init.sh`, then `python -m build` and `twine check dist/*`.
2. Update `CHANGELOG.md`.
3. Publish a GitHub release. The `release` workflow builds and attaches the files. It publishes to PyPI only when the repository variable `PUBLISH_PYPI` is `true` and a trusted publisher is set up on PyPI. See `docs/HUMAN_STEPS.md`.

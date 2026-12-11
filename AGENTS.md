# AGENTS.md

Instructions for coding agents and new contributors. `README.md` is the paired user-facing file. Keep the two in step.

## What this repo is

agentqueue is a runner for LLM jobs that survive crashes, stay inside free-tier rate limits and never apply a side effect twice, as long as the receiver checks the dedupe key. State lives in one SQLite file in WAL mode, or in PostgreSQL with the `postgres` extra. The SQLite runtime uses only the Python standard library.

Current work: the v0.2.0 upgrade. The brief is `docs/build/v2/UPGRADE_PROMPT.md`. Progress is in `docs/build/v2/PROGRESS.md`. Resume from there.

## Commands that exist

- `./init.sh`: venv, install, lint, link check, every test offline. Run it before and after a change.
- `agentqueue submit|work|dispatch|status|requeue`: the runner.
- `agentqueue killtest --runs 200 --out results/killtest.json`: the SIGKILL test.
- `agentqueue bench --out results/bench.json`: the scripted chaos benchmark (fake provider), about 6 minutes.
- `agentqueue readme [--check]`: writes README.md and docs/results.md from `results/`.
- `python scripts/check_links.py`, `python scripts/make_social_preview.py`.

## Rules

- Never type numbers into `README.md`. Edit `docs/templates/README.md.tmpl` and run `agentqueue readme`.
- Tests run offline. `tests/conftest.py` blocks non-local network. Every subprocess has a timeout. Tests write only to temp dirs.
- Every job state change goes through `states.next_state`.
- Job code is deterministic between steps. No clock or random reads outside `ctx.step`.
- Real-model numbers come only from `results/record/`. Scripted numbers stay in their own table.
- Keep secrets out of the repo. Run `gitleaks git --pre-commit --redact --staged` before a commit.
- Refer to the repo owner as "the owner". Do not write personal names into files.

## Layout

- `src/agentqueue/store.py`: schema, claims, leases, steps, finish, requeue.
- `src/agentqueue/pg.py`: the PostgreSQL store. Tests need `AGENTQUEUE_TEST_PG`, the URL of a throwaway server.
- `src/agentqueue/states.py`: the state machine table.
- `src/agentqueue/worker.py`: Context (`step`, `model`, `emit`), `run_once`, `work`.
- `src/agentqueue/outbox.py`: the outbox dispatcher.
- `src/agentqueue/ratelimit.py`: token buckets, header pauses, breaker, log audit.
- `src/agentqueue/errors.py`, `clock.py`, `receiver.py`, `fakeprovider.py`, `chaos.py`, `report.py`, `examples.py`, `cli.py`.
- `spec/`: `check.py`, the explicit-state model checker (its output is `results/model.json`), and `AgentQueue.tla`, which TLC checks in CI with both configurations.
- `tests/`: one file per area.
- `docs/`: site pages. `docs/build/v1` and `docs/build/v2` hold the build logs. Do not edit v1.
- `results/`: committed result files. `results/record/` holds real-model runs and replay caches.
- `scripts/`: link checker, history checker, demo recorder.

## Do not touch

`.venv/`, `logs/`, `docs/build/v1/`, the answer keys in `evals/`, and anything under `results/` that a script wrote, unless you rerun the script.

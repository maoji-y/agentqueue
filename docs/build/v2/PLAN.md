# agentqueue v0.2.0 Implementation Plan

> For agentic workers: use superpowers:executing-plans, one feature at a time, in the order of `feature_list.json`.

**Goal:** Prove agentqueue's guarantees on real open models under real SIGKILLs, checked by an independent history checker, and ship it as a package with a docs site.

**Architecture:** The runner appends raw events (claim, step commit, replay, finish, call) to an append-only `history` table in the same transaction as each state change. A receiver process, the proxy in front of the model and the chaos runner each write their own JSONL log. `scripts/check_history.py` uses only those logs and the standard library. A recorder (`agentqueue record run`) runs one system (agentqueue, naive loop or huey) against Ollama while killing a random worker every 20 to 60 s. A GitHub Actions matrix of model, seed and system runs it and a `collect` job commits results.

**Tech stack:** Python 3.11 stdlib at runtime. Dev: pytest, hypothesis, mutmut, mypy, build, twine, mkdocs-material. Comparison extra: huey (MIT). Ollama in Actions. Pyodide in the browser demo.

**Spec:** `UPGRADE_PROMPT.md` Part 2, `SCOPE.md`.

## Global constraints
- Runtime stays stdlib only. Tests stay offline. Costs stay zero.
- Every README number comes from a results file through `agentqueue readme`.
- Actions pinned by SHA, least `permissions`, no `pull_request_target`.

## Review focus
- A worker killed between the DB commit and the log write must not make the checker report a false violation. Fix: history rows are written inside the same transaction.
- A step order change on replay must fail the job as permanent, not retry forever.
- A heartbeat thread must use its own SQLite connection.
- Replay mode with a missing cache entry must fail loudly, not call the network.
- huey loses in-flight tasks on SIGKILL. Report finished jobs next to duplicates so the comparison is fair.

## Order of work
1. P05 `store.py`, `worker.py`: add `steps.seq` with a migration, check call position against recorded names, raise `ReplayMismatch(PermanentError)`. Heartbeat thread around each attempt.
2. P01 `adapter.py`: `chat(limits, prompt, max_tokens) -> Reply`. Modes live, record, replay from `AGENTQUEUE_MODEL_MODE` and `AGENTQUEUE_CACHE`. `Limits.model` field. Tests use `FakeProvider`.
3. P03 `history.py` writer, `scripts/check_history.py`, tests with hand-made bad logs for each property.
4. P04 `tests/test_stateful.py`.
5. Split the dispatcher into `outbox.py` (mutation target).
6. P06 and P02 `record.py`: ticket workload, receiver, logging proxy, chaos loop, three systems. `record.yml` workflow. Commit `record/request.json` early, then work on other features while it runs.
7. S01 and S02 report generator extensions, README template rewrite.
8. S05 mypy strict, coverage floor, hypothesis properties, mutmut, workflows.
9. S04 packaging and release workflow. S06 docs site. P07 demo. S08 recording. S07 write-up.
10. S09 to S12 clean-up, study kit, release check, hand-off.

## Assumptions
Logged in `DECISIONS.md`.

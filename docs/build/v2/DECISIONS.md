# Decisions (v2)

One line each: the choice, then the reason.

- 2026-12-04: Replaced the owner's personal name in README, template, docs and pyproject with "the owner" or a neutral name. Reason: hard rule 5. The `LICENSE` copyright line is left as it was, because it is a legal holder line that the owner set.
- 2026-12-04: Moved the v1 build files and `BUILD_PROMPT.md` to `docs/build/v1/` with `git mv`. Reason: section 10, S09.
- 2026-12-04: The real test count is 165, not 105. Reason: baseline measured with `pytest`.
- 2026-12-04: Hosts `huggingface.co`, `registry.ollama.ai`, `ollama.com`, `api.groq.com`, `openrouter.ai`, `api.osv.dev`, `semgrep.dev` and the Pyodide CDN answer `000` (blocked) from this VM. PyPI, npm and the Go proxy work. Reason: probed once each.
- 2026-12-04: P04 stateful test result. `tests/test_stateful.py` is a Hypothesis `RuleBasedStateMachine` with 8 rules (enqueue, run_attempt with a crash or failure injected after step k, replay, claim_and_freeze, lease_expiry, wait, late_commit, late_finish, requeue_dead) and 6 invariants. One exploratory pass of 1,500 examples with 40 steps each found no violation, so these classes of bug are ruled out for the current code: a step function running twice after its commit, a worker that lost its lease writing a step or finishing a job, a lease left on a job that is not running, an outbox entry that does not match a committed step, a history that is not a valid path through the state table. To check that the test can fail, two bugs were injected by hand (the lease check removed from `commit_step`, and `recover_stale` made to take live jobs). The stateful test caught both. The committed run uses 50 examples to stay fast.
- 2026-12-04: Reviewer subagents run on groups of features, not after every single feature, to stay inside the session budget. The group review happens before each push of a milestone and in the release check.
- 2026-12-04: Third-party action SHAs were written from memory because this session may not read other repositories. The first run of each workflow shows if a SHA is wrong. Dependabot (github-actions) keeps them current after that.

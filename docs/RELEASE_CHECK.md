# Release check

## v0.2.0, 2026-12-05

### 1. Code review

A fresh subagent that did not write the code read the full branch diff (without the recorded logs) and confirmed its findings with small scripts. It found six must-fix defects. All are fixed, each with a test that failed first.

| Finding | Done |
| --- | --- |
| A failed step that succeeded on replay, after a fallback was saved, sent the effects of both paths | It now raises `ReplayMismatch` before anything is saved. `tests/test_release_review.py` |
| The browser demo took the Pyodide location from a URL parameter, so a link could run another host's script | Parameter removed. `tests/test_demo_page.py` |
| The test count, coverage and mutation score described older code | Measured again after the last code change |
| `agentqueue work --jobs mymodule` could not import a module from the current folder | The current folder goes last on `sys.path`. Tested |
| Two processes upgrading a v0.1 database at once could crash | The columns are checked again under the write lock. Tested |
| `record replay` counted duplicate effects per key, which could never be above zero | It counts per job. Tested |

Smaller points. Fixed: the DESIGN wording on lease checks, two README sentences that said more than the code does, an assertion that could not fail, `twine` unpinned in the publish job and a second upload failing when a tag push and a release both publish. Left open and why (see DECISIONS.md): HTTP 408 and 409 stay permanent (issue 10), the publish job does not rerun tests, and the record workflow uses the `latest` Ollama image.

An earlier review the same day found six problems in the PostgreSQL, prune and model check work, and the adversarial scenarios of `tests/test_adversarial.py` found six more. Those are fixed too and listed in CHANGELOG.md.

The reviewer did not run `record replay` by hand: the build session's permission check refused the compound command that held it. The test suite replays a run offline with kills.

### 2. Tools

- `gitleaks git` on the full history: no leaks.
- `pip-audit`: no known vulnerabilities. The package itself is not on PyPI, so it was skipped.
- `ruff check --select S`: 21 notes, accepted. `S311` (10): `random` drives jitter and seeded fault and kill plans, not secrets. `S603` (5): the benchmark, the record lane and replay start `sys.executable` with arguments built in code. `S310` (6): the model call and the receiver refuse any scheme but http and https first. The other four are the record lane and the naive baseline, whose URLs come from the run config.
- `actionlint`: no findings.
- `zizmor --offline` on the workflows: no findings.
- `scripts/check_links.py`: no broken local links. Outside links are not fetched. It now skips the local `site/` and `mutants/` build folders.

### 3. Writing rules

The humanizer skill was not installed. Its rules were applied by hand, and `tests/test_repo.py` checks the dash, semicolon and filler rules on the prose files.

### 4. Outside check

A subagent that did not write the code started from the public branch (commit 67ffc79), followed the README, rechecked the results and tried every Done item. The quickstart worked. It reproduced the headline numbers from the raw logs and used huey as the outside reference: 100.0% of agentqueue jobs ended with a side effect against 96.6% for huey, a gap of 3.4 points. It passed the items except S03 (no headline rows in the before and after table), S07 (some numbers without a link to a results file) and S12 (hand-off not finished). P05 is blocked and has its fallback.

| Finding | Done |
| --- | --- |
| The before and after table had no headline numbers | Three rows added, read from result files. Tested |
| Some write-up numbers had no link, others linked a rendered page | They link to result files, including a new `summary.json` written from the raw logs. Tested |
| The scripted table and kill test were older than the code | Measured again |
| The runbook run steps failed as written | Rewritten and run as written, as were the README steps for your own jobs |
| DESIGN said the history checker covers every claim. It does not detect a lost effect | Wording corrected |
| A fresh clone counted one test fewer than the README | A generated, ignored page no longer adds a test case |
| The walkthrough left out files | Added |
| The docs site would have published the hand-off prompt | Excluded |
| Real results carried no date, and the scripted section had another title than the brief asks | Both fixed |
| The source distribution was mostly raw logs | `results/record` is left out |
| CHANGELOG, PROPOSALS and interview notes had wording slips | Fixed |
| `AGENTS.md` names an `evals/` folder the repo does not have | Left. A build session does not edit the owner's rules |
| The Docs, Scorecard and Release workflows have never run | Left. They need the merge and the owner's settings (HUMAN_STEPS) |
| A plain clone gets `main`, which is still v0.1 | Left until the pull request is merged |

### 5. Final state

After these fixes the full test suite passed with the PostgreSQL tests on, as did ruff, `mypy --strict`, `agentqueue readme --check`, the link checker and the history checker on every recorded run. The counts are in `results/quality.json`.

## v0.1.0-rc1, 2026-11-21

The steps from section 11 of the build prompt, run on 2026-11-21 before v0.1.0-rc1.

### 1. Code review

`ponytail-review` was not installed (see DECISIONS.md). In its place a fresh reviewer subagent, which did not write the code, read all of `src/` and confirmed its two biggest findings with small scripts. What it found and what was done:

| Finding | Kind | Done |
| --- | --- | --- |
| A step with two model calls and a burst of one looped for ever: a rate wait threw the step away and the replay sent call 1 again | must-fix | Fixed. A step that already sent a call waits in place, up to 120 s, and renews its lease. Test `test_step_with_two_calls_and_burst_of_one_finishes` |
| A burst equal to its limit gave a refill rate of 0, so rpm = 1 starved the provider for good | must-fix | Fixed. Bursts must be below the limit, defaults respect that, and a bucket that cannot refill raises a permanent error. Two tests in `test_ratelimit.py` |
| `LostLease` raised by `finish` escaped `run_once` and killed the worker | must-fix | Fixed. Test `test_lost_lease_during_finish_does_not_kill_the_worker` |
| The lease renewed only at step commits | should-fix | Fixed. It renews before every model call |
| Outbox entries retried for ever, so `work --until-empty` could hang | should-fix | Fixed. Dead list, `requeue --outbox`, two tests. The kill test now counts a hung worker apart from a kill |
| Dedupe keys were unique only inside one SQLite file | should-fix | Fixed. Keys start with a random store id. Test `test_dedupe_keys_differ_between_stores` |
| The pid check assumes one process namespace | should-fix | Not fixed. Written in the README Limits |
| Retry-After as an HTTP date was ignored | should-fix | Fixed. Test `test_retry_after_as_http_date` |
| A reply that is not JSON counted as a timeout | should-fix | Fixed. It is a server error now. Test `test_bad_reply_is_a_server_error` |
| A job result that is not JSON retried until dead | nit | Fixed. It fails at once. Test `test_non_json_result_fails_permanently` |
| A failed COMMIT left the transaction open | nit | Fixed in `Store.tx` |
| A new SQLite receiver object for every delivery | nit | Fixed, cached per path |
| The tokens-per-minute promise holds only for the token estimate | nit | Written in the README Limits |
| Recovery scans running jobs on every claim | nit | Not changed. Cheap at this scale |

The full `./init.sh` run then showed one more real bug: six processes that open a brand new SQLite file at once can get "database is locked" from `PRAGMA journal_mode=WAL`, which does not wait on the busy timeout. `store.connect` now retries it. The two-process idempotency test passed 15 runs in a row after the fix.

### 2. Security audit

Skipped, as the build prompt says. No sign-in, personal data or payments. Steps 1 and 3 cover it.

### 3. Tools

- `gitleaks git -v .`: no leaks found in the full history.
- `pip-audit` on the installed dependencies: no known vulnerabilities. The package itself is not on PyPI, so it was skipped.
- `ruff check --select S`: 11 notes, each checked by hand. `S311` (5): `random` is used for jitter and seeded fault plans, not for secrets. `S603` (2): the benchmark starts `sys.executable` with a fixed argument list. `S310` (3): the receiver accepts only http and https, the model call now refuses a provider url that is not http or https, and the naive baseline posts to the benchmark's own local receiver. `S608` (1): the column names in `Store._move` come from code, never from input.
- `actionlint`: no findings on both workflows.
- `scripts/check_links.py`: no broken local links. Three outside links are not fetched by the script: the CI badge, which works once the repo has a run on GitHub, and two articles.

### 4. Humanizer

Not installed (see DECISIONS.md). Its rules were applied by hand to README.md and docs/*.md: short plain sentences, no filler words, no dashes. `tests/test_repo.py::test_writing_rules` checks the dash, semicolon and filler rules on every prose file.

### 5. Outside check

A second fresh subagent cloned the repo to /tmp/outside-check, ran `./init.sh` there, checked each Done-means item with its own commands and edited nothing. It also ran the tests in a network namespace with only loopback, and they passed. It passed items 2 to 7 and failed item 1 only on the release SHA, which the release commit fills in. What it raised, and what was done:

| Finding | Done |
| --- | --- |
| The outbox's "0 duplicate effects" was a constant in the fake receiver, not a measurement | Fixed. The receiver now counts the same effect body applied under two different keys. Test `test_duplicate_effects_are_measured`. The benchmark was run again |
| Only 169 of the 200 kill runs actually killed a worker | Fixed. The first worker in every run now dies at a crash point that is sure to be reached. The test asks for a kill in all 200 runs |
| The rate audit checks the scheduler's own log, and the minute and day windows never fill in the benchmark | Written plainly in INTERVIEW_QA.md question 11 |
| Job latency is mostly queue wait, since all jobs are submitted at once | Written under the README results table |
| Requests per minute above 900 at the low level reads like a limit break | Explained under the README results table |
| One high-level run left a job dead, and the README did not say why | Explained under the README results table |
| The inline baseline barely differs from the outbox | Already said plainly in the README. Not changed |
| The tool results in this file could not be checked from the clone | Not changed. They were run in the build session as listed in section 3 |

### 6. Final state

After these fixes the benchmark (all levels, seeds 1 to 5, both baselines) and the 200-run kill test were run again on the final code, then `agentqueue readme`. `./init.sh` passed every test except `test_release_docs`, which needs the release SHA, and the release commit is followed by one commit that writes it. Every `passes` flag in feature_list.json was set from a passing check.

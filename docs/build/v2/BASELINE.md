# Baseline: v0.1.0-rc1 (the "before" side)

Measured on 2026-12-04 on the commit `36fa900` (main), from real commands.

| Measure | v0.1.0-rc1 |
| --- | --- |
| Tests | 165 passed (`pytest`, 35 s). The v1 brief said 105. The real count is 165. |
| Line coverage, `src/` | 90% (`pytest --cov=agentqueue`, 1324 statements, 129 missed). Worker subprocesses are not measured. |
| `ruff check src tests scripts` | clean |
| `ruff format --check` | clean |
| `mypy --strict src` | 115 errors in 10 files |
| Property tests | none |
| Mutation score | not measured |
| Supply-chain checks | none: no CodeQL, Scorecard, Dependabot, pip-audit, zizmor. Actions pinned by tag, not SHA |
| CI badge | workflow `ci.yml` exists. The badge image could not be fetched from this VM (github.com answers 400 to curl through the proxy), so its state is not verified here |
| Package | version `0.1.0rc1`, hatchling build, no release workflow, never built or checked with twine |
| Docs site | `docs/index.html` only. No Pages workflow |

## README headline numbers (v0.1.0-rc1)

All of them come from the local fake provider with injected faults. No real model was run.

| Source | Numbers | Lane |
| --- | --- | --- |
| `results/bench.json` (2026-11-21, seeds 1 to 5, 60 jobs a run) | completion 100% (low), 100% (medium), 99.7% (high). Duplicate effects 0 at every level. Limit breaks 0. Wasted calls per run 3.0, 3.6, 15.8 | fake provider, scripted faults |
| `results/killtest.json` (200 runs, seeds 0 to 199) | 499 SIGKILLs, 600 jobs succeeded, 0 dead, 0 finished-step reruns, 0 missing effects, 19 redeliveries caught by dedupe key | local SQLite receiver, no model |

Every headline number is scripted or fake. That is the problem v0.2.0 fixes.

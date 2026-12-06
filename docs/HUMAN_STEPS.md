# Human steps

Steps that only the owner can do, in order. The build sessions did not merge, tag, release, publish or change repository settings. Every step is free. The PyPI one cannot be undone.

Branch: `upgrade/v2`. Pull request: https://github.com/shreyas-tech7/agentqueue/pull/9

The v0.1.0-rc1 release commit was ab8aa98bf69ecda7356b430535650077755cb05a. It stays in history.

## 1. Review and merge

1. Read the diff of `src/agentqueue/store.py`, `src/agentqueue/worker.py`, `src/agentqueue/receiver.py`, `src/agentqueue/pg.py`, `src/agentqueue/record_report.py` and `.github/workflows/` in https://github.com/shreyas-tech7/agentqueue/pull/9, then merge it with a merge commit. The description closes issues 5 and 8.
2. Close https://github.com/shreyas-tech7/agentqueue/pull/4. Its branch is merged into `upgrade/v2`, so #9 replaces it.
3. Decide on https://github.com/shreyas-tech7/agentqueue/pull/3 (the December cleanup). Its API key fix is already in #9 with the same tests. The rest adds files to the root that v0.2.0 moved or replaced, so merging it after #9 conflicts. Close it, or keep only its `evals/cases.jsonl`, `tests/test_evals.py` and CI hygiene job in a fresh branch.

## 2. Check the site and the workflows

4. Check that the Pages source is "GitHub Actions": https://github.com/shreyas-tech7/agentqueue/settings/pages. The `docs` workflow then builds and deploys the site after the merge. Open https://shreyas-tech7.github.io/agentqueue/ and the browser demo at https://shreyas-tech7.github.io/agentqueue/demo/.
5. Check that the first CodeQL, Scorecard and record runs are green, and CI and Quality too: https://github.com/shreyas-tech7/agentqueue/actions. The Scorecard run needs a public repository. The record workflow runs when `record/request.json` changes or when started by hand.
6. Spot-check 20 labeled cases. This repository has no hand-labeled set, so check recorded cases instead. Pick 20 job ids from `results/record/main-3/naive/*/seed*/receiver.jsonl.gz` and `results/record/main-3/agentqueue*/*/seed*/receiver.jsonl.gz`. Confirm that each agentqueue job was applied once and that the naive duplicates match `docs/results.md`. Then run `python scripts/check_history.py results/record/main-3 --all` for the rest.

## 3. Publish

7. Only if you want it on PyPI, and before step 8: add a pending trusted publisher at https://pypi.org/manage/account/publishing/ for project `agentqueue`, owner `shreyas-tech7`, repository `agentqueue`, workflow `release.yml`, environment `pypi`. Then set the repository variable `PUBLISH_PYPI` to `true` at https://github.com/shreyas-tech7/agentqueue/settings/variables/actions. The name `agentqueue` was free on 2026-12-04. A PyPI version number cannot be reused once published.
8. Publish the GitHub release `v0.2.0` from `main`. From a terminal this is:

   ```bash
   git fetch origin
   git tag -a v0.2.0 origin/main -m "v0.2.0"
   git push origin v0.2.0
   gh release create v0.2.0 --title v0.2.0 --notes-file CHANGELOG.md
   ```

   `release.yml` builds the files, attaches them to the release and publishes to PyPI only if step 7 is done.
9. Put the release commit SHA into `CHANGELOG.md` where it says "filled in by the owner".

## 4. Clean up and polish

10. Delete the merged `claude/*` and `cleanup/*` branches: https://github.com/shreyas-tech7/agentqueue/branches
11. Upload `docs/social-preview.png` under https://github.com/shreyas-tech7/agentqueue/settings, General, Social preview.
12. Fill in the About box with the text in `docs/GITHUB_ABOUT.md`, set the website to the Pages URL and add the topics in `docs/topics.txt`.
13. Pin the repository or list it in your profile README. Decide whether `docs/build/v1/BUILD_PROMPT.md` and `docs/build/v2/UPGRADE_PROMPT.md` stay public.

## 5. Optional

14. Keys for a free provider. Add them as repository secrets at https://github.com/shreyas-tech7/agentqueue/settings/secrets/actions only if you add a workflow that uses them. None does today. To try a provider on your own machine, add a `[providers.<name>]` block to a copy of `examples/limits.toml` with its real limits and URL, set `AGENTQUEUE_API_KEY` in your shell and run a few jobs. Never commit the key.
15. Run `./init.sh` and `agentqueue killtest` on your own machine. These are checks the README lists as not done.

## Check the TLA+ spec with TLC

This is the one step Part 2 leaves to you. `spec/AgentQueue.tla` has never been run through TLC, because the build session was not allowed to download it (see `docs/build/v2/BLOCKERS.md`). The checked model is `spec/check.py`.

- Install Java 11 or newer and download `tla2tools.jar` from the releases page of `tlaplus/tlaplus`.
- Run the two configurations from the `spec` folder:

  ```bash
  cd spec
  java -XX:+UseParallelGC -cp /path/to/tla2tools.jar tlc2.TLC -config AgentQueue.cfg AgentQueue.tla
  java -cp /path/to/tla2tools.jar tlc2.TLC -config NoDedupe.cfg AgentQueue.tla
  ```

- The first run should report no error. The second should report a trace that breaks `NoDoubleEffect`.
- If both do, remove the NOT CHECKED comment, add a CI job that runs these two commands with a pinned jar and its checksum, and update the sentence in `src/agentqueue/report.py`. This is issue 11.

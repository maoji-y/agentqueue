# Human steps

Steps that only the owner can do, in order. The build sessions could not do them because the proxy refuses merges, tags, releases and repository settings from the build machine. Every step is free, and the PyPI one cannot be undone.

Branch: `claude/bold-goldberg-2dnc9f`. Pull request: https://github.com/shreyas-tech7/agentqueue/pull/4

The v0.1.0-rc1 release commit was ab8aa98bf69ecda7356b430535650077755cb05a. It stays in history.

## Before the release

1. Review and merge the pull request at https://github.com/shreyas-tech7/agentqueue/pull/4. Read the diff of `src/agentqueue/store.py`, `src/agentqueue/worker.py`, `src/agentqueue/record_report.py` and `.github/workflows/`. Merge with a merge commit.
2. Check that the Pages source is "GitHub Actions" (Settings, Pages). The `docs` workflow then builds the site and deploys it. Open https://shreyas-tech7.github.io/agentqueue/ and the browser demo at `/demo/`.
3. Check that the first CodeQL, Scorecard, Quality and record runs are green (Actions tab). The Scorecard run needs the repository to be public.
4. Spot-check 20 cases. Pick 20 job ids from `results/record/main-2/naive/*/seed*/receiver.jsonl.gz` and `results/record/main-2/agentqueue/*/seed*/receiver.jsonl.gz` and confirm that each agentqueue job appears once and that the naive duplicates match the numbers in `docs/results.md`. Run `python scripts/check_history.py results/record/main-2 --all` for the rest.
5. Upload `docs/social-preview.png` under Settings, General, Social preview.
6. Fill in the About box with the text in `docs/GITHUB_ABOUT.md`. Set the website to the Pages URL and add the topics in `docs/topics.txt`.
7. Optional, for a run against a free provider: add a `[providers.<name>]` block to a copy of `examples/limits.toml` with the provider's real limits and URL, set `AGENTQUEUE_API_KEY` in your shell and run a few jobs. Check the free limits first in cheahjs/free-llm-api-resources. Never commit the key.

## Publish

8. To publish on PyPI, add a pending trusted publisher on https://pypi.org/manage/account/publishing/ for project `agentqueue`, owner `shreyas-tech7`, repository `agentqueue`, workflow `release.yml`, environment `pypi`. Then set the repository variable `PUBLISH_PYPI` to `true` (Settings, Secrets and variables, Actions, Variables). The name `agentqueue` was free on 2026-12-04. A PyPI version number cannot be reused once published.
9. Publish the GitHub release `v0.2.0` from `main`, which makes the tag. From a terminal this is:

   ```bash
   git fetch origin
   git tag -a v0.2.0 origin/main -m "v0.2.0"
   git push origin v0.2.0
   ```

   Then create the release for that tag. `release.yml` builds the files, attaches them and publishes to PyPI only if step 8 is done.
10. Put the release commit SHA into `CHANGELOG.md` where it says "filled in by the owner".

## Clean up

11. Delete the merged `claude/*` and `cleanup/*` branches.
12. Pin the repo or list it in your profile README.
13. Decide whether `docs/build/v1/BUILD_PROMPT.md` and `docs/build/v2/UPGRADE_PROMPT.md` stay public.
14. Run `./init.sh` and `agentqueue killtest` on your own machine, and run one job against a real free provider. These are the checks the README lists as not done.

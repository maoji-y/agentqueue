# Human steps

Steps that only the owner can do, in order. The build session could not do them: the proxy refuses pull requests, tags and repo settings from the build machine.

Release commit: ab8aa98bf69ecda7356b430535650077755cb05a
Branch: `claude/build-agentqueue`

1. Open a pull request from `claude/build-agentqueue` into `main` at https://github.com/shreyas-tech7/agentqueue/pulls. Read the diff. Merge with a merge commit, so the release commit stays in the history of `main`. (The coordinator session may already have done this.)
2. Tag the release commit:

   ```bash
   git fetch origin
   git tag -a v0.1.0-rc1 ab8aa98bf69ecda7356b430535650077755cb05a -m "Release candidate 1"
   git push origin v0.1.0-rc1
   ```

   Or create a pre-release with that tag on the GitHub releases page.
3. Run the secret scan once more on a fresh clone: `gitleaks git -v .`
4. Fill in the About box with the text in docs/GITHUB_ABOUT.md and add the topics in docs/topics.txt, if the coordinator could not.
5. Upload `docs/social-preview.png` under Settings, General, Social preview.
6. Make the repo public. Done 2026-11-26: the repo is public.
7. Turn on Pages with source "GitHub Actions" (Settings, Pages). The `docs` workflow then builds and deploys the site.
8. Pin the repo or list it in your profile README.
9. Publish to PyPI with trusted publishing, if you want the package public. The name `agentqueue` was free on 2026-11-21.
10. For a live run, point the runner at a real free provider: add a `[providers.<name>]` block to a copy of examples/limits.toml with the provider's real limits and URL, set `AGENTQUEUE_API_KEY` in your shell, and run a few jobs. Check the free limits first in cheahjs/free-llm-api-resources. OmniRoute or LiteLLM can sit in front as a router, but both need keys, so they stay manual.
11. Decide whether `docs/build/v1/BUILD_PROMPT.md` stays public.

Human checks still listed as "not done yet" in the README:

- Read the diff of `src/agentqueue/store.py` and `src/agentqueue/worker.py`.
- Run `./init.sh` and `agentqueue killtest` on your own machine.
- Run one job against a real free provider.

## For v0.2.0

1. Merge the pull request after you read the diff of `src/agentqueue/store.py`, `src/agentqueue/worker.py` and `.github/workflows/`.
2. Check that the Pages workflow ran and the site opens. The browser demo is at `/demo/`.
3. Trusted publishing: on PyPI add a pending publisher for project `agentqueue`, owner `shreyas-tech7`, repository `agentqueue`, workflow `release.yml`, environment `pypi`.
4. Set the repository variable `PUBLISH_PYPI` to `true` in Settings, Secrets and variables, Actions. The release job skips PyPI until you do.
5. Tag and release: `git tag -a v0.2.0 <merge commit> -m "v0.2.0"` then `git push origin v0.2.0`. Put the commit SHA into CHANGELOG.md afterwards.
6. Turn on Dependabot alerts and code scanning if the repository settings do not already have them.

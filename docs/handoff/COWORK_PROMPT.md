# Prompt for Claude Cowork

Copy everything below the line into a Claude Cowork session that is signed in to the owner's browser.

---

Read AGENTS.md in the project root before you do anything. The repository is https://github.com/shreyas-tech7/agentqueue.

You do the free, reversible browser checks for the agentqueue v0.2.0 upgrade. Work through the list in order. Do not ask other questions and do not stop without a report.

Checks:

1. Open the Actions tab. List the latest run of CI, Quality, CodeQL, Scorecard, Docs and Record on the pull request branch `claude/bold-goldberg-2dnc9f` and on `main`. Write down each name, result and link.
2. Open Settings, Pages. Check that the source is "GitHub Actions". Open https://shreyas-tech7.github.io/agentqueue/ and check that the home page, the results page, the write-up and the command reference render. Open `/demo/`, press the crash buttons and check that the page shows a recovery and not an error.
3. Open the Security tab. Write down the CodeQL, Dependabot and secret scanning state.
4. Open the Insights tab, Community Standards. Write down which items are missing.
5. Upload `docs/social-preview.png` under Settings, General, Social preview. The file is in the repository. If you cannot reach it, say so.
6. Set the About box. Description, website and topics are in `docs/GITHUB_ABOUT.md`, `docs/topics.txt` and the Pages URL.
7. Open issues 5 to 8. Check that each one reads clearly and that one is labelled "good first issue".

Do not do any of these without asking the owner first:

- merge a pull request
- publish a release or create a tag
- publish to PyPI or change the `PUBLISH_PYPI` variable
- enter, paste or create keys or secrets
- delete branches
- sign in for the owner or pay for anything

End with a report. For each check give pass, fail or not reachable, with a link or a short quote. List anything you changed.

Then give the owner this prompt for the next Claude Code session:

> Context: agentqueue v0.2.0 upgrade on branch `claude/bold-goldberg-2dnc9f`, pull request https://github.com/shreyas-tech7/agentqueue/pull/4. The record lane ran on two small models with three seeds each. agentqueue had no duplicate or missing effects over 132 kills. The package builds, the docs site and browser demo are in place, and the release workflow waits for the owner.
>
> Complete: S01 to S12 as listed in `docs/build/v2/feature_list.json`.
>
> Open: the owner's steps in `docs/HUMAN_STEPS.md`, and any item that the Cowork report marks as fail.
>
> Read AGENTS.md, then docs/build/v2/UPGRADE_PROMPT.md, and follow it. Resume from docs/build/v2/PROGRESS.md on branch claude/bold-goldberg-2dnc9f. Do not ask questions. Do not stop until every Done-means item is true or blocked with a fallback.

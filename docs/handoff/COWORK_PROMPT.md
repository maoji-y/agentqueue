Read AGENTS.md in the project root before you do anything. The repository is https://github.com/shreyas-tech7/agentqueue.

You do the free, reversible browser checks for the agentqueue v0.2.0 upgrade. Work through the list in order. Do not ask other questions and do not stop without a report.

Checks:

1. Open the Actions tab. List the latest run of CI, Quality, CodeQL, Scorecard, Docs and Record on the pull request branch `upgrade/v2` and on `main`. Write down each name, result and link. A workflow that has not run yet is not a failure: say so.
2. Open the Security tab. Write down the CodeQL, Dependabot and secret scanning state.
3. Open the Insights tab, Community Standards. Write down which items are missing.
4. Open Settings, Pages. Check that the source is "GitHub Actions". Setting it is free and reversible. If pull request #9 is merged, open https://shreyas-tech7.github.io/agentqueue/ and check that the home page, the results page, the write-up and the command reference render. Open `/demo/`, press the crash buttons and check that the page shows a recovery and not an error. If it is not merged, say the site waits for the merge.
5. Upload `docs/social-preview.png` under Settings, General, Social preview. The file is on the `upgrade/v2` branch. If you cannot reach it, say so.
6. Set the About box. The description is in `docs/GITHUB_ABOUT.md`, the topics are in `docs/topics.txt` and the website is the Pages URL.
7. Open the open issues. Check that each one reads clearly and that one is labelled "good first issue".

Do not do any of these without asking the owner first:

- merge a pull request
- publish a release or create a tag
- publish to PyPI or change the `PUBLISH_PYPI` variable
- enter, paste or create keys or secrets
- delete branches
- sign in for the owner or pay for anything

End with a report. For each check give pass, fail or not reachable, with a link or a short quote. List anything you changed.

Then give the owner this prompt for the next Claude Code session:

> Context: agentqueue v0.2.0 on branch `upgrade/v2`, pull request https://github.com/shreyas-tech7/agentqueue/pull/9. All four phases of the upgrade are done. In real-model run `main-3`, agentqueue had no duplicate or missing effects on SQLite or PostgreSQL.
>
> Complete: every S and P item in `docs/build/v2/feature_list.json` except P05.
>
> Open: P05 (TLC was never run, see `docs/build/v2/BLOCKERS.md`), the owner's steps in `docs/HUMAN_STEPS.md`, and any item the Cowork report marks as fail.
>
> Read AGENTS.md, then docs/build/v2/UPGRADE_PROMPT.md, and follow it. Resume from docs/build/v2/PROGRESS.md on branch upgrade/v2. Do not ask questions. Finish at least one whole phase.

---

This file is the prompt itself. Paste all of it into a Claude Cowork session that is signed in to the owner's browser.

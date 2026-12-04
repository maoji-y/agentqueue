# Decisions (v2)

One line each: the choice, then the reason.

- 2026-12-04: Replaced the owner's personal name in README, template, docs and pyproject with "the owner" or a neutral name. Reason: hard rule 5. The `LICENSE` copyright line is left as it was, because it is a legal holder line that the owner set.
- 2026-12-04: Moved the v1 build files and `BUILD_PROMPT.md` to `docs/build/v1/` with `git mv`. Reason: section 10, S09.
- 2026-12-04: The real test count is 165, not 105. Reason: baseline measured with `pytest`.
- 2026-12-04: Hosts `huggingface.co`, `registry.ollama.ai`, `ollama.com`, `api.groq.com`, `openrouter.ai`, `api.osv.dev`, `semgrep.dev` and the Pyodide CDN answer `000` (blocked) from this VM. PyPI, npm and the Go proxy work. Reason: probed once each.

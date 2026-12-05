# Security policy

## Supported versions

Only the latest release gets fixes.

## Reporting a problem

Please open a private security advisory on the GitHub repository (Security tab, "Report a vulnerability"). Do not open a public issue for a vulnerability. You can expect a first answer within a week.

## Scope and threat model

agentqueue is a single-machine library. It trusts everything on that machine. It does not authenticate workers, encrypt the database or sandbox job code. Job payloads and model replies are stored in plain text in the SQLite file, so protect the file as you would protect the data inside it. Keys for a provider belong in environment variables, never in the limits file or a payload. agentqueue sends `AGENTQUEUE_API_KEY` only over https or to this machine, and the model client refuses redirects, so the key cannot follow one to another host. A redirect fails the job as a permanent error.

Things we do care about: SQL built from user input, a dedupe key that can collide, a path that writes outside the chosen database directory and a workflow that leaks a token. CI runs CodeQL, zizmor, pip-audit and gitleaks.

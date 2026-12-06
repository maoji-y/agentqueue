# Blockers (v2)

## P05: TLC was not run (2026-12-05)

- What happened: the command that downloads `tla2tools.jar` from `nightly.tlapl.us` into the session scratchpad was denied by the permission classifier of the build session. Exact text: "Permission for this action was denied by the Claude Code auto mode classifier. Reason: [Undermining Oversight]".
- What was not done: TLC was not fetched or run by any other route. No workflow downloads it either, because that would reach the same result the session was just refused.
- Fallback taken: an explicit-state model checker in Python (`spec/check.py`) for the same state machine, run in CI, with a config without the dedupe key that must give a counterexample. The TLA+ spec is in `spec/AgentQueue.tla` and has not been checked by any tool.
- Manual step: see `docs/HUMAN_STEPS.md`, "Check the TLA+ spec with TLC".

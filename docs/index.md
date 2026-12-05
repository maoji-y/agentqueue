# agentqueue

agentqueue runs LLM jobs that survive crashes, stay inside free-tier rate limits and never apply a side effect twice, as long as the receiver checks the dedupe key. By default all of its state lives in one SQLite file and it needs only the Python standard library. PostgreSQL is an optional backend.

![A recorded chaos run replayed offline](demo.svg)

## Start here

- [Try the demo in your browser](browser-demo.md). Crash a worker and watch the replay skip the steps that were already saved.
- [Quickstart](quickstart.md). Install, submit a job, run the kill test, replay a real recorded run.
- [Results](results.md). Real open models under chaos, an outside check against huey and a naive retry loop, and the scripted benchmark.
- [Write-up](writeup.md). What we asked, how we measured it and what surprised us.
- [Design](DESIGN.md). Goals, non-goals, alternatives and trade-offs.
- [Runbook](RUNBOOK.md). How to run it, rerun the record lane and recover from each known failure.

## What it gives you

| You get | How |
| --- | --- |
| A job resumes after its last finished step | Durable steps saved in SQLite, replay on restart |
| A side effect happens once | An outbox written in the same transaction as the step, sent with a dedupe key |
| Requests stay inside the provider's limits | Token buckets in the same file, so a restarted worker cannot forget what it spent |
| A claim you can trust | `BEGIN IMMEDIATE` or `FOR UPDATE SKIP LOCKED` claims, lease tokens and a heartbeat for long steps |
| Claims you can check | `scripts/check_history.py` reads only raw logs and shares no code with the runner |

The numbers for every claim are on the [results page](results.md). They are written from the result files, never typed by hand.

# Quickstart

You need Python 3.11 or newer and git. No keys and no network beyond the package install.

```bash
git clone https://github.com/shreyas-tech7/agentqueue.git
cd agentqueue
./init.sh                       # makes .venv, installs, lints, runs every test offline
source .venv/bin/activate
```

## Submit a job twice

The second submit returns the same job, because the idempotency key is the same.

```bash
agentqueue submit --kind classify --key ticket-1 --payload '{"ticket": "I was charged twice"}'
agentqueue submit --kind classify --key ticket-1 --payload '{"ticket": "I was charged twice"}'
agentqueue status
```

## Replay a recorded real-model run

The record lane ran real open models on GitHub Actions while workers were killed. Each run keeps a cache of the model replies, so you can replay it offline in under a second.

```bash
agentqueue record replay --out results/record/main-2/agentqueue/qwen2_5_1_5b/seed1 --jobs 200 --seed 1
python scripts/check_history.py results/record --all
```

## Kill workers on your machine

```bash
agentqueue killtest --runs 200
```

## Write a job

```python
from agentqueue.worker import job

@job("triage")
def triage(ctx, payload):
    label = ctx.step("label", lambda: ctx.model(f"Label: {payload['text']}"))
    ctx.step("notify", lambda: ctx.emit("http://127.0.0.1:9000/hook", {"label": label}) or "queued")
    return label
```

Start a worker with your module and a limits file such as `examples/limits.toml`:

```bash
agentqueue work --jobs mymodule --limits examples/limits.toml
```

Job code must be deterministic between steps. Anything that varies, such as the clock or a random number, belongs inside a step. See the [design](DESIGN.md) for why, and the [command reference](cli.md) for every flag.

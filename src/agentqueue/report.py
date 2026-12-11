"""Write README.md, docs/results.md and docs/cli.md from the result files and the parser. Nobody types the numbers.

`agentqueue readme` rewrites both files. `agentqueue readme --check` fails if either one
differs from what the result files say, and CI runs the check.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from agentqueue import record_report

ROOT = Path(__file__).resolve().parents[2]
TEMPLATE = ROOT / "docs" / "templates" / "README.md.tmpl"
BENCH = ROOT / "results" / "bench.json"
KILL = ROOT / "results" / "killtest.json"
LEVEL_ORDER = ("low", "medium", "high")


def _ci(
    m: dict[str, Any], fmt: str = "{:.2f}", scale: float = 1.0, top: float | None = None
) -> str:
    """Mean and t interval. The interval is cut at 0, and at `top` when given, since a count
    cannot go below 0 and a rate cannot go above 100%."""
    mean = fmt.format(m["mean"] * scale)
    if m["lo"] is None:
        return mean
    lo_v, hi_v = max(m["lo"], 0.0), m["hi"] if top is None else min(m["hi"], top)
    lo, hi = fmt.format(lo_v * scale), fmt.format(hi_v * scale)
    if lo == hi == mean:
        return f"{mean} (same on every seed)"
    return f"{mean} [{lo}, {hi}]"


def results_rows(bench: dict[str, Any]) -> list[list[str]]:
    rows = []
    for lv in LEVEL_ORDER:
        s = bench["summary"].get(lv)
        if not s:
            continue
        rows.append(
            [
                lv,
                _ci(s["completion_rate"], "{:.1f}%", 100, top=1.0),
                _ci(s["wasted_calls"], "{:.1f}"),
                _ci(s["duplicate_effects"], "{:.0f}"),
                _ci(s["p50_latency_s"], "{:.1f} s"),
                _ci(s["p95_latency_s"], "{:.1f} s"),
                _ci(s["requests_per_min"], "{:.0f}"),
                str(s["limit_violations"]),
                _ci(s["kills"], "{:.1f}"),
            ]
        )
    return rows


HEADERS = [
    "Fault level",
    "Completion rate",
    "Wasted calls per run",
    "Duplicate effects",
    "p50 job latency",
    "p95 job latency",
    "Requests per min, whole run (can top the limit on runs under a minute)",
    "Limit breaks",
    "Worker kills per run",
]


def md_table(headers: list[str], rows: list[list[str]]) -> str:
    out = ["| " + " | ".join(headers) + " |", "|" + " --- |" * len(headers)]
    out += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(out)


def naive_rows(bench: dict[str, Any]) -> list[list[str]]:
    rows = []
    for lv in LEVEL_ORDER:
        a, b = bench["summary"].get(lv), bench["summary"].get(f"{lv}-naive")
        if a and b:
            rows.append(
                [
                    lv,
                    "outbox, dedupe key",
                    _ci(a["duplicate_effects"], "{:.0f}"),
                    _ci(a["redeliveries"], "{:.1f}"),
                ]
            )
            rows.append(
                [
                    lv,
                    "inline send, no key",
                    _ci(b["duplicate_effects"], "{:.1f}"),
                    "not tracked",
                ]
            )
    return rows


def fault_rows(bench: dict[str, Any]) -> list[list[str]]:
    rows = []
    for lv in LEVEL_ORDER:
        f = bench["meta"]["levels"][lv]
        rows.append(
            [
                lv,
                f"{f['rate_429']:.0%}",
                f"{f['rate_500']:.0%}",
                f"{f['rate_timeout']:.0%}",
                f"{f['rate_slow']:.0%}",
                f"{f['rate_drop']:.0%}",
                f"parent kill every {f['kill_every_s']:g} s on average, crash point 1 to {f['crash_span']}",
            ]
        )
    return rows


def cost(bench: dict[str, Any]) -> str:
    lines = []
    for lv in LEVEL_ORDER:
        runs = [r for r in bench["runs"] if r["level"] == lv and not r["naive"]]
        if not runs:
            continue
        req = sum(r["requests_sent"] for r in runs) / sum(r["succeeded"] for r in runs)
        waste = sum(r["wasted_calls"] for r in runs) / sum(r["succeeded"] for r in runs)
        steps = bench["meta"]["model_steps_per_job"]
        lines.append(f"| {lv} | {steps} | {req:.2f} | {waste:.2f} |")
    head = (
        "| Fault level | Model calls a job needs | Requests sent per finished job |"
        " Wasted calls per finished job |\n| --- | --- | --- | --- |"
    )
    return head + "\n" + "\n".join(lines)


def kill_line(kill: dict[str, Any] | None) -> str:
    if not kill:
        return "The kill test has not been run yet."
    return (
        f"`agentqueue killtest` ran {kill['runs']} runs on {kill['meta']['date']}"
        f" (seeds {kill['base_seed']} to {kill['base_seed'] + kill['runs'] - 1})."
        f" {kill['runs_with_a_kill']} runs lost a worker to SIGKILL, {kill['kills']} kills in all."
        f" {kill['succeeded_jobs']} jobs succeeded and {kill['dead_jobs']} went dead."
        f" Jobs left in another state: {kill['bad_end_states']}."
        f" Workers that hung: {kill.get('hung_workers', 0)}."
        f" Finished steps that ran again: {kill['finished_step_reruns']}."
        f" Unfinished steps that ran again after a kill: {kill['unfinished_step_reruns']}."
        f" Side effects missing at the receiver: {kill['missing_effects']}."
        f" Redeliveries the receiver caught by dedupe key: {kill['redeliveries']}."
    )


def meta_line(bench: dict[str, Any]) -> str:
    m = bench["meta"]
    seeds = ", ".join(str(s) for s in m["seeds"])
    return (
        f"Run on {m['date']} on {m['cpu']}, {m['cores']} cores, Python {m['python']}."
        f" Model: {m['model']}. Seeds: {seeds}. Each run: {m['jobs_per_run']} jobs,"
        f" {m['model_steps_per_job']} model steps and 1 side effect per job,"
        f" {m['workers']} worker processes, limits {m['limits']['rpm']} requests per minute"
        f" and {m['limits']['tpm']} tokens per minute."
    )


REPO_TREE = "https://github.com/shreyas-tech7/agentqueue/tree/main/"
QUALITY = ROOT / "results" / "quality.json"


def quality_rows() -> list[list[str]]:
    if not QUALITY.exists():
        return []
    q = json.loads(QUALITY.read_text())
    a, b = q["v0_1"], q["v0_2"]
    mut = b["mutation"]
    mypy_now = "clean" if b["mypy_ok"] else f"{b['mypy_strict_errors']} errors"
    return [
        ["Tests", str(a["tests"]), f"{b['tests']}"],
        ["Line coverage of `src/`", f"{a['coverage_percent']}%", f"{b['coverage_percent']}%"],
        [
            "Mutation score (`store.py`, `outbox.py`, mutmut)",
            "not measured",
            f"{mut['score_percent']}% ({mut['killed']} of {mut['total']} mutants killed)",
        ],
        ["`mypy --strict src`", f"{a['mypy_strict_errors']} errors", mypy_now],
        [
            "Hypothesis tests (properties and a state machine)",
            str(a["property_tests"]),
            str(b["property_tests"]),
        ],
        ["Supply-chain checks", str(a["supply_chain_checks"]), str(len(b["supply_chain"]))],
        *headline_rows(a),
    ]


def headline_rows(before: dict[str, Any]) -> list[list[str]]:
    """The headline numbers of both versions, each v0.2 value read from its result file."""
    rows = []
    real = record_report.load()
    if real:
        t = record_report.system_totals(real)["agentqueue"]
        rows.append(
            [
                f"Real models, run `{real['run_id']}`: duplicate and missing effects",
                "no real model was run",
                f"{t['duplicate_effects']} and {t['missing_effects']} in {t['jobs']:,} jobs",
            ]
        )
    summary = json.loads(BENCH.read_text())["summary"]
    rates = [summary[lv]["completion_rate"]["mean"] * 100 for lv in LEVEL_ORDER if lv in summary]
    rows.append(
        [
            "Scripted: completion at low, medium and high faults",
            before["bench_completion"],
            ", ".join(f"{r:.1f}".removesuffix(".0") + "%" for r in rates),
        ]
    )
    if KILL.exists():
        rows.append(
            [
                "Scripted: worker SIGKILLs in the 200-run kill test",
                str(before["killtest_kills"]),
                str(json.loads(KILL.read_text())["kills"]),
            ]
        )
    return rows


def render_quality() -> str:
    rows = quality_rows()
    if not rows:
        return "No quality numbers yet. Run `python scripts/quality_numbers.py`."
    q = json.loads(QUALITY.read_text())
    return md_table(["Measure", f"v{q['v0_1']['version']}", f"v{q['v0_2']['version']}"], rows)


MODEL = ROOT / "results" / "model.json"


def render_model(data: dict[str, Any] | None = None) -> str:
    """What spec/check.py found, in plain words, from results/model.json."""
    data = data or json.loads(MODEL.read_text())
    by_name = {c["name"]: c for c in data["configs"]}
    b = by_name["as built"]["bounds"]
    table = md_table(
        ["Configuration", "States visited", "Result"],
        [
            [c["name"], f"{c['states']:,}", c["violation"] or "every check holds"]
            for c in data["configs"]
        ],
    )
    trace = "\n".join(
        f"{n}. {line[0].upper()}{line[1:]}."
        for n, line in enumerate(by_name["no dedupe"]["trace"], 1)
    )
    return (
        "`spec/check.py` is a small model of the lease, replay and outbox protocol, written for"
        f" this project. It has one job of {b['steps']} steps and {b['workers']} workers, with up"
        f" to {b['max_crashes']} kills, {b['max_stalls']} stalls that outlast a lease and"
        f" {b['max_attempts']} attempts, and it visits every state of that model. It checks that no"
        " effect is applied twice, that no saved step is left without its outbox entry and that"
        " the job can still finish. It leaves out retries after errors, permanent failure, rate"
        " waits, requeue, failed sends, priorities and prune. It is not a proof about the code."
        " TLC checks the TLA+ model in `spec/AgentQueue.tla` in CI. `AgentQueue.cfg` passes its"
        " invariants and eventual-finish property. `NoDedupe.cfg` produces a counterexample to"
        " `NoDoubleEffect`.\n\n"
        f"{table}\n\n"
        "A run that stops at a violation visits fewer states. With the receiver's dedupe check"
        f" switched off, this is a shortest way to a duplicate:\n\n{trace}\n\n"
        "The effect reached the receiver, and the worker died before it could write that down."
        " The entry still looked unsent, so it was sent again. A sender cannot close this gap,"
        " so the receiver has to drop the repeat."
    )


def render_readme() -> str:
    bench = json.loads(BENCH.read_text())
    kill = json.loads(KILL.read_text()) if KILL.exists() else None
    real = record_report.load()
    t = TEMPLATE.read_text()
    fills = {
        "{{META}}": meta_line(bench),
        "{{RESULTS_TABLE}}": md_table(HEADERS, results_rows(bench)),
        "{{FAULT_TABLE}}": md_table(
            ["Level", "429", "500", "Timeout", "Slow", "Dropped", "Worker SIGKILL"],
            fault_rows(bench),
        ),
        "{{NAIVE_TABLE}}": md_table(
            [
                "Fault level",
                "Side effect path",
                "Duplicate effects per run",
                "Redeliveries per run",
            ],
            naive_rows(bench),
        ),
        "{{COST_TABLE}}": cost(bench),
        "{{KILL_LINE}}": kill_line(kill),
        "{{REAL_META}}": record_report.render_meta(real),
        "{{REAL_HEADLINE}}": record_report.render_headline(real),
        "{{REAL_TABLE}}": record_report.render_table(real),
        "{{REAL_PAIRED}}": record_report.render_paired(real),
        "{{OUTSIDE}}": record_report.render_outside(real),
        "{{BACKENDS}}": record_report.render_backends(real),
        "{{QUALITY_TABLE}}": render_quality(),
        "{{MODEL}}": render_model(),
    }
    for k, v in fills.items():
        t = t.replace(k, v)
    return t


def render_results_page() -> str:
    """The results page of the docs site, in Markdown. Same numbers as the README."""
    bench = json.loads(BENCH.read_text())
    kill = json.loads(KILL.read_text()) if KILL.exists() else None
    real = record_report.load()
    return f"""# Results

Every table on this page is written by `agentqueue readme` from the files in `results/`.

## Real models, chaos run

{record_report.render_meta(real, REPO_TREE)}

{record_report.render_headline(real)}

{record_report.render_table(real)}

Paired comparisons on the same model and seed:

{record_report.render_paired(real)}

## SQLite and Postgres

{record_report.render_backends(real)}

## Outside check

{record_report.render_outside(real)}

## What the model checker found

{render_model()}

## Scripted benchmark (fake provider)

### Scripted harness checks

These numbers come from a local fake provider with injected faults, so they measure the runner and not any model.

{meta_line(bench)}

{md_table(HEADERS, results_rows(bench))}

Fault rates per model request and the worker kills:

{md_table(["Level", "429", "500", "Timeout", "Slow", "Dropped", "Worker SIGKILL"], fault_rows(bench))}

The outbox against an inline send:

{md_table(["Fault level", "Side effect path", "Duplicate effects per run", "Redeliveries per run"], naive_rows(bench))}

What a job costs in model requests, which is what a free tier counts:

{cost(bench)}

## Kill test

{kill_line(kill)}

## Engineering numbers

{render_quality()}

Source files: `results/bench.json`, `results/killtest.json`, `results/quality.json`, `results/model.json` and `results/record/`.
"""


def render_cli_page() -> str:
    """The command reference, written from the argparse parser so it cannot drift."""
    from agentqueue.cli import build_parser

    saved = os.environ.get("COLUMNS")
    os.environ["COLUMNS"] = "88"
    try:
        return _cli_markdown(build_parser())
    finally:
        if saved is None:
            os.environ.pop("COLUMNS", None)
        else:
            os.environ["COLUMNS"] = saved


def _cli_markdown(parser: argparse.ArgumentParser) -> str:
    import argparse

    sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    out = [
        "# Command line",
        "",
        "Written by `agentqueue readme` from the parser, so it matches the code.",
        "",
        "```text",
        parser.format_help().rstrip(),
        "```",
    ]
    for name, sp in sub.choices.items():
        out += ["", f"## `agentqueue {name}`", "", "```text", sp.format_help().rstrip(), "```"]
    return "\n".join(out) + "\n"


def main(check: bool = False) -> int:
    targets = {
        ROOT / "README.md": render_readme(),
        ROOT / "docs" / "results.md": render_results_page(),
    }
    data = record_report.load()
    if data is not None:
        out = record_report.RECORD_DIR / data["run_id"] / "summary.json"
        targets[out] = json.dumps(record_report.summary(data), indent=2, sort_keys=True) + "\n"
    stale = [p for p, text in targets.items() if not p.exists() or p.read_text() != text]
    if check:
        for p in stale:
            print(f"out of date: {p.relative_to(ROOT)}. Run `agentqueue readme`.")
        return 1 if stale else 0
    # The command page is written but never checked or committed: argparse words its help a
    # little differently from one Python version to the next.
    (ROOT / "docs" / "cli.md").write_text(render_cli_page())
    print("wrote docs/cli.md (not committed)")
    for p, text in targets.items():
        p.write_text(text)
        print(f"wrote {p.relative_to(ROOT)}")
    return 0

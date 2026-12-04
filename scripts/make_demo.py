#!/usr/bin/env python3
"""Record a real replay run as an animated SVG for the README.

It runs the commands below in the repository, captures what they print and draws it as a
terminal session. Nothing in the picture is typed by hand. A line appears when the command that
printed it would have printed it, and the whole thing loops.

Usage: make_demo.py [--out docs/demo.svg]
"""

from __future__ import annotations

import argparse
import html
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUN = "results/record/main-2/agentqueue/qwen2_5_1_5b/seed1"
COMMANDS = [
    f"agentqueue record replay --out {RUN} --jobs 200 --seed 1",
    "python scripts/check_history.py results/record/main-2 --all",
]
WIDTH, LINE_H, PAD, COLS = 900, 20, 16, 104
TYPE_S, OUT_S, PAUSE_S, HOLD_S = 0.03, 0.09, 0.6, 4.0


def capture(cmd: str) -> list[str]:
    bin_dir = ROOT / ".venv" / "bin"
    env_cmd = f'PATH="{bin_dir}:$PATH" {cmd}'
    p = subprocess.run(  # noqa: S602 - commands are the constants above
        env_cmd, shell=True, cwd=ROOT, capture_output=True, text=True, timeout=300
    )
    lines = (p.stdout + p.stderr).splitlines()
    if p.returncode != 0:
        raise SystemExit(f"command failed ({p.returncode}): {cmd}\n" + "\n".join(lines[-10:]))
    return lines


def clip(line: str) -> str:
    return line if len(line) <= COLS else line[: COLS - 1] + "…"


def build(sessions: list[tuple[str, list[str]]]) -> str:
    events: list[tuple[float, str, str]] = []  # (start time, css class, text)
    t = 0.3
    for cmd, out in sessions:
        text = "$ " + cmd
        events.append((t, "cmd", clip(text)))
        t += TYPE_S * len(text) + PAUSE_S
        for line in out:
            events.append((t, "out", clip(line)))
            t += OUT_S
        t += PAUSE_S
    total = t + HOLD_S
    height = PAD * 2 + LINE_H * (len(events) + 1)
    rows = []
    for i, (start, cls, text) in enumerate(events):
        y = PAD + LINE_H * (i + 1)
        a = start / total
        rows.append(
            f'<text x="{PAD}" y="{y}" class="{cls}" opacity="0" xml:space="preserve">'
            f"{html.escape(text)}"
            f'<animate attributeName="opacity" dur="{total:.2f}s" repeatCount="indefinite"'
            f' calcMode="discrete" values="0;1;1" keyTimes="0;{a:.5f};1"/></text>'
        )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{height}"'
        f' viewBox="0 0 {WIDTH} {height}" role="img"'
        ' aria-label="A recorded agentqueue chaos run replayed offline">\n'
        "<style>text{font:13px ui-monospace,Menlo,Consolas,monospace;white-space:pre}"
        ".cmd{fill:#7ee787}.out{fill:#c9d1d9}</style>\n"
        f'<rect width="{WIDTH}" height="{height}" rx="8" fill="#0d1117"/>\n'
        + "\n".join(rows)
        + "\n</svg>\n"
    )


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", default="docs/demo.svg")
    args = ap.parse_args(argv)
    sessions = [(c, capture(c)) for c in COMMANDS]
    Path(ROOT / args.out).write_text(build(sessions))
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

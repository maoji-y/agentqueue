#!/usr/bin/env python3
"""Draw the crash and restart demo as a GIF from real command output.

It starts the fake provider in a temporary folder, SIGKILLs a worker right after it sends an
email, starts a second worker and prints the receiver's counters. Every line that is not a
command or a comment is output captured from that run. The script stops if the run does not
end with one redelivery and one effect.

Needs Pillow: uv pip install --python .venv/bin/python pillow
Usage: .venv/bin/python scripts/make_crash_gif.py [--out docs/demo-crash.gif]
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
WORK = "agentqueue work --db demo.sqlite --limits examples/limits.toml --until-empty"
STATS = "curl -s http://127.0.0.1:8000/stats"
SUBMIT = (
    "agentqueue submit --db demo.sqlite --kind send_email --key launch-mail \\\n"
    '  --payload \'{"topic": "launch", "to": "team@example.com",'
    ' "target": "http://127.0.0.1:8000/receive"}\''
)
# (comment, command). Crash point 9 is right after the send, before the entry is marked sent.
STEPS = [
    ("# one job: the model drafts an email, then agentqueue sends it", SUBMIT),
    (
        "# SIGKILL the worker right after the send, before it can record the send",
        f'AGENTQUEUE_CRASH_AT=9 {WORK}; echo "exit code $?"',
    ),
    ("# the receiver got the email once", STATS),
    ("# a second worker finds the entry still pending and sends it again", WORK),
    ("# same dedupe key, so the receiver drops the repeat. The model ran once.", STATS),
]
COLS, LINE_H, PAD, WIDTH = 104, 19, 14, 900
COLORS = {"cmd": (126, 231, 135), "out": (201, 209, 217), "note": (139, 148, 158)}
BACKGROUND = (13, 17, 23)


def font() -> ImageFont.FreeTypeFont:
    for name in ("DejaVuSansMono.ttf", "Menlo.ttc", "consola.ttf"):
        try:
            return ImageFont.truetype(name, 13)
        except OSError:
            continue
    return ImageFont.load_default(13)


def run(cmd: str, cwd: Path, env: dict[str, str]) -> list[str]:
    p = subprocess.run(
        ["bash", "-c", cmd], cwd=cwd, env=env, capture_output=True, text=True, timeout=60
    )
    # Drop bash's own job notice for the killed worker. "exit code 137" says the same.
    err = [ln for ln in p.stderr.splitlines() if " Killed " not in ln]
    return p.stdout.splitlines() + err


def record() -> list[tuple[str, list[str]]]:
    """Run every step and return (colour, lines) blocks in the order they appear."""
    env = {**os.environ, "PATH": f"{ROOT / '.venv' / 'bin'}{os.pathsep}{os.environ['PATH']}"}
    with tempfile.TemporaryDirectory(prefix="agentqueue-demo-") as tmp:
        cwd = Path(tmp)
        (cwd / "examples").mkdir()
        shutil.copy(ROOT / "examples" / "limits.toml", cwd / "examples")
        fake = subprocess.Popen(
            [sys.executable, "-m", "agentqueue.fakeprovider", "--port", "8000"],
            cwd=cwd,
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            banner = fake.stdout.readline().rstrip() if fake.stdout else ""
            if not banner.startswith("fake provider on"):
                raise SystemExit("the fake provider did not start. Is port 8000 free?")
            blocks = [
                ("cmd", ["$ python -m agentqueue.fakeprovider --port 8000 &"]),
                ("out", [banner]),
            ]
            outputs = []
            for note, cmd in STEPS:
                out = run(cmd, cwd, env)
                outputs.append(out)
                blocks.append(("note", [note]))
                blocks.append(("cmd", ["$ " + cmd.split("\n")[0], *cmd.split("\n")[1:]]))
                blocks.append(("out", out))
        finally:
            fake.terminate()
            fake.wait(timeout=10)
    stats = json.loads(outputs[-1][0])
    if outputs[1][-1] != "exit code 137" or (stats["redeliveries"], stats["effects"]) != (1, 1):
        raise SystemExit(f"the run did not show a crash and one dropped repeat: {outputs}")
    return blocks


def draw(blocks: list[tuple[str, list[str]]], out: Path) -> None:
    wrapped = [
        (
            kind,
            [w for ln in lines for w in textwrap.wrap(ln, COLS, subsequent_indent="  ") or [""]],
        )
        for kind, lines in blocks
    ]
    height = PAD * 2 + LINE_H * sum(len(lines) for _, lines in wrapped)
    mono = font()
    canvas = Image.new("RGB", (WIDTH, height), BACKGROUND)
    pen = ImageDraw.Draw(canvas)
    frames, times, y = [], [], PAD
    for kind, lines in wrapped:
        for line in lines:
            pen.text((PAD, y), line, font=mono, fill=COLORS[kind])
            y += LINE_H
        # A comment appears with its command, so no frame ends on a comment.
        if kind != "note" and lines:
            frames.append(canvas.copy())
            times.append(900 if kind == "cmd" else 1800)
    times[-1] = 6000
    palette = frames[-1].quantize(colors=48)
    small = [f.quantize(palette=palette, dither=Image.Dither.NONE) for f in frames]
    small[0].save(
        out, save_all=True, append_images=small[1:], duration=times, loop=0, optimize=True
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default=str(ROOT / "docs" / "demo-crash.gif"))
    out = Path(ap.parse_args(argv).out)
    draw(record(), out)
    print(f"wrote {out} ({out.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

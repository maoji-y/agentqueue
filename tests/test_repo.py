"""Repo quality bar: files, README order, writing rules, CI shape."""

import re
import struct
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

REQUIRED = [
    "LICENSE",
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    ".github/ISSUE_TEMPLATE/bug_report.md",
    ".github/ISSUE_TEMPLATE/feature_request.md",
    ".github/workflows/ci.yml",
    ".github/workflows/bench.yml",
    "docs/topics.txt",
    "docs/GITHUB_ABOUT.md",
    "docs/social-preview.png",
    "docs/results.md",
    "docs/DEMO.md",
    "docs/RELEASE_CHECK.md",
    "docs/WALKTHROUGH.md",
    "docs/INTERVIEW_QA.md",
    "docs/HUMAN_STEPS.md",
    "docs/DESIGN.md",
    "docs/RUNBOOK.md",
    "docs/writeup.md",
    "docs/quickstart.md",
    "SECURITY.md",
    "CITATION.cff",
    "mkdocs.yml",
    "docs/build/v1/BUILD_PROMPT.md",
    "docs/build/v1/DECISIONS.md",
    ".env.example",
    ".pre-commit-config.yaml",
]


@pytest.mark.parametrize("rel", REQUIRED)
def test_required_file_exists(rel):
    assert (ROOT / rel).is_file()


def test_license_is_mit():
    text = (ROOT / "LICENSE").read_text()
    assert text.startswith("MIT License") and "Copyright (c) 2026" in text


def test_readme_sections_in_order():
    text = (ROOT / "README.md").read_text()
    marks = [
        "**Status:**",
        "## The problem",
        "## Results with real models",
        "## SQLite and Postgres",
        "## Outside check",
        "## Before and after",
        "```mermaid",
        "## What the model checker found",
        "## Scripted benchmark (fake provider)",
        "## Run it in 10 minutes",
        "## Limits",
        "## How this was built",
        "## Part of the agent reliability stack",
    ]
    pos = [text.index(m) for m in marks]
    assert pos == sorted(pos)
    assert "actions/workflows/ci.yml/badge.svg" in text
    assert "sequenceDiagram" in text
    assert "docs/build/v1/BUILD_PROMPT.md" in text and "docs/build/v2/UPGRADE_PROMPT.md" in text
    assert "Checks only the owner can do" in text
    stack = text.split("## Part of the agent reliability stack")[1]
    assert "## " not in stack, "the stack section ends the README"
    for repo in ("toolshape", "gatedmind", "tracefault", "calibra-eval"):
        assert f"github.com/shreyas-tech7/{repo})" in stack


def test_readme_is_short_and_leads_with_real_numbers():
    text = (ROOT / "README.md").read_text()
    assert len(text.splitlines()) <= 250
    real = text.index("## Results with real models")
    scripted = text.index("## Scripted benchmark (fake provider)")
    assert real < scripted
    assert "docs/demo.svg" in text.split("## The problem")[0]


def prose_files():
    files = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]
    files += [
        ROOT / "CONTRIBUTING.md",
        ROOT / "CHANGELOG.md",
    ]
    return files


@pytest.mark.parametrize("path", prose_files(), ids=lambda p: p.name)
def test_writing_rules(path):
    text = re.sub(r"```.*?```", "", path.read_text(), flags=re.S)
    text = re.sub(r"`[^`]*`", "", text)
    assert "—" not in text and "–" not in text, "no em or en dashes"
    for phrase in ("it is important to note", "testament", "pivotal", "seamless", "delve"):
        assert phrase not in text.lower()
    prose = [ln for ln in text.splitlines() if ln and not ln.startswith(("|", "<", "    "))]
    assert not [ln for ln in prose if ";" in ln], "no semicolons in prose"


def test_social_preview_size():
    head = (ROOT / "docs/social-preview.png").read_bytes()[:24]
    assert head[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack(">II", head[16:24]) == (1280, 640)


def test_topics_are_valid():
    topics = (ROOT / "docs/topics.txt").read_text().split()
    assert 5 <= len(topics) <= 20
    assert all(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,24}", t) for t in topics)


def test_ci_shape():
    ci = (ROOT / ".github/workflows/ci.yml").read_text()
    for needle in (
        "workflow_dispatch",
        "pull_request",
        "cancel-in-progress: true",
        '"3.11"',
        "./init.sh",
        "timeout-minutes: 5",
    ):
        assert needle in ci
    assert "workflow_dispatch" in (ROOT / ".github/workflows/bench.yml").read_text()


def test_every_action_is_pinned_to_a_commit_sha():
    for wf in sorted((ROOT / ".github/workflows").glob("*.yml")):
        for line in wf.read_text().splitlines():
            m = re.search(r"uses:\s*(\S+)", line)
            if m and not m.group(1).startswith("./"):
                assert re.search(r"@[0-9a-f]{40}$", m.group(1)), f"{wf.name}: {line.strip()}"


def test_study_later_kit():
    qa = (ROOT / "docs/INTERVIEW_QA.md").read_text()
    assert len(re.findall(r"^\*\*\d+\.", qa, re.M)) >= 15
    for point in (
        "exactly once",
        "same transaction",
        "token bucket",
        "deterministic",
        "circuit breaker",
    ):
        assert point in qa
    walk = (ROOT / "docs/WALKTHROUGH.md").read_text()
    for f in sorted((ROOT / "src/agentqueue").glob("*.py")):
        assert f.name in walk, f.name


def test_release_docs():
    human = (ROOT / "docs/HUMAN_STEPS.md").read_text()
    for needle in (
        "git tag -a v0.2.0",
        "PUBLISH_PYPI",
        "trusted publisher",
        "social-preview",
        "free provider",
    ):
        assert needle in human
    assert re.search(r"[0-9a-f]{40}", (ROOT / "CHANGELOG.md").read_text())
    assert re.search(r"[0-9a-f]{40}", human)


def test_version_matches_between_package_and_pyproject():
    import tomllib

    import agentqueue

    meta = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert meta["project"]["version"] == agentqueue.__version__ == "0.2.0"


def test_demo_svg_is_a_valid_animation_of_real_output():
    import xml.dom.minidom

    svg = (ROOT / "docs/demo.svg").read_text()
    xml.dom.minidom.parseString(svg)  # noqa: S318 - our own generated file
    assert "<animate" in svg
    assert "agentqueue record replay" in svg and "result_mismatches" in svg
    assert "scripts/check_history.py" in svg


def test_cli_version_flag(capsys):
    import pytest as _pytest

    from agentqueue import __version__, cli

    with _pytest.raises(SystemExit) as e:
        cli.main(["--version"])
    assert e.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_cowork_prompt_starts_with_the_required_sentence():
    text = (ROOT / "docs/handoff/COWORK_PROMPT.md").read_text()
    assert text.startswith("Read AGENTS.md in the project root before you do anything.")

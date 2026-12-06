#!/usr/bin/env python3
"""Measure the engineering numbers and write results/quality.json.

The README reads this file, so nobody types a coverage or mutation figure by hand.

  tests       `pytest --collect-only` count, and the pass state of a full run
  coverage    line coverage of src/ from `pytest --cov`
  mutation    killed and survived mutants from the last `mutmut run` (run it first)
  mypy        `mypy` with strict mode from pyproject.toml
  ruff        `ruff check` and `ruff format --check`

The v0.1 column is the baseline measured before the v0.2.0 work. It is recorded in
docs/build/v2/BASELINE.md and copied here once.

Usage: quality_numbers.py [--skip-mutation-check]
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "results" / "quality.json"
PY = str(ROOT / ".venv" / "bin" / "python")
BIN = ROOT / ".venv" / "bin"

V0_1 = {
    "version": "0.1.0-rc1",
    "tests": 165,
    "coverage_percent": 90,
    "mypy_strict_errors": 115,
    "property_tests": 0,
    "mutation_score_percent": None,
    "supply_chain_checks": 0,
    "bench_completion": "100%, 100%, 99.7%",
    "killtest_kills": 499,
    "source": "docs/build/v2/BASELINE.md",
}


def run(cmd: list[str], timeout: int = 900) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=timeout)  # noqa: S603


def tests_and_coverage() -> dict[str, object]:
    cov_json = ROOT / ".coverage.json"
    p = run(
        [
            PY,
            "-m",
            "pytest",
            "--cov",
            f"--cov-report=json:{cov_json}",
            "-q",
            "-p",
            "no:cacheprovider",
        ]
    )
    cov = json.loads(cov_json.read_text())["totals"]
    cov_json.unlink()
    counted = run([PY, "-m", "pytest", "-o", "addopts=", "--collect-only", "-q"]).stdout
    m = re.search(r"(\d+) tests? collected", counted)
    return {
        "tests": int(m.group(1)) if m else None,
        "tests_ok": p.returncode == 0,
        "coverage_percent": round(cov["percent_covered"], 1),
        "statements": cov["num_statements"],
        "missed": cov["missing_lines"],
    }


def mutation() -> dict[str, object]:
    p = run([str(BIN / "mutmut"), "results", "--all", "true"])
    states = re.findall(
        r":\s+(killed|survived|timeout|suspicious|no tests|skipped)\s*$", p.stdout, re.M
    )
    n = {s: states.count(s) for s in set(states)}
    killed = n.get("killed", 0) + n.get("timeout", 0)
    survived = n.get("survived", 0) + n.get("suspicious", 0)
    total = killed + survived
    return {
        "killed": killed,
        "survived": survived,
        "total": total,
        "score_percent": round(100 * killed / total, 1) if total else None,
        "targets": ["src/agentqueue/store.py", "src/agentqueue/outbox.py"],
        "tool": "mutmut 3",
    }


def static_checks() -> dict[str, object]:
    mypy = run([str(BIN / "mypy")])
    errors = re.search(r"Found (\d+) errors?", mypy.stdout)
    return {
        "mypy_strict_errors": int(errors.group(1)) if errors else 0,
        "mypy_ok": mypy.returncode == 0,
        "ruff_check_ok": run([str(BIN / "ruff"), "check", "src", "tests", "scripts"]).returncode
        == 0,
        "ruff_format_ok": run(
            [str(BIN / "ruff"), "format", "--check", "src", "tests", "scripts"]
        ).returncode
        == 0,
    }


def supply_chain() -> list[str]:
    checks = {
        "CodeQL": ".github/workflows/codeql.yml",
        "OpenSSF Scorecard": ".github/workflows/scorecard.yml",
        "Dependabot": ".github/dependabot.yml",
        "release workflow": ".github/workflows/release.yml",
        "quality workflow (mypy, ruff S, pip-audit, actionlint, zizmor, gitleaks)": ".github/workflows/quality.yml",
    }
    return [name for name, path in checks.items() if (ROOT / path).exists()]


def property_tests() -> int:
    n = 0
    for f in ("tests/test_properties.py", "tests/test_stateful.py"):
        n += len(
            re.findall(r"^@given|^class \w+\(RuleBasedStateMachine\)", (ROOT / f).read_text(), re.M)
        )
    return n


def main() -> int:
    from agentqueue import __version__

    out = {
        "v0_1": V0_1,
        "v0_2": {
            "version": __version__,
            **tests_and_coverage(),
            **static_checks(),
            "property_tests": property_tests(),
            "supply_chain": supply_chain(),
            "mutation": mutation(),
        },
    }
    OUT.write_text(json.dumps(out, indent=2, sort_keys=True) + "\n")
    print(json.dumps(out["v0_2"], indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

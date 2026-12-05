"""The write-up stays inside its word budget and its numbers match the result files it links."""

import json
import re
from pathlib import Path

from agentqueue import record_report as rr

ROOT = Path(__file__).resolve().parents[1]
TEXT = (ROOT / "docs/writeup.md").read_text()
BLOB = "https://github.com/shreyas-tech7/agentqueue/"
RUN = "main-3"  # the recorded run the write-up is about


def test_it_has_the_title():
    assert TEXT.startswith("# What exactly-once means for LLM jobs, measured\n")


def test_word_count_in_range():
    words = len(re.sub(r"\(https?://[^)]*\)", "", TEXT).split())
    assert 800 <= words <= 1500, words


def test_github_links_point_at_files_that_exist():
    links = re.findall(re.escape(BLOB) + r"(?:blob|tree)/main/([^)#\s]+)", TEXT)
    assert len(links) >= 8
    for rel in links:
        assert (ROOT / rel).exists(), rel


def linked(needle: str) -> None:
    assert needle in TEXT, needle
    i = TEXT.index(needle)
    assert "](" + BLOB in TEXT[max(0, i - 80) : i + 220], needle


def test_the_chaos_numbers_match_the_raw_logs():
    t = rr.system_totals(rr.load(RUN))
    aq, pg, nv, hu = t["agentqueue"], t["agentqueue-pg"], t["naive"], t["huey"]
    for s in (aq, pg):
        assert s["duplicate_effects"] == 0 and s["missing_effects"] == 0
    linked(f"0 duplicate effects and 0 missing effects in {aq['jobs']:,} jobs")
    linked(f"{aq['kills']} kills on SQLite and {pg['kills']} on PostgreSQL")
    linked(f"{nv['duplicate_effects']} duplicate emails")
    linked(f"{nv['repeated_calls']} repeated model calls")
    linked(f"{hu['missing_effects']} of its {hu['jobs']:,} jobs")


def test_the_model_checker_numbers_match_its_results():
    data = json.loads((ROOT / "results/model.json").read_text())
    by_name = {c["name"]: c for c in data["configs"]}
    linked(f"{by_name['as built']['states']:,} states")
    assert "TLC" in TEXT and "never been run" in TEXT


def test_the_engineering_numbers_match_the_quality_file():
    q = json.loads((ROOT / "results/quality.json").read_text())["v0_2"]
    linked(f"{q['tests']} tests")
    linked(f"{q['coverage_percent']} percent line coverage")
    m = q["mutation"]
    linked(f"{m['killed']} of {m['total']} mutants")

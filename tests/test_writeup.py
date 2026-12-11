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
    """The needle is the text of a link, and that link points into `results/`."""
    pattern = (
        r"\[[^\]]*"
        + re.escape(needle)
        + r"[^\]]*\]\("
        + re.escape(BLOB)
        + r"(?:blob|tree)/main/results/"
    )
    assert re.search(pattern, TEXT), needle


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


def test_repeats_p_values_and_latencies_link_to_the_summary_file():
    path = ROOT / "results/record" / RUN / "summary.json"
    s = json.loads(path.read_text())
    assert s == json.loads(json.dumps(rr.summary(rr.load(RUN))))
    aq, pg = s["systems"]["agentqueue"], s["systems"]["agentqueue-pg"]
    linked(f"{aq['repeated_calls']} times on SQLite and {pg['repeated_calls']} times on PostgreSQL")
    by = {(p["other"], p["metric"]): p for p in s["paired"]}
    linked(f"p = {by['naive', 'duplicate_effects']['p']:.3f}")
    linked(f"p = {by['huey', 'missing_effects']['p']:.3f}")
    lat = s["effect_step_p50_ms"]
    assert 0.5 <= lat["PostgreSQL"] < 2 and 0.05 <= lat["SQLite"] < 0.2, lat
    linked("about a millisecond against a tenth of one at the median")


def test_the_requeue_storm_number_comes_from_its_log():
    log = rr.read_log(ROOT / "results/record/main-2/agentqueue/llama3_2_1b/seed1", "history")
    waits = sum(1 for e in log if e.get("data", {}).get("ev") == "rate_wait")
    assert waits > 20_000
    linked("tens of thousands of times in a run")


def test_the_model_checker_numbers_match_its_results():
    data = json.loads((ROOT / "results/model.json").read_text())
    by_name = {c["name"]: c for c in data["configs"]}
    linked(f"{by_name['as built']['states']:,} states")
    assert len(by_name["no dedupe"]["trace"]) == 8
    assert len(by_name["no atomic outbox"]["trace"]) == 4
    linked("eight steps")
    linked("four steps")
    assert "TLC" in TEXT and "`NoDoubleEffect`" in TEXT


def test_the_engineering_numbers_match_the_quality_file():
    q = json.loads((ROOT / "results/quality.json").read_text())["v0_2"]
    linked(f"{q['tests']} tests")
    linked(f"{q['coverage_percent']} percent line coverage")
    m = q["mutation"]
    linked(f"{m['killed']} of {m['total']} mutants")

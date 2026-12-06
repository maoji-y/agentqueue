"""The README and the results page come from the result files, and the numbers match."""

import json
import re
from pathlib import Path

from agentqueue import report

ROOT = Path(__file__).resolve().parents[1]


def test_generated_files_are_up_to_date():
    """Broken case: someone edits a number in the README by hand."""
    assert report.main(check=True) == 0


def test_check_catches_a_hand_edit(tmp_path, monkeypatch):
    fake_root = tmp_path
    (fake_root / "docs").mkdir()
    (fake_root / "README.md").write_text(report.render_readme().replace("Completion rate", "Done"))
    (fake_root / "docs" / "results.md").write_text(report.render_results_page())
    monkeypatch.setattr(report, "ROOT", fake_root)
    assert report.main(check=True) == 1


def test_table_numbers_match_results():
    bench = json.loads((ROOT / "results" / "bench.json").read_text())
    readme = (ROOT / "README.md").read_text()
    for lv in ("low", "medium", "high"):
        s = bench["summary"][lv]
        row = next(ln for ln in readme.splitlines() if ln.startswith(f"| {lv} |"))
        cells = [c.strip() for c in row.strip("|").split("|")]
        rate = float(re.match(r"([\d.]+)%", cells[1]).group(1))
        assert abs(rate - 100 * s["completion_rate"]["mean"]) < 0.051
        wasted = float(cells[2].split()[0])
        assert abs(wasted - s["wasted_calls"]["mean"]) < 0.051
        assert cells[7] == str(s["limit_violations"])


def test_readme_states_seeds_and_fault_rates():
    readme = (ROOT / "README.md").read_text()
    bench = json.loads((ROOT / "results" / "bench.json").read_text())
    assert "Seeds: " + ", ".join(str(s) for s in bench["meta"]["seeds"]) in readme
    assert "| Level | 429 | 500 | Timeout | Slow | Dropped | Worker SIGKILL |" in readme
    assert "fake provider" in readme


def test_the_before_and_after_table_has_the_headline_numbers():
    """S03 asks for them next to the engineering rows, each read from a result file."""
    from agentqueue import record_report, report

    rows = {r[0]: r[1:] for r in report.quality_rows()}
    real = record_report.load()
    totals = record_report.system_totals(real)["agentqueue"]
    label = f"Real models, run `{real['run_id']}`: duplicate and missing effects"
    assert rows[label] == [
        "no real model was run",
        f"{totals['duplicate_effects']} and {totals['missing_effects']} in {totals['jobs']:,} jobs",
    ]
    kill = json.loads(report.KILL.read_text())
    assert rows["Scripted: worker SIGKILLs in the 200-run kill test"] == ["499", str(kill["kills"])]
    bench = json.loads(report.BENCH.read_text())["summary"]
    now = rows["Scripted: completion at low, medium and high faults"]
    assert now[0] == "100%, 100%, 99.7%"
    # One decimal, and a whole number is shown without ".0".
    assert now[1] == ", ".join(
        f"{round(bench[lv]['completion_rate']['mean'] * 100, 1):g}%"
        for lv in ("low", "medium", "high")
    )


def test_the_real_run_carries_its_date_and_lane():
    from agentqueue import record_report

    real = record_report.load()
    text = record_report.render_meta(real)
    assert "real-model lane, 2026-12-05" in text

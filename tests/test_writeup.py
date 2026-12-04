"""The write-up stays inside its word budget and its numbers link to result files."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEXT = (ROOT / "docs/writeup.md").read_text()
BLOB = "https://github.com/shreyas-tech7/agentqueue/"


def test_word_count_in_range():
    words = len(re.sub(r"\(https?://[^)]*\)", "", TEXT).split())
    assert 800 <= words <= 1500, words


def test_github_links_point_at_files_that_exist():
    links = re.findall(re.escape(BLOB) + r"(?:blob|tree)/main/([^)#\s]+)", TEXT)
    assert len(links) >= 8
    for rel in links:
        assert (ROOT / rel).exists(), rel


def test_headline_numbers_are_linked_to_results():
    for needle in (
        "0 duplicate effects and 0 missing effects",
        "5 duplicate effects",
        "69 repeated model calls",
    ):
        assert needle in TEXT
        idx = TEXT.index(needle)
        assert "](" + BLOB in TEXT[max(0, idx - 80) : idx + 200]

"""History economy is guidance and measurement, never a quality/coverage waiver."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from pipeline.addon.guide_v2 import validate_guide
from pipeline.research.guide_history_style import (
    HISTORY_CONCISION_POLICY,
    history_length_report,
    history_revision_guidance,
)

FIXTURE = Path(__file__).parent / "fixtures/guide_v2/zones/zone-greenwood.json"


def page_with(chapters):
    page = json.loads(FIXTURE.read_bytes())
    page["history_sections"] = [
        {"id": key, "heading": heading, "body": {"text": text, "segments": []}}
        for key, heading, text in chapters
    ]
    return page


def test_counts_body_once_without_heading_links_cards_or_other_sections():
    page = page_with([("origins", "One useful account", "Élan’s king‑sized orchard.\n\nA return to work.")])
    body = page["history_sections"][0]["body"]
    body["segments"] = [{"text": body["text"], "reference_id": page["references"][0]["id"]}]
    page["references"][0]["wiki_url"] = "https://warcraft.wiki.gg/wiki/Words_in_a_destination_are_not_body_words"
    page["at_a_glance"]["text"] = "Other prose should not change History metrics."
    page["at_a_glance"]["segments"] = []
    report = history_length_report(page)
    assert report["body_words"] == 7
    assert report["heading_words"] == 3
    assert report["paragraphs"] == 2
    assert report["chapters"][0]["body_words"] == 7
    assert report["scope"] == "history_body_text_only"


def test_unicode_accents_apostrophes_and_hyphens_are_counted_consistently():
    composed = page_with([("origins", "Origins", "Élan's orchard isn't short-lived.")])
    decomposed = page_with([("origins", "Origins", "E\u0301lan's orchard isn’t short‑lived.")])
    assert history_length_report(composed)["body_words"] == 4
    assert history_length_report(decomposed)["body_words"] == 4
    assert decomposed["history_sections"][0]["body"]["text"].startswith("E\u0301")


def test_comparison_follows_chapter_identity_and_exposes_removed_and_new_material():
    baseline = page_with([
        ("old-place", "Before", "one two three four five six seven eight"),
        ("change", "A change", "one two three four"),
        ("later", "Later", "one two"),
    ])
    current = page_with([
        ("change", "Changed", "one two"),
        ("old-place", "Earlier", "one two three four"),
        ("new-concern", "New concern", "one two three"),
    ])
    report = history_length_report(current, baseline)
    assert report["body_words"] == 9 and report["baseline_body_words"] == 14
    assert report["ratio_to_baseline"] == 0.6429
    rows = {row["chapter_id"]: row for row in report["chapters"]}
    assert rows["change"]["baseline_body_words"] == 4
    assert rows["old-place"]["baseline_body_words"] == 8
    assert rows["change"]["ratio_to_baseline"] == rows["old-place"]["ratio_to_baseline"] == 0.5
    assert rows["new-concern"]["ratio_to_baseline"] is None
    assert report["new_chapter_ids"] == ["new-concern"]
    assert [row["chapter_id"] for row in report["removed_baseline_chapters"]] == ["later"]


def test_revision_guidance_uses_actual_variable_chapter_lengths_not_a_fixed_count():
    page = page_with([
        ("origins", "Origins", " ".join(["word"] * 100)),
        ("change", "Change", " ".join(["word"] * 20)),
        ("closing", "Closing", "One"),
    ])
    guidance = history_revision_guidance(page)
    assert guidance["scope"] == "history_only"
    assert guidance["target_ratio"] == 0.5
    assert guidance["soft_ratio_range"] == {"lower": 0.4, "upper": 0.6}
    assert guidance["baseline_body_words"] == 121
    rows = {row["chapter_id"]: row for row in guidance["chapters"]}
    assert rows["origins"]["target_body_words"] == 50
    assert rows["origins"]["soft_body_word_range"] == {"lower": 40, "upper": 60}
    assert rows["change"]["target_body_words"] == 10
    assert rows["closing"]["target_body_words"] == 1
    assert "not acceptance limits" in guidance["instruction"]
    assert "Do not change other page sections" in guidance["instruction"]


def test_inputs_and_separately_returned_assignments_are_not_mutated():
    page = page_with([("origins", "Origins", "A simple cause and consequence.")])
    before = copy.deepcopy(page)
    typed = validate_guide(page)
    typed_before = typed.model_dump(mode="json")
    first = history_revision_guidance(typed)
    first["chapters"][0]["target_body_words"] = 9000
    first["soft_ratio_range"]["lower"] = 0.99
    second = history_revision_guidance(typed)
    history_length_report(page, page)
    assert second["chapters"][0]["target_body_words"] != 9000
    assert second["soft_ratio_range"]["lower"] == 0.4
    assert page == before and typed.model_dump(mode="json") == typed_before


def test_measurements_do_not_enforce_a_cap_or_create_a_quality_verdict():
    long_page = page_with([("origins", "Origins", " ".join(["word"] * 1000))])
    short_page = page_with([("origins", "Origins", " ".join(["word"] * 500))])
    report = history_length_report(short_page, long_page)
    assert report["body_words"] == 500 and report["ratio_to_baseline"] == 0.5
    assert not any(key in report for key in ("passed", "approved", "complete", "verdict"))
    assert "length does not establish" in report["interpretation"]
    assert "not a cap" in HISTORY_CONCISION_POLICY
    assert "never truncate" in HISTORY_CONCISION_POLICY


def test_zero_count_is_descriptive_and_does_not_divide_by_zero():
    punctuation = page_with([("origins", "Origins", "…")])
    report = history_length_report(punctuation, punctuation)
    assert report["body_words"] == 0 and report["ratio_to_baseline"] is None
    assert report["chapters"][0]["ratio_to_baseline"] is None
    assert history_revision_guidance(punctuation)["target_body_words"] == 0


def test_baseline_requires_the_same_actual_page_identity():
    page = page_with([("origins", "Origins", "A clear explanation.")])
    other = copy.deepcopy(page)
    other["zone_id"] = "zone-another-region"
    with pytest.raises(ValueError, match="same guide identity"):
        history_length_report(page, other)

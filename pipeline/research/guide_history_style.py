"""History-only editorial guidance and descriptive length measurements.

These values neither change a page nor decide whether it is accurate, complete
or safe. Research inventories, card coverage and source proof stay independent.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from pipeline.addon.guide_v2 import GuideInput, GuidePage, validate_guide
from pipeline.contracts.guide_v2 import ZoneGuideV2

HISTORY_CONCISION_POLICY = """Write History as the shortest sufficient connected account of this place's
defining story. Select the important cause, development and meaningful consequence;
do not expand every researched fact, plan detail or linkable name into prose.
Allocate attention by how much a development changed this place and explains
its character. Give the principal turning point its own clear emphasis; do not
bury it in a secondary biography or devote more space to a minor procedure.
Remove optional names, minor subplots, unnecessary route details, incidental
quantities, repeated summaries and decorative transitions before squeezing the
remaining explanation. Retain important journeys or scale when they explain
the main account. A name
that does not help the main account can disappear instead of needing a biography.
Keep accurate but unnecessary lore distinctions and witness attribution in
research instead of introducing a detour and a disclaimer. If the distinction
is necessary to prevent a false implication in retained text, preserve it.
Keep the concise first introductions and causal bridges the account actually
needs. A newcomer must understand each History without reading its summary,
cards or wiki links. Important cultural, ecological, industrial and personal
accounts remain eligible; concision is not a warfare template.
Write connected paragraphs with the measured drama of a knowledgeable in-world
storyteller. Make the supported stakes and consequences clear; do not replace
an interesting chronological narrative with clipped statements or extra adjectives.
For fresh writing, roughly 60–110 words per chapter is a soft starting point,
not a cap, minimum or chapter-count rule. Let the central explanation determine
the space it needs. When revision guidance supplies chapter-specific half-length
aims, use those instead of forcing all chapters into that fresh-writing range.
Length alone never establishes quality: preserve source-backed essential meaning,
uncertainty, attribution and local spoiler safety. Do not claim a shorter text
is complete because it meets a count, or remove an indispensable explanation
to hit a number. This policy applies only to History prose: never truncate the
research inventory, required cast, cards, navigation or other page sections.
"""

_WORDS = re.compile(r"[^\W_]+(?:['’\-‐‑][^\W_]+)*", re.UNICODE)


def _word_count(text: str) -> int:
    # Normalize only for counting, so composed/decomposed accents count alike.
    return len(_WORDS.findall(unicodedata.normalize("NFC", text)))


def _page_id(page: GuidePage) -> str:
    return page.zone_id if isinstance(page, ZoneGuideV2) else page.instance_id


def _chapter_metrics(page: GuidePage) -> list[dict[str, Any]]:
    return [
        {
            "chapter_id": chapter.id,
            "heading": chapter.heading,
            "body_words": _word_count(chapter.body.text),
            "heading_words": _word_count(chapter.heading),
            "paragraphs": len([
                paragraph for paragraph in re.split(r"\n\s*\n", chapter.body.text)
                if paragraph.strip()
            ]),
        }
        for chapter in page.history_sections
    ]


def _ratio(current: int, baseline: int) -> float | None:
    return round(current / baseline, 4) if baseline else None


def history_length_report(page: GuideInput, baseline: GuideInput | None = None) -> dict[str, Any]:
    """Measure visible History body text, with optional same-page comparison.

    Headings are counted separately. Linked segments are not added again, and
    reference URLs, cards and other page sections never enter the body totals.
    Chapter comparisons follow stable IDs even when chapter order changes.
    """
    parsed = validate_guide(page)
    chapters = _chapter_metrics(parsed)
    report: dict[str, Any] = {
        "schema_version": "history_length_report.v1",
        "scope": "history_body_text_only",
        "page_id": _page_id(parsed),
        "body_words": sum(chapter["body_words"] for chapter in chapters),
        "heading_words": sum(chapter["heading_words"] for chapter in chapters),
        "paragraphs": sum(chapter["paragraphs"] for chapter in chapters),
        "chapters": chapters,
        "interpretation": "Descriptive measurements only; length does not establish factual, spoiler or story quality.",
    }
    if baseline is None:
        return report
    prior = validate_guide(baseline)
    if _page_id(prior) != report["page_id"]:
        raise ValueError("History comparison requires the same guide identity")
    prior_chapters = _chapter_metrics(prior)
    prior_by_id = {chapter["chapter_id"]: chapter for chapter in prior_chapters}
    prior_words = sum(chapter["body_words"] for chapter in prior_chapters)
    report.update(baseline_body_words=prior_words,
                  ratio_to_baseline=_ratio(report["body_words"], prior_words))
    for chapter in chapters:
        earlier = prior_by_id.get(chapter["chapter_id"])
        chapter["baseline_body_words"] = earlier["body_words"] if earlier else None
        chapter["ratio_to_baseline"] = _ratio(chapter["body_words"], earlier["body_words"]) if earlier else None
    current_ids = {chapter["chapter_id"] for chapter in chapters}
    report["removed_baseline_chapters"] = [chapter for chapter in prior_chapters if chapter["chapter_id"] not in current_ids]
    report["new_chapter_ids"] = [chapter["chapter_id"] for chapter in chapters if chapter["chapter_id"] not in prior_by_id]
    return report


def _soft_aims(words: int) -> dict[str, Any]:
    def approximate(ratio: float) -> int:
        return max(1, round(words * ratio)) if words else 0

    return {
        "baseline_body_words": words,
        "target_body_words": approximate(0.5),
        "soft_body_word_range": {"lower": approximate(0.4), "upper": approximate(0.6)},
    }


def history_revision_guidance(prior_page: GuideInput) -> dict[str, Any]:
    """Create a private, nonbinding half-length assignment from an actual page.

    Each call returns independent values. It grants no permission to change
    other fields, remove chapters, discard essential meanings or skip review.
    """
    report = history_length_report(prior_page)
    return {
        "schema_version": "history_revision_guidance.v1",
        "scope": "history_only",
        "page_id": report["page_id"],
        "target_ratio": 0.5,
        "soft_ratio_range": {"lower": 0.4, "upper": 0.6},
        **_soft_aims(report["body_words"]),
        "chapters": [{"chapter_id": chapter["chapter_id"], **_soft_aims(chapter["body_words"])}
                     for chapter in report["chapters"]],
        "instruction": (
            "Aim for about half of each existing History chapter, not merely half of the total. "
            "These are soft comparison aims, not acceptance limits or permission to delete chapters. "
            "Keep essential causal meaning, needed introductions, source qualifications and local spoiler safety; "
            "remove optional material and repetition first. Do not change other page sections. "
            "A ratio never grants factual, completeness or quality approval."
        ),
    }

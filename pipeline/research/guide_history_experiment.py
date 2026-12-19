"""Backward-compatible assignments for the saved History voice experiments.

The assignment keeps the supplied manuscript's current overall length. It is
editorial guidance, never factual authority, a chapter template or acceptance.
The approved voice is now the normal guide default. The legacy profile/schema
remain usable for separately labelled diagnostic runs and their editing scope.
"""

from __future__ import annotations

from typing import Any

from pipeline.addon.guide_v2 import GuideInput
from pipeline.research.guide_editorial_policy import HISTORY_CLARITY_POLICY, IN_WORLD_VOICE_POLICY
from pipeline.research.guide_history_style import history_length_report

EXPERIMENTAL_HISTORY_PROFILE = "in_world_flow_v1"

# Preserve these import names for the old task-local diagnostic runners.
EXPERIMENTAL_HISTORY_VOICE = IN_WORLD_VOICE_POLICY


def history_experiment_guidance(
    current_page: GuideInput, *, profile: str = EXPERIMENTAL_HISTORY_PROFILE,
) -> dict[str, Any]:
    """Create a legacy diagnostic assignment from the actual current body length.

    This supplies only a total: fresh planning remains free to choose meaningful
    chapter divisions. The caller controls its authenticated editing scope.
    """
    if profile != EXPERIMENTAL_HISTORY_PROFILE:
        raise ValueError(f"Unknown experimental History profile: {profile}")
    report = history_length_report(current_page)
    words = report["body_words"]
    return {
        "schema_version": "history_experiment_guidance.v1",
        "profile": profile,
        "temporary_experiment": True,
        "factual_authority": False,
        "page_id": report["page_id"],
        "length_reference": "supplied_current_manuscript_history_body",
        "baseline_body_words": words,
        "target_body_words": words,
        "target_ratio": 1.0,
        "soft_body_word_range": {
            "lower": round(words * 0.9),
            "upper": round(words * 1.1),
        },
        "instruction": (
            "Keep History approximately its supplied current overall length; "
            "do not halve it again. This is a soft orientation, not a cap, "
            "minimum, acceptance threshold or chapter-count requirement. "
            "Spend words on needed explanations and remove optional repetition "
            "before compressing the remaining prose. This assignment supplies "
            "no authority to change other sections or the authorized editing scope."
        ),
        "clarity_instruction": HISTORY_CLARITY_POLICY,
        "voice_instruction": EXPERIMENTAL_HISTORY_VOICE,
    }

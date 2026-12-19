"""The temporary voice assignment preserves length without prescribing chapters."""

import copy
import json
from pathlib import Path

import pytest

from pipeline.research.guide_history_experiment import history_experiment_guidance

FIXTURE = Path(__file__).parent / "fixtures/guide_v2/zones/zone-greenwood.json"


def test_current_length_is_not_halved_and_chapter_layout_is_not_prescribed():
    page = json.loads(FIXTURE.read_bytes())
    page["history_sections"] = [
        {"id": "origin", "heading": "Origins", "body": {"text": "word " * 80, "segments": []}},
        {"id": "change", "heading": "A change", "body": {"text": "word " * 20, "segments": []}},
    ]
    before = copy.deepcopy(page)
    result = history_experiment_guidance(page)
    assert result["baseline_body_words"] == result["target_body_words"] == 100
    assert result["target_ratio"] == 1.0
    assert result["soft_body_word_range"] == {"lower": 90, "upper": 110}
    assert result["page_id"] == page["zone_id"]
    assert result["factual_authority"] is False
    assert result["temporary_experiment"] is True
    assert "chapters" not in result
    assert page == before
    result["soft_body_word_range"]["lower"] = 1
    assert history_experiment_guidance(page)["soft_body_word_range"]["lower"] == 90


def test_unknown_profile_cannot_silently_select_the_experimental_voice():
    with pytest.raises(ValueError, match="Unknown experimental History profile"):
        history_experiment_guidance({}, profile="unrecognized")

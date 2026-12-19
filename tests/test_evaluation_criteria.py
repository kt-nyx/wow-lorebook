"""Check the proposed anchors and role boundary without wiring live packets."""

from __future__ import annotations

import pytest

from pipeline.evaluation.criteria import CRITERION_DEFINITIONS, definitions_for_role
from pipeline.evaluation.rubric import READER_DIMENSIONS, SOURCE_DIMENSIONS


def test_definitions_cover_existing_criteria_with_evidence_anchors():
    assert set(CRITERION_DEFINITIONS) == set(READER_DIMENSIONS + SOURCE_DIMENSIONS)
    for anchors in CRITERION_DEFINITIONS.values():
        assert set(anchors) == {"meaning", "pass", "fail", "not_evaluable"}
        assert all(isinstance(value, str) and value.strip() for value in anchors.values())


def test_role_filtering_does_not_supply_source_criteria_to_newcomer():
    reader = definitions_for_role("newcomer")
    source = definitions_for_role("source_assessor")
    assert tuple(reader) == READER_DIMENSIONS
    assert tuple(source) == SOURCE_DIMENSIONS
    assert not reader.keys() & source.keys()
    reader["introductions"]["pass"] = "An accidental caller edit."
    assert definitions_for_role("newcomer")["introductions"]["pass"] != reader["introductions"]["pass"]


@pytest.mark.parametrize("role", ["source_intent", "pairwise", "", "unknown"])
def test_roles_without_these_criteria_cannot_get_a_fallback_packet(role):
    with pytest.raises(ValueError, match="newcomer or source_assessor"):
        definitions_for_role(role)


def test_introduction_anchor_requires_understanding_harm_not_extra_taxonomy():
    anchors = CRITERION_DEFINITIONS["introductions"]
    assert "identity, role or relationship" in anchors["meaning"]
    assert "no mandatory taxonomy" in anchors["pass"]
    assert "actual understanding harm" in anchors["fail"]


def test_temporal_and_spatial_boundaries_remain_separate():
    timing = CRITERION_DEFINITIONS["local_timing"]
    assert "temporal conflict" in timing["fail"]
    assert "spatial factual error alone is not" in timing["fail"]
    assert "No cross-zone" in timing["fail"]
    assert "opening" in timing["not_evaluable"] and "missing" in timing["not_evaluable"]
    assert "source-certified timing proof" in CRITERION_DEFINITIONS["disclosure_surface"]["pass"]


def test_ongoing_practice_and_honest_uncertainty_do_not_impose_event_quota():
    causal = CRITERION_DEFINITIONS["causal_story"]
    assert "ongoing conditions and cultural practices" in causal["meaning"]
    assert "honestly unknown cause" in causal["pass"]
    assert "unseen event" in causal["fail"]
    for criterion in ("section_purposes", "major_story_focus"):
        assert "limited excerpt" in CRITERION_DEFINITIONS[criterion]["not_evaluable"]
    assert "ongoing condition or cultural practice" in CRITERION_DEFINITIONS["important_coverage"]["fail"]


def test_accuracy_and_important_coverage_have_different_positive_obligations():
    factual = CRITERION_DEFINITIONS["factual_support"]
    coverage = CRITERION_DEFINITIONS["important_coverage"]
    assert "every declared visible authored field" in factual["meaning"]
    assert "every private intent question" in coverage["pass"]
    assert "lack of evidence" in factual["not_evaluable"]
    assert "disputed" in coverage["not_evaluable"]

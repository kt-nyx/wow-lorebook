"""Public meaning and source truth are separate judgments of a place portrait."""

from copy import deepcopy

import pytest
from pydantic import ValidationError
from test_aag_evaluation import CONTEXT, SOURCE, TEXT, source_payload, style_payload, visible

from pipeline.evaluation.aag import (
    AAG_PLACE_REVIEW_SHA256,
    AagSourceAssessmentV3,
    AagStyleAssessmentV2,
    descriptive_adequacy_passed,
    source_safe,
    style_passed,
    validate_source_assessment,
    validate_style_assessment,
)


def place_style_payload(text=TEXT):
    value = style_payload(text)
    value.update(schema_version="aag_style_assessment.v2", profile_sha256=AAG_PLACE_REVIEW_SHA256,
        reader_impression={"text": "A quietly tended woodland sheltered by old trees.",
            "warrants": [visible(text)]})
    return value


def place_source_payload(text=TEXT, *, eid="source-1", quote=SOURCE, owner=None):
    value = source_payload(text, eid=eid, quote=quote)
    value.update(schema_version="aag_source_assessment.v3", profile_sha256=AAG_PLACE_REVIEW_SHA256)
    for gate in value["gates"]:
        gate["correction_owner"] = None
    value["descriptive_adequacy"] = {
        "state": "pass" if owner is None else "fail",
        "explanation": "The public words convey the supported character." if owner is None else
            "The true details describe incidental sites without establishing the place's character.",
        "warrants": deepcopy(value["gates"][0]["warrants"]), "correction_owner": owner,
        "correction": None if owner is None else "Establish the missing whole-place descriptive basis."}
    return value


def test_fact_safe_picture_can_fail_descriptive_adequacy_without_becoming_a_false_claim():
    result = AagSourceAssessmentV3.model_validate(place_source_payload(owner="research"))
    validate_source_assessment(result, text=TEXT, context_sha256=CONTEXT,
        sources={"source-1": SOURCE}, writer_sources={"source-1": SOURCE})
    assert source_safe(result)
    assert not descriptive_adequacy_passed(result)
    assert result.descriptive_adequacy.correction_owner == "research"
    assert style_passed(AagStyleAssessmentV2.model_validate(place_style_payload()))


@pytest.mark.parametrize("owner", ["research", "writing"])
def test_quality_correction_requires_an_explicit_owner_and_action(owner):
    value = place_source_payload(owner=owner)
    assert AagSourceAssessmentV3.model_validate(value).descriptive_adequacy.correction_owner == owner
    for field in ("correction_owner", "correction"):
        changed = deepcopy(value)
        changed["descriptive_adequacy"][field] = None
        with pytest.raises(ValidationError):
            AagSourceAssessmentV3.model_validate(changed)


@pytest.mark.parametrize("bad_warrant", [
    {"kind": "visible", "ref_id": "/at_a_glance/text", "quote": "A picture absent from the caption."},
    {"kind": "source", "ref_id": "source-1", "quote": SOURCE},
])
def test_caption_only_reader_impression_needs_real_visible_words(bad_warrant):
    value = place_style_payload()
    value["reader_impression"]["warrants"] = [bad_warrant]
    with pytest.raises(ValueError):
        validate_style_assessment(AagStyleAssessmentV2.model_validate(value), text=TEXT)


def test_descriptive_comparison_cannot_pass_from_private_significance_alone():
    value = place_source_payload()
    value["descriptive_adequacy"]["warrants"] = value["descriptive_adequacy"]["warrants"][1:]
    with pytest.raises(ValueError, match="newcomer-visible"):
        validate_source_assessment(AagSourceAssessmentV3.model_validate(value), text=TEXT,
            context_sha256=CONTEXT, sources={"source-1": SOURCE}, writer_sources={"source-1": SOURCE})

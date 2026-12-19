"""The descriptive rubric validates evidence and keeps quality separate from safety."""
import json
from copy import deepcopy
from pathlib import Path

import pytest
from pydantic import ValidationError

from pipeline.evaluation.aag import (
    AAG_FIELD,
    AAG_REVIEW_SHA256,
    SOURCE_CRITERIA,
    AagSourceAssessment,
    AagStyleAssessment,
    caption_digest,
    source_safe,
    style_passed,
    validate_source_assessment,
    validate_style_assessment,
)

TEXT = "Ancient trees shelter a quiet woodland, tended by patient keepers."
SOURCE = "The Grove is a green woodland where keepers tend ancient trees."
CONTEXT = "a" * 64


def visible(text=TEXT):
    return {"kind": "visible", "ref_id": AAG_FIELD, "quote": text}


def source_payload(text=TEXT, *, eid="source-1", quote=SOURCE):
    warrants = [visible(text), {"kind": "source", "ref_id": eid, "quote": quote}]
    return {"schema_version": "aag_source_assessment.v1", "caption_sha256": caption_digest(text), "context_sha256": CONTEXT,
        "profile_sha256": AAG_REVIEW_SHA256,
        "gates": [{"criterion": c, "state": "pass", "explanation": "Supported at the supplied scope.",
            "warrants": deepcopy(warrants), "correction": None} for c in SOURCE_CRITERIA],
        "assertions": [{"claim": text, "kind": "interpretive", "status": "supported",
            "explanation": "The circumstances support the impression; exact adjectives are unnecessary.",
            "warrants": deepcopy(warrants)}]}


def style_payload(text=TEXT, *, focus="pass", score=4):
    grade = {"explanation": "The language creates one coherent picture.", "warrants": [visible(text)]}
    return {"schema_version": "aag_style_assessment.v1", "caption_sha256": caption_digest(text), "profile_sha256": AAG_REVIEW_SHA256,
        "description_focus": {**grade, "state": focus,
            "correction": "Describe the place itself rather than report events." if focus == "fail" else None},
        "descriptive_impression": {**grade, "score": score}, "flow_economy": {**grade, "score": score}}


def validate_source(payload, *, writer=SOURCE):
    result = AagSourceAssessment.model_validate(payload)
    validate_source_assessment(result, text=TEXT, context_sha256=CONTEXT,
        sources={"source-1": SOURCE}, writer_sources={"source-1": writer})
    return result


def test_supported_atmosphere_does_not_need_matching_adjectives_and_words_are_not_banned():
    assert source_safe(validate_source(source_payload()))
    text = "Old walls shelter fresh growth in a ruined garden."
    result = AagStyleAssessment.model_validate(style_payload(text))
    validate_style_assessment(result, text=text)
    assert style_passed(result)


def test_private_context_cannot_retroactively_support_a_writer_claim_even_with_same_evidence_id():
    with pytest.raises(ValueError, match="writer-delivered"):
        validate_source(source_payload(), writer="The Grove is a green woodland")


@pytest.mark.parametrize("collection", ["gates", "assertions"])
@pytest.mark.parametrize("invalid", ["packet-property-name", "source-only", "invented-quote"])
def test_every_gate_and_assertion_needs_exact_visible_field_warrant(collection, invalid):
    payload = source_payload()
    warrants = payload[collection][0]["warrants"]
    if invalid == "packet-property-name":
        warrants[0]["ref_id"] = "public_caption"
    elif invalid == "source-only":
        warrants.pop(0)
    else:
        warrants[0]["quote"] = "A quotation the caption never contains."
    with pytest.raises(ValueError):
        validate_source(payload)


@pytest.mark.parametrize("mutation", ["unknown", "invented", "caption", "context", "profile", "duplicate"])
def test_invalid_quotes_bindings_and_duplicate_gate_inventory_are_rejected(mutation):
    payload = source_payload()
    if mutation == "unknown":
        payload["assertions"][0]["warrants"][1]["ref_id"] = "unread-source"
    elif mutation == "invented":
        payload["assertions"][0]["warrants"][1]["quote"] = "A magical scented haze."
    elif mutation == "duplicate":
        payload["gates"][1] = deepcopy(payload["gates"][0])
    else:
        payload[mutation + "_sha256"] = "b" * 64
    with pytest.raises((ValueError, ValidationError)):
        validate_source(payload)


def test_unavailable_evidence_is_unverified_rather_than_a_false_fact_or_pass():
    payload = source_payload()
    payload["assertions"][0]["status"] = "unverified"
    payload["assertions"][0]["warrants"] = [visible()]
    payload["gates"][0]["state"] = "not_evaluable"
    assert not source_safe(validate_source(payload))
    for state in ("pass", "fail"):
        changed = deepcopy(payload)
        changed["gates"][0]["state"] = state
        changed["gates"][0]["correction"] = "Repair the assertion." if state == "fail" else None
        with pytest.raises(ValueError):
            validate_source(changed)


def test_true_feature_inventory_or_event_report_can_fail_purpose_without_becoming_a_false_fact():
    for text in ("There are trees, keepers and a garden.", "The keepers now defend the trees after a war."):
        result = AagStyleAssessment.model_validate(style_payload(text, focus="fail", score=2))
        validate_style_assessment(result, text=text)
        assert not style_passed(result)


def test_source_judgments_and_style_scores_are_independent():
    source = source_payload()
    source["gates"][1].update(state="fail", correction="Describe the overall subject rather than one small site.")
    assert not source_safe(validate_source(source))
    assert style_passed(AagStyleAssessment.model_validate(style_payload()))


def test_style_cannot_cite_private_sources_and_four_is_the_readiness_threshold():
    payload = style_payload()
    payload["flow_economy"]["warrants"] = [{"kind": "source", "ref_id": "source-1", "quote": SOURCE}]
    with pytest.raises(ValueError, match="visible text only"):
        validate_style_assessment(AagStyleAssessment.model_validate(payload), text=TEXT)
    assert not style_passed(AagStyleAssessment.model_validate(style_payload(score=3)))
    assert style_passed(AagStyleAssessment.model_validate(style_payload(score=4)))
    for score in (0, 6, True, "4"):
        with pytest.raises(ValidationError):
            AagStyleAssessment.model_validate(style_payload(score=score))


def test_calibration_corpus_is_fictional_and_never_part_of_runtime_reviewer_guidance():
    from pipeline.evaluation.aag import SOURCE_INSTRUCTION, STYLE_INSTRUCTION
    path = Path(__file__).resolve().parents[1] / "evaluation/guide-review/aag/calibration.json"
    corpus = json.loads(path.read_text(encoding="utf-8"))
    assert corpus["schema_version"] == "aag_fictional_calibration.v1"
    cases = corpus["cases"]
    assert len({case["id"] for case in cases}) == len(cases)
    assert all(case["caption"] and case["source_expectation"] and case["style_expectation"] for case in cases)
    assert corpus["page_name"] not in SOURCE_INSTRUCTION + STYLE_INSTRUCTION
    assert corpus["writer_excerpt"] in corpus["source_text"]

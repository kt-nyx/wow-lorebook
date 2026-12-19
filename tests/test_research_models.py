from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest
from pydantic import ValidationError

from pipeline.research.models import (
    BoundaryCheckPayload,
    EditorialDraftPayload,
    PageBriefPayload,
    ProjectedTextUnit,
    SourceReviewPayload,
    compute_completeness,
    schema_for_model,
    validate_evidence_references,
    validate_reference_keys,
    validate_review_submission,
    validate_source_review,
)


def _scope() -> dict[str, Any]:
    return {"factions": [], "representation_refs": [], "qualification": None}


@pytest.mark.parametrize("evidence", [None, [], ["e1"]])
def test_partial_cast_repair_nullable_evidence_introduces_only_actual_new_references(evidence):
    from pipeline.research.guide_owned_results import OwnedResultAdapter, RepairOwnedCast

    repair = RepairOwnedCast(decision_context_sha256="context", base_revision_sha256="base",
        actor_changes=[], actor_additions=[], row_changes=[], row_additions=[],
        source_coverage_evidence_ids=evidence, source_gaps_or_null=None)
    validate_evidence_references(repair, {"e1"})
    if evidence is None:
        state = {"initialized": True, "payload": {"rows": [], "actors": [],
            "source_coverage_evidence_ids": ["e1"], "source_gaps": []}}
        result = OwnedResultAdapter(owner="cast", context={}).apply(state, repair)
        assert result["payload"]["source_coverage_evidence_ids"] == ["e1"]


def test_partial_cast_repair_still_rejects_an_unoffered_evidence_reference():
    from pipeline.research.guide_owned_results import RepairOwnedCast

    repair = RepairOwnedCast(decision_context_sha256="context", base_revision_sha256="base",
        actor_changes=[], actor_additions=[], row_changes=[], row_additions=[],
        source_coverage_evidence_ids=["not-offered"], source_gaps_or_null=None)
    with pytest.raises(ValueError, match="Unknown evidence IDs"):
        validate_evidence_references(repair, {"e1"})


def _brief() -> dict[str, Any]:
    return {
        "depiction": {
            "label": "The school", "representation": "The established school",
            "local_situation": "Scholars remain confined", "status": "supported",
            "evidence_ids": ["e1"], "entry_basis": {
                "representation_evidence_ids": ["e1"], "local_state_evidence_ids": ["e1"],
                "reason": "The source names this depiction and its local condition.",
            }, "alternative_or_null": None,
        },
        "accounts": [{
            "key": "school", "purpose": "Explain the school", "premise": "Scholars are confined.",
            "stakes": "Their confinement endures.", "scope": _scope(), "evidence_ids": ["e1"],
            "constraint_keys": [], "preferred_slots": ["present"], "essential": True,
        }],
        "constraints": [], "open_questions": [], "omissions": [],
    }


def _boundary() -> dict[str, Any]:
    return {
        "entry_situation": "Scholars remain confined", "entry_basis_evidence_ids": ["e1"],
        "constraints": [], "safe_material_to_retain": [{
            "key": "confinement", "statement": "Scholars remain confined.", "kind": "entry_condition",
            "essential": True, "evidence_ids": ["e1"], "reason": "The condition explains the place.",
        }], "open_questions": [], "findings": [], "disposition": "pass",
    }


def _unit(key: str, slot: str, text: str) -> dict[str, Any]:
    return {"key": key, "slot": slot, "text": text, "title_or_null": None,
            "target_ref_or_null": None, "account_keys": ["school"], "evidence_ids": ["e1"]}


def _texts() -> tuple[ProjectedTextUnit, ...]:
    return (
        ProjectedTextUnit("page:name", "name", "The School", None, None, True),
        ProjectedTextUnit("page:identity", "at_a_glance", "An old school.", "identity", None, True),
        ProjectedTextUnit("page:present", "overview", "Scholars remain confined.", "present", None, True),
    )


def _review(texts: tuple[ProjectedTextUnit, ...] | None = None) -> dict[str, Any]:
    texts = _texts() if texts is None else texts
    assertions = [{
        "key": f"a{i}", "text_unit_id": text.id, "quote": text.text, "assertion": text.text,
        "evidence_ids": ["e1"], "occurrence": "during", "support": "supported",
        "timing_immaterial": False,
        "applicability": "applicable", "disclosure": "safe", "reason": "Matches the entry source.",
    } for i, text in enumerate(texts)]
    return {
        "assertions": assertions, "findings": [], "coverage": [{
            "obligation_kind": kind, "obligation_key": key, "status": "adequate",
            "projected_text_unit_ids": [texts[-1].id], "assertion_keys": [assertions[-1]["key"]],
            "reason": "The condition survives in visible prose.",
        } for kind, key in (("account", "school"), ("safe_material", "confinement"))],
        "coherence": "coherent", "voice": "in_world", "disposition": "pass",
    }


def _complete(**changes: Any) -> Any:
    inputs: dict[str, Any] = {
        "brief": PageBriefPayload.model_validate(_brief()),
        "boundary": BoundaryCheckPayload.model_validate(_boundary()),
        "draft": EditorialDraftPayload.model_validate({"units": [
            _unit("identity", "identity", "An old school."),
            _unit("present", "present", "Scholars remain confined."),
        ], "writer_gaps": []}),
        "review": SourceReviewPayload.model_validate(_review()), "text_units": _texts(),
        "evidence_ids": {"e1"}, "boundary_current": True, "boundary_reconciled": True,
        "host_checks_passed": True,
    }
    inputs.update(changes)
    return compute_completeness(**inputs)


@pytest.mark.parametrize("model", [BoundaryCheckPayload, PageBriefPayload, EditorialDraftPayload, SourceReviewPayload])
def test_model_schema_requires_nullable_fields_and_rejects_extras(model: Any) -> None:
    schema = schema_for_model(model)

    def check(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node["additionalProperties"] is False
                assert set(node["required"]) == set(node["properties"])
            assert "default" not in node
            for value in node.values():
                check(value)
        elif isinstance(node, list):
            for value in node:
                check(value)

    check(schema)
    assert not {"input_hashes", "artifact_id", "created_at", "schema_version"} & schema["properties"].keys()


def test_host_fields_and_missing_nullable_fields_are_not_model_payloads() -> None:
    brief = _brief()
    brief["artifact_id"] = "model-invented-id"
    with pytest.raises(ValidationError, match="Extra inputs"):
        PageBriefPayload.model_validate(brief)
    unit = _unit("one", "identity", "An old school.")
    del unit["title_or_null"]
    with pytest.raises(ValidationError, match="Field required"):
        EditorialDraftPayload.model_validate({"units": [unit], "writer_gaps": []})


@pytest.mark.parametrize("field,value", [
    ("support", "partial"), ("support", "unsupported"), ("support", "unresolved"),
    ("applicability", "conflicting"), ("applicability", "unknown"),
    ("disclosure", "protected"), ("disclosure", "unresolved"),
])
def test_planted_factual_and_disclosure_failures_cannot_pass(field: str, value: str) -> None:
    review = _review()
    review["assertions"][0][field] = value
    with pytest.raises(ValidationError, match="Review pass contradicts"):
        SourceReviewPayload.model_validate(review)
    review["disposition"] = "revise"
    result = _complete(review=SourceReviewPayload.model_validate(review))
    assert not result.complete
    assert "Unresolved factual assertion: a0" in result.blockers


def test_empty_assertion_audit_cannot_pass() -> None:
    review = _review()
    review["assertions"] = []
    with pytest.raises(ValidationError, match="Review pass contradicts"):
        SourceReviewPayload.model_validate(review)


def test_quote_matches_actual_field_once_and_host_calculates_offsets() -> None:
    review = _review()
    review["assertions"][2]["quote"] = "remain confined."
    prefix = deepcopy(review["assertions"][2])
    prefix.update(key="prefix", quote="Scholars", assertion="The people named here are scholars.")
    review["assertions"].append(prefix)
    result = validate_source_review(SourceReviewPayload.model_validate(review), text_units=_texts(),
                                    brief=PageBriefPayload.model_validate(_brief()),
                                    boundary=BoundaryCheckPayload.model_validate(_boundary()), evidence_ids={"e1"})
    span = next(span for span in result.assertion_spans if span.assertion_key == "a2")
    assert (span.start, span.stop) == (9, 25)
    review["assertions"][2]["quote"] = "Scholars are free"
    with pytest.raises(ValueError, match="quote must match exactly once"):
        _complete(review=SourceReviewPayload.model_validate(review))


def test_repeated_quote_and_unknown_references_are_rejected() -> None:
    texts = (*_texts()[:-1], ProjectedTextUnit("page:present", "overview", "school school", "present", None, True))
    review = _review(texts)
    review["assertions"][-1]["quote"] = "school"
    with pytest.raises(ValueError, match="quote must match exactly once"):
        _complete(review=SourceReviewPayload.model_validate(review), text_units=texts)
    with pytest.raises(ValueError, match="Unknown evidence IDs"):
        validate_evidence_references(PageBriefPayload.model_validate(_brief()), {"other"})
    review = _review()
    review["coverage"][0]["assertion_keys"] = ["missing"]
    with pytest.raises(ValueError, match="Unknown coverage assertions"):
        _complete(review=SourceReviewPayload.model_validate(review))


def test_missing_metadata_audit_and_missing_essential_coverage_fail_host_pass() -> None:
    review = _review()
    review["assertions"] = review["assertions"][1:]
    with pytest.raises(ValueError, match="Unaudited projected text: page:name"):
        validate_source_review(SourceReviewPayload.model_validate(review), text_units=_texts(),
                               brief=PageBriefPayload.model_validate(_brief()),
                               boundary=BoundaryCheckPayload.model_validate(_boundary()), evidence_ids={"e1"})
    review = _review()
    review["coverage"] = review["coverage"][:1]
    result = _complete(review=SourceReviewPayload.model_validate(review))
    assert not result.complete
    assert "Missing essential coverage: safe_material:confinement" in result.blockers


def test_hidden_retained_metadata_cannot_supply_positive_story_coverage() -> None:
    texts = (*_texts(), ProjectedTextUnit("page:instance_type", "instance_type", "dungeon", None, None, False))
    review = _review(texts)
    result = _complete(review=SourceReviewPayload.model_validate(review), text_units=texts)
    assert not result.complete
    assert any("Coverage lacks resolving visible assertions" in item for item in result.blockers)


@pytest.mark.parametrize("omission", ["label", "tail", "coverage"])
def test_negative_review_must_still_judge_all_text_and_essential_coverage(omission: str) -> None:
    payload = _review()
    payload["disposition"] = "revise"
    if omission == "label":
        payload["assertions"] = payload["assertions"][1:]
    elif omission == "tail":
        payload["assertions"][-1]["quote"] = "Scholars"
    else:
        payload["coverage"] = payload["coverage"][:1]
    with pytest.raises(ValueError, match="Incomplete review record"):
        validate_review_submission(SourceReviewPayload.model_validate(payload), text_units=_texts(),
                                   brief=PageBriefPayload.model_validate(_brief()),
                                   boundary=BoundaryCheckPayload.model_validate(_boundary()), evidence_ids={"e1"})


def test_complete_negative_audit_is_valid_submission_but_never_accepted_content() -> None:
    payload = _review()
    payload["disposition"] = "revise"
    payload["assertions"][-1].update(occurrence="after", disclosure="protected")
    payload["coverage"][-1]["status"] = "missing"
    review = SourceReviewPayload.model_validate(payload)
    validate_review_submission(review, text_units=_texts(), brief=PageBriefPayload.model_validate(_brief()),
                               boundary=BoundaryCheckPayload.model_validate(_boundary()), evidence_ids={"e1"})
    assert not _complete(review=review).complete


def test_blocked_editor_can_preserve_an_honest_partial_audit() -> None:
    payload = _review()
    payload.update(disposition="blocked", assertions=[], coverage=[])
    review = SourceReviewPayload.model_validate(payload)
    validate_review_submission(review, text_units=_texts(), brief=PageBriefPayload.model_validate(_brief()),
                               boundary=BoundaryCheckPayload.model_validate(_boundary()), evidence_ids={"e1"})
    assert not _complete(review=review).complete


@pytest.mark.parametrize("status", ["open", "source_unavailable", "budget_limited"])
def test_unknown_material_questions_remain_blockers(status: str) -> None:
    question = {"key": "uncertain", "question": "Is the prison already broken?", "affected_keys": ["school"],
                "material": True, "next_discriminating_source_or_null": None, "status": status,
                "evidence_ids": [], "resolution_or_null": None}
    brief = _brief()
    brief["open_questions"] = [question]
    result = _complete(brief=PageBriefPayload.model_validate(brief))
    assert not result.complete
    boundary = _boundary()
    boundary["open_questions"] = [question]
    with pytest.raises(ValidationError, match="Boundary pass requires"):
        BoundaryCheckPayload.model_validate(boundary)


def test_optional_omitted_unknown_does_not_block_safe_page() -> None:
    brief = _brief()
    brief["open_questions"] = [{"key": "optional", "question": "Who built a distant tower?",
                                "affected_keys": [], "material": False,
                                "next_discriminating_source_or_null": None, "status": "open",
                                "evidence_ids": [], "resolution_or_null": None}]
    assert _complete(brief=PageBriefPayload.model_validate(brief)).complete


@pytest.mark.parametrize("essential", [False, True])
def test_optional_coverage_omission_is_contextual_not_a_payload_failure(essential: bool) -> None:
    boundary = _boundary()
    boundary["safe_material_to_retain"][0]["essential"] = essential
    payload = _review()
    payload["coverage"][-1].update(status="missing", projected_text_unit_ids=[], assertion_keys=[])
    review = SourceReviewPayload.model_validate(payload)
    result = _complete(boundary=BoundaryCheckPayload.model_validate(boundary), review=review)
    assert result.complete is not essential
    if essential:
        assert "Missing essential coverage: safe_material:confinement" in result.blockers


def test_unwritten_optional_detail_in_essential_account_is_not_an_essential_gap() -> None:
    draft = EditorialDraftPayload.model_validate({"units": [
        _unit("identity", "identity", "An old school."),
        _unit("present", "present", "Scholars remain confined."),
    ], "writer_gaps": [{"account_key": "school", "reason": "The builder's name is unknown.",
                         "essential_meaning_missing": False}]})
    assert _complete(draft=draft).complete
    payload = _review()
    payload["assertions"][-1]["support"] = "partial"
    payload["disposition"] = "revise"
    assert not _complete(draft=draft, review=SourceReviewPayload.model_validate(payload)).complete
    payload = _review()
    payload["coverage"][0].update(status="missing", projected_text_unit_ids=[], assertion_keys=[])
    result = _complete(draft=draft, review=SourceReviewPayload.model_validate(payload))
    assert "Missing essential coverage: account:school" in result.blockers


@pytest.mark.parametrize("field", ["boundary_current", "boundary_reconciled", "host_checks_passed"])
def test_external_host_integrity_checks_cannot_be_omitted(field: str) -> None:
    result = _complete(**{field: False})
    assert not result.complete


def test_empty_core_and_essential_writer_gaps_are_incomplete() -> None:
    assert _complete().complete
    draft = EditorialDraftPayload.model_validate({"units": [], "writer_gaps": [
        {"account_key": "school", "reason": "No adequate passage was selected."}]})
    result = _complete(draft=draft)
    assert not result.complete
    assert "Missing visible core prose: identity" in result.blockers
    assert "Missing visible core prose: present" in result.blockers
    assert "Essential writer gap: school" in result.blockers


def test_scope_paraphrase_passes_but_reviewed_scope_loss_blocks_completeness() -> None:
    brief = _brief()
    brief["accounts"][0]["scope"] = {**_scope(), "qualification": "entry phase; school inhabitants"}
    result = _complete(brief=PageBriefPayload.model_validate(brief))
    assert result.complete
    review = _review()
    review["assertions"][-1]["applicability"] = "conflicting"
    review["assertions"][-1]["reason"] = "The draft generalizes the school's confined residents to everyone."
    review["disposition"] = "revise"
    result = _complete(brief=PageBriefPayload.model_validate(brief), review=SourceReviewPayload.model_validate(review))
    assert not result.complete
    assert "Unresolved factual assertion: a2" in result.blockers


def test_resolved_question_requires_evidence_and_duplicate_keys_are_rejected() -> None:
    brief = _brief()
    brief["open_questions"] = [{"key": "resolved", "question": "Was it built?", "affected_keys": [],
                                "material": True, "next_discriminating_source_or_null": None,
                                "status": "resolved", "evidence_ids": [], "resolution_or_null": "Yes."}]
    with pytest.raises(ValidationError, match="Resolved questions require"):
        PageBriefPayload.model_validate(brief)
    brief = _brief()
    brief["accounts"].append(deepcopy(brief["accounts"][0]))
    with pytest.raises(ValidationError, match="Duplicate brief keys"):
        PageBriefPayload.model_validate(brief)


def test_external_representation_and_question_references_must_be_registered() -> None:
    brief = _brief()
    brief["accounts"][0]["scope"]["representation_refs"] = ["representation-school"]
    brief["open_questions"] = [{"key": "optional", "question": "What does this source establish?",
                                "affected_keys": ["school", "source-lead"], "material": False,
                                "next_discriminating_source_or_null": None, "status": "open",
                                "evidence_ids": [], "resolution_or_null": None}]
    payload = PageBriefPayload.model_validate(brief)
    with pytest.raises(ValueError, match="Unknown representation_refs"):
        validate_reference_keys(payload, {"source-lead"})
    validate_reference_keys(payload, {"representation-school", "source-lead"})


@pytest.mark.parametrize("occurrence", ["after", "unknown"])
def test_later_or_unqualified_unknown_occurrence_cannot_pass(occurrence: str) -> None:
    review = _review()
    review["assertions"][-1]["occurrence"] = occurrence
    with pytest.raises(ValidationError, match="Review pass contradicts"):
        SourceReviewPayload.model_validate(review)
    review["disposition"] = "revise"
    assert not _complete(review=SourceReviewPayload.model_validate(review)).complete


def test_explicit_timing_immaterial_exception_requires_unknown_and_reason() -> None:
    review = _review()
    review["assertions"][-1].update(occurrence="unknown", timing_immaterial=True,
                                    reason="The source directly establishes continuing confinement; its start date does not affect this present condition or disclosure.")
    assert _complete(review=SourceReviewPayload.model_validate(review)).complete
    review["assertions"][-1]["occurrence"] = "during"
    with pytest.raises(ValidationError, match="applies only to unknown occurrence"):
        SourceReviewPayload.model_validate(review)


def test_small_safe_quote_cannot_hide_unaudited_later_outcome_in_same_field() -> None:
    texts = (*_texts()[:-1], ProjectedTextUnit("page:present", "overview",
              "Scholars remain confined. All guards will die tomorrow.", "present", None, True))
    review = _review(texts)
    review["assertions"][-1].update(quote="Scholars remain confined.", assertion="Scholars remain confined.")
    result = _complete(review=SourceReviewPayload.model_validate(review), text_units=texts)
    assert not result.complete
    assert "Unaudited projected text span: page:present" in result.blockers
    with pytest.raises(ValueError, match="Unaudited projected text span"):
        validate_source_review(SourceReviewPayload.model_validate(review), text_units=texts,
                               brief=PageBriefPayload.model_validate(_brief()),
                               boundary=BoundaryCheckPayload.model_validate(_boundary()), evidence_ids={"e1"})

def test_optional_unwritten_brief_source_need_not_be_forwarded_to_editor() -> None:
    payload=_brief()
    payload['accounts'].append({**payload['accounts'][0],'key':'optional','essential':False,'evidence_ids':['e_optional']})
    brief=PageBriefPayload.model_validate(payload)
    assert _complete(brief=brief,prior_evidence_ids={'e1','e_optional'}).complete
    # Earlier authorship is not permission for a reviewer to cite unseen text.
    review=_review()
    review['assertions'][0]['evidence_ids']=['e_optional']
    with pytest.raises(ValueError,match='e_optional'):
        _complete(brief=brief,review=SourceReviewPayload.model_validate(review),prior_evidence_ids={'e1','e_optional'})

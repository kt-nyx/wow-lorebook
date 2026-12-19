"""Controlled treatments retain context and select only exact eligible prose."""

from __future__ import annotations

from copy import deepcopy

import pytest
from pydantic import ValidationError

from pipeline.aag.author import author_request
from pipeline.aag.contracts import AagCandidate, AagRound, AagTask, native_schema
from pipeline.aag.editorial_trial import (
    EditorialPool,
    MinimalCandidate,
    NeutralContext,
    Selection,
    TeachingFixture,
    evidence_gap_selection,
    selector_request,
    trial_author_request,
    trial_correction,
    validate_selection,
    verify_selection_binding,
    wrap_trial_response,
)
from pipeline.aag.prompts import DEFAULT_PURPOSE_POLICY, policy_record
from pipeline.aag.review import reader_request
from pipeline.aag.service import _correction
from pipeline.research.runtime import digest


def task():
    return AagTask(subject={"id": "zone-test", "name": "Test", "kind": "zone"},
        depiction={"id": "retail", "label": "PRIVATE STORYLINE SENTINEL"},
        identity_urls=["https://example.org/PRIVATE-TARGET-SENTINEL"],
        purpose_policy="aag_web_author.v13")


def context():
    return NeutralContext(subject_id="zone-test", depiction_id="retail",
        representation_label="Persistent Retail landscape",
        representation_evidence_ids=["representation-1"],
        facts=[{"text": "Stone cliffs surround a sheltered bay.", "support": ["account-1"],
                "scope": "Region-wide geography", "uncertainty": ""}],
        provenance=["Saved account; no original page retained."])


def teaching():
    return TeachingFixture(id="fiction-1", split="teaching", name="Greyhook Reach", kind="zone",
        facts=["Low dunes border a broad grey sea; there are reed-roofed huts."],
        captions=[{"id": "x", "text": "Low dunes border a broad grey sea."},
                  {"id": "y", "text": "Reed-roofed huts huddle beneath pale dunes."}],
        outcome="acceptable_tie", acceptable_ids=["x", "y"],
        reason="Both give a coherent open coastal impression.",
        feedback_provenance="Agent-inferred teaching; no explicit owner choice.")


def pool(*, eligibility=("eligible", "eligible", "unresolved")):
    return EditorialPool(id="test-pool", context=context(), candidates=[
        {"id": f"anon-{i}", "ordinal": i,
         "candidate": {"text": text, "source_account": [{"url": "https://example.org/source",
             "support": "PRIVATE AUTHOR RATIONALE SENTINEL"}]},
         "eligibility": status, "child_run_ref": f"PRIVATE MODEL ARM SENTINEL-{i}",
         "check_refs": [f"checks-{i}"]}
        for i, (text, status) in enumerate(zip(("Cliffs shelter a quiet bay.",
            "A sheltered bay beneath stone cliffs.", "Boats crowd a noisy harbour."), eligibility), 1)])


def selection(*, decision="choose", chosen_id="anon-1", accepted=None):
    return Selection(decision=decision, chosen_id=chosen_id,
        acceptable_ids=["anon-1"] if accepted is None else accepted,
        impressions=[{"candidate_id": "anon-1", "visible_quote": "Cliffs shelter",
            "impression": "A quiet enclosed coast.", "reason": "The cliffs organize the bay image."},
            {"candidate_id": "anon-2", "visible_quote": "beneath stone cliffs",
            "impression": "A sheltered coast.", "reason": "The relationship gives a coherent setting."}],
        reason="The public words convey a coherent setting.")


def test_normalized_context_and_teaching_are_preserved_in_every_correction():
    correction = {"previous_candidate": {"text": "CURRENT DRAW ONLY"},
        "reader_purpose_findings": [{"visible_quote": "CURRENT DRAW ONLY", "required_change": "Clarify the picture."}],
        "source_constraints": [{"required_constraint": "Keep the documented bay."}]}
    requests = {arm: trial_author_request(task(), context(), treatment=arm, teaching=[teaching()])
        for arm in "ABCD"}
    for arm, initial in requests.items():
        edited = trial_author_request(task(), context(), treatment=arm,
            teaching=[teaching()], correction=correction)
        assert edited["instructions"] == initial["instructions"]
        assert edited["output_schema"] == initial["output_schema"]
        assert {key: value for key, value in edited["payload"].items() if key != "correction"} == initial["payload"]
        assert edited["payload"]["correction"] == correction
        serialized = str(initial)
        assert "PRIVATE STORYLINE" not in serialized
        assert "PRIVATE-TARGET" not in serialized
        assert "CURRENT DRAW ONLY" not in serialized
    assert requests["B"] == requests["D"]
    assert requests["B"]["instructions"] == requests["C"]["instructions"]
    assert requests["B"]["payload"] == requests["C"]["payload"]
    assert requests["B"]["output_schema"] == native_schema(AagCandidate)
    assert requests["C"]["output_schema"] == native_schema(MinimalCandidate)
    assert requests["A"]["payload"]["neutral_context"] == requests["B"]["payload"]["neutral_context"]
    assert "teaching" not in requests["A"]["payload"]


def test_check_fixtures_and_unknown_context_fields_cannot_enter_requests():
    held_out = teaching().model_copy(update={"split": "check"})
    with pytest.raises(ValueError, match="Check fixtures"):
        trial_author_request(task(), context(), treatment="B", teaching=[held_out])
    with pytest.raises(ValueError, match="Check fixtures"):
        selector_request(pool(), teaching=[held_out])
    with pytest.raises(ValidationError):
        NeutralContext.model_validate({**context().model_dump(), "target_reference": "SECRET"})
    with pytest.raises(ValueError, match="different subject"):
        trial_author_request(task(), context().model_copy(update={"subject_id": "zone-other"}))
    with pytest.raises(ValueError, match="require teaching"):
        trial_author_request(task(), context(), treatment="B")


def test_close_preference_preserves_both_independently_adequate_alternatives():
    fixture = teaching().model_dump()
    fixture.update(outcome="choose", preferred_id="y")
    preferred = TeachingFixture.model_validate(fixture)
    assert preferred.acceptable_ids == ["x", "y"]
    assert preferred.preferred_id == "y"
    request = trial_author_request(task(), context(), treatment="B", teaching=[preferred])
    assert request["payload"]["teaching"][0]["acceptable_ids"] == ["x", "y"]
    assert request["payload"]["teaching"][0]["preferred_id"] == "y"
    for invalid in ({**fixture, "preferred_id": None},
            {**fixture, "preferred_id": "unknown"},
            {**fixture, "acceptable_ids": ["x"]},
            {**fixture, "outcome": "acceptable_tie"}):
        with pytest.raises(ValidationError):
            TeachingFixture.model_validate(invalid)


def test_minimal_native_response_retains_decline_and_invents_no_sources():
    text = "Stone cliffs shelter a quiet bay."
    wrapped = wrap_trial_response({"text": text, "blocking_gap": None}, treatment="C")
    assert wrapped.text == text
    assert wrapped.source_account == []
    assert wrapped.uncertainties == []
    assert wrapped.disputed_findings == []
    decline = wrap_trial_response({"text": None, "blocking_gap": "Identity unresolved."}, treatment="C")
    assert decline.text is None
    assert decline.uncertainties == ["Identity unresolved."]
    for invalid in ({"text": None, "blocking_gap": None},
            {"text": text, "blocking_gap": "Identity unresolved."}):
        with pytest.raises(ValidationError):
            wrap_trial_response(invalid, treatment="C")


def test_selector_has_neutral_facts_without_author_rationale_or_model():
    request = selector_request(pool(), teaching=[teaching()])
    assert request is not None
    assert request["payload"]["neutral_context"] == context().model_dump(mode="json")
    assert set(request["payload"]) == {"neutral_context", "teaching", "candidates"}
    assert "PRIVATE AUTHOR" not in str(request)
    assert "PRIVATE MODEL" not in str(request)
    assert "source_account" not in str(request["payload"]["candidates"])
    assert all("ordinal" not in item for item in request["payload"]["candidates"])


@pytest.mark.parametrize("chosen,accepted", [("unknown", ["unknown"]),
    ("anon-3", ["anon-3"]), ("anon-1", ["anon-1", "anon-1"])])
def test_unknown_unresolved_and_duplicate_selection_ids_are_rejected(chosen, accepted):
    with pytest.raises(ValueError):
        validate_selection(pool(), selection(chosen_id=chosen, accepted=accepted))


def test_ties_choose_original_ordinal_and_never_synthesize_prose():
    value = pool()
    value = value.model_copy(update={"candidates": list(reversed(value.candidates))})
    tied = selection(decision="acceptable_tie", accepted=["anon-2", "anon-1"])
    bound = validate_selection(value, tied)
    assert bound.selected_text == "Cliffs shelter a quiet bay."
    assert bound.selected_candidate_id == "anon-1"
    assert "text" not in Selection.model_fields
    native = tied.model_copy(update={"chosen_id": "anon-2"})
    resolved = validate_selection(value, native)
    assert resolved.selection == native
    assert resolved.selection.chosen_id == "anon-2"
    assert resolved.selected_candidate_id == "anon-1"
    verify_selection_binding(value, resolved)


def test_selector_preference_can_choose_between_two_independently_adequate_texts():
    native = selection(chosen_id="anon-2", accepted=["anon-1", "anon-2"])
    bound = validate_selection(pool(), native)
    assert bound.selection == native
    assert bound.selection.acceptable_ids == ["anon-1", "anon-2"]
    assert bound.selected_candidate_id == "anon-2"
    assert bound.selected_text == "A sheltered bay beneath stone cliffs."
    verify_selection_binding(pool(), bound)
    with pytest.raises(ValueError, match="Chosen ID"):
        validate_selection(pool(), native.model_copy(update={"chosen_id": "anon-3"}))


def test_none_and_evidence_gap_keep_stylistic_failure_separate_from_support():
    rejected = validate_selection(pool(), selection(decision="none_acceptable", chosen_id=None, accepted=[]))
    assert rejected.selected_text is None
    unknown = pool(eligibility=("ineligible", "unresolved", "ineligible"))
    assert selector_request(unknown) is None
    gap = evidence_gap_selection(unknown)
    assert gap.selection.decision == "evidence_gap"
    assert gap.selected_text is None
    with pytest.raises(ValueError, match="evidence gap"):
        validate_selection(unknown, Selection(decision="none_acceptable", chosen_id=None,
            acceptable_ids=[], impressions=[], reason="No prose."))


def test_quotes_and_current_text_binding_are_checked():
    value = pool()
    bound = validate_selection(value, selection())
    verify_selection_binding(value, bound)
    bad = selection().model_dump()
    bad["impressions"][0]["visible_quote"] = "Words never present"
    with pytest.raises(ValueError, match="exact current"):
        validate_selection(value, Selection.model_validate(bad))
    changed = value.model_dump()
    changed["candidates"][0]["candidate"]["text"] += " Extra words."
    with pytest.raises(ValueError, match="binding"):
        verify_selection_binding(EditorialPool.model_validate(changed), bound)
    changed = value.model_dump()
    changed["candidates"][0]["eligibility"] = "ineligible"
    with pytest.raises(ValueError):
        verify_selection_binding(EditorialPool.model_validate(changed), bound)


def test_correction_uses_existing_real_reader_findings_and_source_constraints():
    text = "Cliffs shelter a quiet bay."
    reader_grade = {"grade": "meets_standard", "visible_quote": text,
        "explanation": "A coherent image.", "required_change": None}
    fact_grade = {"state": "pass", "visible_quote": text, "explanation": "Supported.",
        "checked_claim": "Quiet sheltered bay", "evidence_basis": "direct_source", "required_constraint": None}
    operation = {"operation_id": "draw-1", "role": "author", "receipt_path": "receipt.json", "usage": {}}
    operation.update({key: "0" * 64 for key in ("request_fingerprint", "receipt_sha256", "payload_sha256",
        "instructions_sha256", "output_schema_sha256", "value_sha256")})
    previous = AagRound(candidate_id="draw-1", number=0, candidate={"text": text},
        author_operation=operation, safety_context_sha256="0" * 64,
        reader={"schema_version": "aag_web_reader_assessment.v2", "visible_impression": "A sheltered coast.",
            "criteria": {**{key: reader_grade for key in ("picture", "focus", "flow_brevity")},
                "focus": {**reader_grade, "grade": "below_standard", "required_change": "Clarify its main impression."}}},
        factual={"schema_version": "aag_web_fact_assessment.v2", "criteria": {
            **{key: fact_grade for key in ("factual_support", "depiction_scope", "local_spoilers", "in_world", "representative_scope")},
            "factual_support": {**fact_grade, "state": "not_evaluable", "evidence_basis": "insufficient",
                "required_constraint": "Remove the unsupported quietness."}},
            "applicability_reason": "The selected version is applicable."})
    correction = trial_correction(previous)
    assert correction == _correction(previous)
    assert correction["reader_purpose_findings"][0]["required_change"] == "Clarify its main impression."
    assert correction["source_constraints"][0]["required_constraint"] == "Remove the unsupported quietness."
    assert correction["previous_candidate_id"] == "draw-1"


def test_diagnostic_requests_do_not_mutate_production_policy_or_reader():
    old_author = deepcopy(author_request(task()))
    old_reader = deepcopy(reader_request(task(), AagCandidate(text="A quiet bay.")))
    old_policy = digest(policy_record("aag_web_author.v13"))
    for arm in "ABCD":
        trial_author_request(task(), context(), treatment=arm, teaching=[teaching()])
    selector_request(pool(), teaching=[teaching()])
    assert DEFAULT_PURPOSE_POLICY == "aag_web_author.v4"
    assert author_request(task()) == old_author
    assert reader_request(task(), AagCandidate(text="A quiet bay.")) == old_reader
    assert digest(policy_record("aag_web_author.v13")) == old_policy

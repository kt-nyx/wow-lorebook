"""Prior review input compression is exact and never changes canonical results."""

from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from typing import Literal

import pytest
from test_evaluation_rubric import finding, intent, reader

from pipeline.evaluation.calibration import load_calibration_suite
from pipeline.evaluation.models import CaseRecord, record_digest
from pipeline.evaluation.packets import (
    build_newcomer_packet,
    build_source_assessor_packet,
    build_source_intent_packet,
    expand_prior_review_context,
    project_prior_review_context,
)
from pipeline.evaluation.quote_catalog import build_citation_catalog
from pipeline.evaluation.rubric import NewcomerPayload, SourceIntentPayload, validate_role_payload
from pipeline.research.runtime import canonical_bytes


@pytest.fixture
def case() -> CaseRecord:
    return next(item for item in load_calibration_suite()[0] if item.case_id == "cultural-meaning")


def test_nested_proofs_roundtrip_with_every_grade_finding_and_relation_preserved(case: CaseRecord) -> None:
    value = reader(case)
    defect = finding(case)
    defect["stage_evidence"] = deepcopy(defect["warrants"])
    value["findings"] = [defect]
    next(item for item in value["criteria"] if item["criterion"] == "causal_story").update(
        state="fail", finding_ids=[defect["id"]])
    prior = NewcomerPayload.model_validate(value)
    validate_role_payload("newcomer", prior, case, case.views[0])
    canonical = prior.model_dump(mode="json")
    catalog = build_citation_catalog("source_assessor", case, case.views[0])
    context = project_prior_review_context("newcomer", prior, catalog)
    assert context["schema_version"] == "prior_review_context.v1"
    assert context["role"] == "newcomer" and context["catalog_sha256"] == catalog.digest
    assert context["canonical_sha256"] == record_digest(canonical)
    assert expand_prior_review_context(context, catalog) == canonical == prior.model_dump(mode="json")
    assert context["payload"]["criteria"][2]["finding_ids"] == [defect["id"]]
    assert set(context["payload"]["findings"][0]["stage_evidence"][0]) == {"citation_id"}


def test_valid_unmatched_literal_is_not_remapped_to_a_larger_passage(case: CaseRecord) -> None:
    value = intent(case)
    value["questions"][0]["source_warrants"][0]["quote"] = "The residents"
    prior = SourceIntentPayload.model_validate(value)
    validate_role_payload("source_intent", prior, case)
    catalog = build_citation_catalog("source_assessor", case, case.views[0])
    context = project_prior_review_context("source_intent", prior, catalog)
    assert context["payload"]["questions"][0]["source_warrants"] == value["questions"][0]["source_warrants"]
    assert expand_prior_review_context(context, catalog) == prior.model_dump(mode="json")


def test_unicode_raw_markup_crlf_and_spaces_are_exact(case: CaseRecord) -> None:
    text = "[[A|B]]\r\nCafé e\u0301 {{raw|x=  two spaces}}"
    evidence = case.evidence[0].model_copy(update={"text": text, "text_sha256": sha256(text.encode()).hexdigest()})
    changed = case.model_copy(update={"evidence": (evidence,)})
    prior = SourceIntentPayload.model_validate(intent(changed))
    catalog = build_citation_catalog("source_assessor", changed, changed.views[0])
    context = project_prior_review_context("source_intent", prior, catalog)
    assert set(context["payload"]["questions"][0]["source_warrants"][0]) == {"citation_id"}
    assert expand_prior_review_context(context, catalog) == prior.model_dump(mode="json")
    assert expand_prior_review_context(context, catalog)["questions"][0]["source_warrants"][0]["quote"] == text


def test_equal_matches_choose_deterministic_id(case: CaseRecord) -> None:
    text = "A" * 1536
    evidence = case.evidence[0].model_copy(update={"text": text, "text_sha256": sha256(text.encode()).hexdigest()})
    changed = case.model_copy(update={"evidence": (evidence,)})
    value = intent(changed)
    value["questions"][0]["source_warrants"][0]["quote"] = "A" * 768
    prior = SourceIntentPayload.model_validate(value)
    catalog = build_citation_catalog("source_assessor", changed, changed.views[0])
    candidates = [entry.citation_id for entry in catalog.entries if entry.kind == "source" and entry.quote == "A" * 768]
    assert len(candidates) > 1
    context = project_prior_review_context("source_intent", prior, catalog)
    assert context["payload"]["questions"][0]["source_warrants"] == [{"citation_id": min(candidates)}]
    assert expand_prior_review_context(context, catalog) == prior.model_dump(mode="json")


@pytest.mark.parametrize("role", ["source_intent", "newcomer"])
def test_wrong_role_catalog_rejected(case: CaseRecord, role: Literal["source_intent", "newcomer"]) -> None:
    prior = SourceIntentPayload.model_validate(intent(case))
    catalog = build_citation_catalog("source_assessor", case, case.views[0])
    context = project_prior_review_context("source_intent", prior, catalog)
    wrong = build_citation_catalog(role, case, case.views[0] if role == "newcomer" else None)
    with pytest.raises(ValueError, match="assessor citation catalog"):
        project_prior_review_context("source_intent", prior, wrong)
    with pytest.raises(ValueError, match="assessor citation catalog"):
        expand_prior_review_context(context, wrong)


@pytest.mark.parametrize("field,value", [
    ("schema_version", "prior_review_context.v0"), ("catalog_sha256", "f" * 64),
    ("canonical_sha256", "f" * 64), ("role", "source_assessor"),
])
def test_envelope_versions_and_bindings_are_checked(case: CaseRecord, field: str, value: str) -> None:
    prior = SourceIntentPayload.model_validate(intent(case))
    catalog = build_citation_catalog("source_assessor", case, case.views[0])
    context = project_prior_review_context("source_intent", prior, catalog)
    context[field] = value
    with pytest.raises(ValueError, match="binding changed"):
        expand_prior_review_context(context, catalog)


def test_modified_semantics_and_unknown_reference_fail_roundtrip(case: CaseRecord) -> None:
    prior = SourceIntentPayload.model_validate(intent(case))
    catalog = build_citation_catalog("source_assessor", case, case.views[0])
    context = project_prior_review_context("source_intent", prior, catalog)
    modified = deepcopy(context)
    modified["payload"]["evidence_status"] = "inadequate"
    with pytest.raises(ValueError, match="canonical binding changed"):
        expand_prior_review_context(modified, catalog)
    modified = deepcopy(context)
    modified["payload"]["questions"][0]["source_warrants"] = [{"citation_id": "not-offered"}]
    with pytest.raises(ValueError, match="not offered"):
        expand_prior_review_context(modified, catalog)


def test_repeated_proof_becomes_smaller_without_dropping_prior_data(case: CaseRecord) -> None:
    value = reader(case)
    value["learned"] = [{**deepcopy(value["learned"][0]), "id": f"meaning-{number}"} for number in range(54)]
    prior = NewcomerPayload.model_validate(value)
    catalog = build_citation_catalog("source_assessor", case, case.views[0])
    canonical = prior.model_dump(mode="json")
    context = project_prior_review_context("newcomer", prior, catalog)
    assert len(canonical_bytes(context)) < len(canonical_bytes(canonical)) - 5000
    assert expand_prior_review_context(context, catalog) == canonical


def test_only_assessor_gets_envelopes_and_all_original_context_remains(case: CaseRecord) -> None:
    source = build_source_intent_packet(case)
    newcomer_packet = build_newcomer_packet(case, case.views[0])
    source_before, reader_before = deepcopy(source), deepcopy(newcomer_packet)
    intent_value = SourceIntentPayload.model_validate(intent(case))
    newcomer_value = NewcomerPayload.model_validate(reader(case))
    packet = build_source_assessor_packet(case, case.views[0], intent_value, newcomer_value)
    catalog = build_citation_catalog("source_assessor", case, case.views[0])
    assert packet["eligible_originals"] == source["eligible_originals"]
    assert packet["citation_catalog"] == catalog.packet()
    assert expand_prior_review_context(packet["source_intent"], catalog) == intent_value.model_dump(mode="json")
    assert expand_prior_review_context(packet["newcomer"], catalog) == newcomer_value.model_dump(mode="json")
    assert source == source_before and newcomer_packet == reader_before
    assert "source_intent" not in newcomer_packet and "eligible_originals" not in newcomer_packet
    assert "prior_review_context.v1" not in str(source) + str(newcomer_packet)
    assert build_source_intent_packet(case) == source and build_newcomer_packet(case, case.views[0]) == newcomer_packet

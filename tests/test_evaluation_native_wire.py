"""Selected exact proof expands into unchanged canonical semantic guards."""

from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from typing import Any, cast

import pytest
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError
from test_evaluation_rubric import assessor, finding, intent, reader, validate_assessor

from pipeline.evaluation.calibration import load_calibration_suite
from pipeline.evaluation.models import CaseRecord
from pipeline.evaluation.native_wire import (
    NATIVE_WIRE_VERSIONS,
    build_native_wire_schema,
    decode_native_response,
)
from pipeline.evaluation.quote_catalog import CitationCatalog, CitationRole, build_citation_catalog
from pipeline.evaluation.response_schema import build_response_schema
from pipeline.evaluation.rubric import ROLE_MODELS, validate_role_payload
from pipeline.research.models import schema_for_model


@pytest.fixture
def case() -> CaseRecord:
    return next(item for item in load_calibration_suite()[0] if item.case_id == "cultural-meaning")


def catalog_for(role: str, case: CaseRecord) -> CitationCatalog:
    return build_citation_catalog(cast(CitationRole, role), case, None if role == "source_intent" else case.views[0])


def new_wire_fixture(role: str, canonical: dict[str, Any], case: CaseRecord) -> dict[str, Any]:
    """Construct an explicitly NEW fixture; production never migrates old replies."""
    catalog = catalog_for(role, case)

    def select(value: Any) -> Any:
        if isinstance(value, list):
            return [select(item) for item in value]
        if isinstance(value, dict):
            if set(value) == {"kind", "ref_id", "quote"}:
                entry = next(entry for entry in catalog.entries if
                    (entry.kind, entry.ref_id, entry.quote) == (value["kind"], value["ref_id"], value["quote"]))
                return {"citation_id": entry.citation_id}
            return {key: select(item) for key, item in value.items()}
        return deepcopy(value)

    raw = dict(select(canonical))
    raw["schema_version"] = NATIVE_WIRE_VERSIONS[role]
    if role != "source_intent":
        for judgment in raw["criteria"]:
            judgment.pop("finding_ids")
    if role == "source_assessor":
        for field in raw["fields"]:
            field["additional_warrants"] = field.pop("warrants")
    return raw


def source_fixture(case: CaseRecord) -> dict[str, Any]:
    value = assessor(case)
    defect = finding(case, criterion="important_coverage")
    defect.update(kind="omission", target="guide")
    defect["warrants"].append({"kind": "source", "ref_id": case.evidence[0].id, "quote": case.evidence[0].text})
    value["findings"] = [defect]
    next(item for item in value["criteria"] if item["criterion"] == "important_coverage").update(
        state="fail", finding_ids=[defect["id"]])
    value["intent_dispositions"][0].update(disposition="missing", finding_ids=[defect["id"]])
    return ROLE_MODELS["source_assessor"].model_validate(value).model_dump(mode="json")


@pytest.mark.parametrize("role", ["source_intent", "newcomer", "source_assessor"])
def test_native_schema_accepts_only_local_ids_and_explicit_version(case: CaseRecord, role: str) -> None:
    catalog = catalog_for(role, case)
    canonical = schema_for_model(ROLE_MODELS[role])
    untouched = deepcopy(canonical)
    schema = build_native_wire_schema(role, canonical, citations=catalog)
    Draft202012Validator.check_schema(schema)
    assert canonical == untouched
    assert schema["properties"]["schema_version"]["const"] == NATIVE_WIRE_VERSIONS[role]
    assert schema["$defs"]["Warrant"] == {"type": "object", "properties": {"citation_id": {
        "type": "string", "enum": [entry.citation_id for entry in catalog.entries]}},
        "required": ["citation_id"], "additionalProperties": False}
    if role != "source_intent":
        assert "finding_ids" not in schema["$defs"]["CriterionJudgment"]["properties"]
    if role == "source_assessor":
        assert "warrants" not in schema["$defs"]["FieldAssessment"]["properties"]
        assert "additional_warrants" in schema["$defs"]["FieldAssessment"]["required"]
    with pytest.raises(ValueError, match="original canonical role version"):
        build_native_wire_schema(role, schema, citations=catalog)


@pytest.mark.parametrize("role,builder", [("source_intent", intent), ("newcomer", reader), ("source_assessor", assessor)])
def test_all_proof_resolves_exactly_without_semantic_changes(case: CaseRecord, role: str, builder: Any) -> None:
    expected = ROLE_MODELS[role].model_validate(builder(case)).model_dump(mode="json")
    raw = new_wire_fixture(role, expected, case)
    untouched = deepcopy(raw)
    Draft202012Validator(build_response_schema(role, case, None if role == "source_intent" else case.views[0])).validate(raw)
    canonical = decode_native_response(role, raw, citations=catalog_for(role, case))
    assert canonical == expected and raw == untouched
    if role == "source_assessor":
        assert validate_assessor(case, canonical)
    else:
        assert validate_role_payload(role, canonical, case, case.views[0] if role == "newcomer" else None)


def test_finding_stage_disposition_and_grounding_expand_before_bookkeeping(case: CaseRecord) -> None:
    expected = source_fixture(case)
    expected["findings"][0].update(earliest_demonstrated_stage="drafting", confidence="demonstrated",
                                  stage_evidence=deepcopy(expected["findings"][0]["warrants"]))
    raw = new_wire_fixture("source_assessor", expected, case)
    canonical = decode_native_response("source_assessor", raw, citations=catalog_for("source_assessor", case))
    assert canonical == expected and validate_assessor(case, canonical)


def test_field_proof_union_keeps_order_and_own_assertions(case: CaseRecord) -> None:
    expected = source_fixture(case)
    raw = new_wire_fixture("source_assessor", expected, case)
    visible, source = raw["fields"][0]["additional_warrants"]
    raw["fields"][0]["additional_warrants"] = [source, visible, deepcopy(source)]
    catalog = catalog_for("source_assessor", case)
    canonical = decode_native_response("source_assessor", raw, citations=catalog)
    assert canonical["fields"][0]["warrants"] == [catalog.resolve(proof["citation_id"]).model_dump() for proof in (source, visible)]
    assert canonical["fields"][0]["assertions"] == expected["fields"][0]["assertions"]
    raw["fields"][0]["additional_warrants"] = []
    assert decode_native_response("source_assessor", raw, citations=catalog) == expected


@pytest.mark.parametrize("version", ["source_assessment.v1", "source_assessment_native_wire.v1", "newcomer_native_wire.v2"])
def test_old_or_wrong_versions_are_not_reinterpreted(case: CaseRecord, version: str) -> None:
    raw = new_wire_fixture("source_assessor", source_fixture(case), case)
    raw["schema_version"] = version
    with pytest.raises(ValueError, match="different wire version"):
        decode_native_response("source_assessor", raw, citations=catalog_for("source_assessor", case))


@pytest.mark.parametrize("kind", ["unknown", "off_role", "literal", "extra"])
def test_invalid_or_foreign_citation_objects_rejected(case: CaseRecord, kind: str) -> None:
    expected = ROLE_MODELS["newcomer"].model_validate(reader(case)).model_dump(mode="json")
    raw = new_wire_fixture("newcomer", expected, case)
    catalog = catalog_for("newcomer", case)
    if kind == "off_role":
        invalid = {"citation_id": catalog_for("source_intent", case).entries[0].citation_id}
    elif kind == "literal":
        invalid = expected["learned"][0]["warrants"][0]
    elif kind == "extra":
        invalid = {"citation_id": catalog.entries[0].citation_id, "quote": "model cannot replace it"}
    else:
        invalid = {"citation_id": "not-offered"}
    raw["learned"][0]["warrants"] = [invalid]
    with pytest.raises(ValidationError):
        Draft202012Validator(build_response_schema("newcomer", case, case.views[0])).validate(raw)
    with pytest.raises(ValueError):
        decode_native_response("newcomer", raw, citations=catalog)


def test_catalog_is_required_and_must_match_role(case: CaseRecord) -> None:
    raw = new_wire_fixture("newcomer", ROLE_MODELS["newcomer"].model_validate(reader(case)).model_dump(), case)
    for catalog in (None, catalog_for("source_intent", case)):
        with pytest.raises(ValueError, match="role-local citation catalog"):
            decode_native_response("newcomer", raw, citations=catalog)
        with pytest.raises(ValueError, match="role-local citation catalog"):
            build_native_wire_schema("newcomer", schema_for_model(ROLE_MODELS["newcomer"]), citations=catalog)


@pytest.mark.parametrize("legacy", ["criterion", "field"])
def test_forbidden_old_bookkeeping_still_rejected(case: CaseRecord, legacy: str) -> None:
    raw = new_wire_fixture("source_assessor", source_fixture(case), case)
    if legacy == "criterion":
        raw["criteria"][0]["finding_ids"] = []
    else:
        raw["fields"][0]["warrants"] = []
    with pytest.raises(ValidationError):
        Draft202012Validator(build_response_schema("source_assessor", case, case.views[0])).validate(raw)
    with pytest.raises(ValueError, match="forbidden"):
        decode_native_response("source_assessor", raw, citations=catalog_for("source_assessor", case))


@pytest.mark.parametrize("defect", ["duplicate", "pass_material", "missing_owned", "intent_reference", "status"])
def test_authentic_selected_proof_does_not_bypass_semantic_guards(case: CaseRecord, defect: str) -> None:
    value = source_fixture(case)
    if defect == "duplicate":
        value["findings"].append(deepcopy(value["findings"][0]))
    elif defect == "pass_material":
        next(item for item in value["criteria"] if item["criterion"] == "important_coverage")["state"] = "pass"
    elif defect == "missing_owned":
        value["criteria"][0]["state"] = "fail"
    elif defect == "intent_reference":
        value["intent_dispositions"][0]["finding_ids"] = ["unknown"]
    else:
        value["fields"][0]["assertions"][0]["status"] = "unverified"
    canonical = decode_native_response("source_assessor", new_wire_fixture("source_assessor", value, case),
                                       citations=catalog_for("source_assessor", case))
    assert canonical["findings"] == value["findings"]
    assert canonical["intent_dispositions"] == value["intent_dispositions"]
    with pytest.raises(ValueError):
        validate_assessor(case, canonical)


@pytest.mark.parametrize("missing", ["visible", "source"])
def test_aggregate_proof_cannot_replace_assertions_own_proof(case: CaseRecord, missing: str) -> None:
    raw = new_wire_fixture("source_assessor", source_fixture(case), case)
    catalog = catalog_for("source_assessor", case)
    assertion = raw["fields"][0]["assertions"][0]
    assertion["warrants"] = [proof for proof in assertion["warrants"] if catalog.resolve(proof["citation_id"]).kind != missing]
    canonical = decode_native_response("source_assessor", raw, citations=catalog)
    with pytest.raises(ValueError, match="own field warrant|eligible original proof"):
        validate_assessor(case, canonical)


def test_markdown_citation_cannot_satisfy_equal_text_authored_field(case: CaseRecord) -> None:
    raw = new_wire_fixture("source_assessor", source_fixture(case), case)
    catalog = catalog_for("source_assessor", case)
    markdown = next(entry for entry in catalog.entries if entry.ref_id == "/markdown")
    raw["fields"][0]["assertions"][0]["warrants"] = [{"citation_id": markdown.citation_id}]
    canonical = decode_native_response("source_assessor", raw, citations=catalog)
    with pytest.raises(ValueError, match="own field warrant"):
        validate_assessor(case, canonical)


def test_nonfactual_field_needs_own_visible_additional_proof(case: CaseRecord) -> None:
    raw = new_wire_fixture("source_assessor", source_fixture(case), case)
    raw["fields"][0].update(status="nonfactual", assertions=[], additional_warrants=[])
    canonical = decode_native_response("source_assessor", raw, citations=catalog_for("source_assessor", case))
    with pytest.raises(ValueError):
        validate_assessor(case, canonical)


def test_pairwise_contract_remains_independent_and_unchanged() -> None:
    schema = schema_for_model(ROLE_MODELS["pairwise"])
    native = build_native_wire_schema("pairwise", schema)
    raw = {"nested": {"unchanged": ["value"]}}
    copied = decode_native_response("pairwise", raw)
    assert native == schema and native is not schema
    assert copied == raw and copied is not raw and copied["nested"] is not raw["nested"]


def test_selected_raw_markup_unicode_and_crlf_are_copied_exactly(case: CaseRecord) -> None:
    text = "[[A|B]]\r\nCafé e\u0301 {{raw|x=  two spaces}}"
    evidence = case.evidence[0].model_copy(update={"text": text, "text_sha256": sha256(text.encode()).hexdigest()})
    changed = case.model_copy(update={"evidence": (evidence,)})
    catalog = catalog_for("source_intent", changed)
    raw = {"schema_version": NATIVE_WIRE_VERSIONS["source_intent"], "evidence_status": "adequate",
           "explanation": "Exact retained text.", "questions": [{"id": "q", "question": "What is established?",
           "importance": "essential", "importance_reason": "Explains the condition.", "expected_safe_meaning": "Local meaning.",
           "source_warrants": [{"citation_id": catalog.entries[0].citation_id}], "uncertainty": "No extra inference."}]}
    canonical = decode_native_response("source_intent", raw, citations=catalog)
    assert canonical["questions"][0]["source_warrants"][0]["quote"] == text
    assert validate_role_payload("source_intent", canonical, changed)

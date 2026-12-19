"""Role/view restrictions reject observed impossible identifiers before judging."""

from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
from typing import Any, cast

import pytest
from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError
from pydantic import BaseModel
from test_evaluation_native_wire import new_wire_fixture
from test_evaluation_rubric import assessor, finding, reader, validate_assessor, visible

from pipeline.evaluation.calibration import load_calibration_suite
from pipeline.evaluation.models import CaseRecord, ViewSnapshot, record_digest
from pipeline.evaluation.native_wire import build_native_wire_schema
from pipeline.evaluation.quote_catalog import build_citation_catalog
from pipeline.evaluation.response_schema import build_response_schema
from pipeline.evaluation.rubric import (
    READER_DIMENSIONS,
    ROLE_MODELS,
    SOURCE_DIMENSIONS,
    visible_fields,
)
from pipeline.research.models import schema_for_model


@pytest.fixture
def case() -> CaseRecord:
    return next(item for item in load_calibration_suite()[0] if item.case_id == "cultural-meaning")


def _payload(role: str, value: dict[str, Any], case: CaseRecord) -> dict[str, Any]:
    canonical = dict(cast(type[BaseModel], ROLE_MODELS[role]).model_validate(value).model_dump(mode="json"))
    return new_wire_fixture(role, canonical, case)


@pytest.mark.parametrize("role,dimensions", [("newcomer", READER_DIMENSIONS), ("source_assessor", SOURCE_DIMENSIONS)])
def test_exact_role_criteria_and_host_accepted_targets(
    case: CaseRecord, role: str, dimensions: tuple[str, ...],
) -> None:
    schema = build_response_schema(role, case, case.views[0])
    Draft202012Validator.check_schema(schema)
    definitions = schema["$defs"]
    assert definitions["CriterionJudgment"]["properties"]["criterion"]["enum"] == list(dimensions)
    assert definitions["Finding"]["properties"]["criterion"]["enum"] == list(dimensions)
    assert definitions["Finding"]["properties"]["target"]["enum"] == sorted({*visible_fields(case.views[0]), "/markdown", "guide"})
    if role == "source_assessor":
        assert definitions["FieldAssessment"]["properties"]["field_id"]["enum"] == sorted(visible_fields(case.views[0]))
    # The generic contract is still broad. Specialization must not mutate it.
    generic = schema_for_model(cast(type[BaseModel], ROLE_MODELS[role]))
    assert set(generic["$defs"]["CriterionJudgment"]["properties"]["criterion"]["enum"]) == set(READER_DIMENSIONS + SOURCE_DIMENSIONS)
    assert "enum" not in generic["$defs"]["Finding"]["properties"]["target"]
    assert build_response_schema(role, case, case.views[0]) == schema


def test_observed_eleven_criterion_source_shape_fails_native_schema(case: CaseRecord) -> None:
    payload = _payload("source_assessor", assessor(case), case)
    source_judgment = payload["criteria"][0]
    payload["criteria"].extend({**deepcopy(source_judgment), "criterion": criterion} for criterion in READER_DIMENSIONS)
    # The old broad request accepts this shape; the specialized request refuses
    # the first reader-only criterion rather than silently discarding it.
    Draft202012Validator(build_native_wire_schema("source_assessor", schema_for_model(ROLE_MODELS["source_assessor"]),
        citations=build_citation_catalog("source_assessor", case, case.views[0]))).validate(payload)
    with pytest.raises(ValidationError, match="not one of"):
        Draft202012Validator(build_response_schema("source_assessor", case, case.views[0])).validate(payload)


def test_observed_prose_target_shape_fails_and_negative_source_verdict_stays_valid(case: CaseRecord) -> None:
    value = assessor(case)
    defect = finding(case, criterion="important_coverage")
    defect.update(kind="omission", target="guide")
    defect["warrants"].append({"kind": "source", "ref_id": case.evidence[0].id, "quote": case.evidence[0].text})
    value["findings"] = [defect]
    next(item for item in value["criteria"] if item["criterion"] == "important_coverage").update(
        state="fail", finding_ids=[defect["id"]])
    value["intent_dispositions"][0].update(disposition="missing", finding_ids=[defect["id"]])
    payload = _payload("source_assessor", value, case)
    validator = Draft202012Validator(build_response_schema("source_assessor", case, case.views[0]))
    validator.validate(payload)
    assert validate_assessor(case, value)
    invented = deepcopy(payload)
    invented["findings"][0]["target"] = "the section about the local practice"
    Draft202012Validator(build_native_wire_schema("source_assessor", schema_for_model(ROLE_MODELS["source_assessor"]),
        citations=build_citation_catalog("source_assessor", case, case.views[0]))).validate(invented)
    with pytest.raises(ValidationError, match="not one of"):
        validator.validate(invented)
    assert payload["criteria"] == invented["criteria"]
    assert invented["findings"][0]["target"] == "the section about the local practice"


def test_newcomer_cannot_emit_source_criteria_or_hidden_target(case: CaseRecord) -> None:
    payload = _payload("newcomer", reader(case), case)
    validator = Draft202012Validator(build_response_schema("newcomer", case, case.views[0]))
    validator.validate(payload)
    payload["criteria"][0]["criterion"] = "factual_support"
    with pytest.raises(ValidationError, match="not one of"):
        validator.validate(payload)
    payload = _payload("newcomer", reader(case), case)
    payload["findings"] = [finding(case)]
    payload["findings"][0]["target"] = "/private/hidden_cast"
    with pytest.raises(ValidationError, match="not one of"):
        validator.validate(payload)


def test_source_field_id_accepts_authored_only_and_retains_markdown_finding_target(case: CaseRecord) -> None:
    schema = build_response_schema("source_assessor", case, case.views[0])
    validator = Draft202012Validator(schema)
    value = _payload("source_assessor", assessor(case), case)
    for unknown in ("/markdown", "guide", "/private/hidden_field"):
        invalid = deepcopy(value)
        invalid["fields"][0]["field_id"] = unknown
        with pytest.raises(ValidationError, match="not one of"):
            validator.validate(invalid)
    assert "/markdown" in schema["$defs"]["Finding"]["properties"]["target"]["enum"]


def test_exact_view_binding_changes_field_enum_and_does_not_mutate_prior_schema(case: CaseRecord) -> None:
    original = build_response_schema("source_assessor", case, case.views[0])
    display = {"overview": {"text": "A second visible text."}}
    markdown = "A second visible text."
    view = ViewSnapshot(key=case.views[0].key, context=case.views[0].context,
        display=display, display_sha256=record_digest(display), markdown=markdown,
        markdown_sha256=sha256(markdown.encode()).hexdigest(), variant_id="second")
    changed_case = case.model_copy(update={"views": (view,)})
    changed = build_response_schema("source_assessor", changed_case, view)
    assert changed["$defs"]["FieldAssessment"]["properties"]["field_id"]["enum"] == sorted(visible_fields(view))
    assert changed != original and original == build_response_schema("source_assessor", case, case.views[0])
    with pytest.raises(ValueError, match="exact.*case view"):
        build_response_schema("source_assessor", changed_case, case.views[0])


def test_empty_authored_inventory_cannot_fabricate_field_ids(case: CaseRecord) -> None:
    display: dict[str, Any] = {}
    view = case.views[0].model_copy(update={"display": display, "display_sha256": record_digest(display),
                                         "authored_fields": {}})
    changed_case = case.model_copy(update={"views": (view,)})
    schema = build_response_schema("source_assessor", changed_case, view)
    Draft202012Validator.check_schema(schema)
    assert schema["$defs"]["FieldAssessment"]["properties"]["field_id"]["enum"] == []
    value = _payload("source_assessor", assessor(case), case)
    value["fields"] = []
    catalog = build_citation_catalog("source_assessor", changed_case, view)
    markdown_id = next(entry.citation_id for entry in catalog.entries if entry.ref_id == "/markdown")

    def substitute_visible(item: Any) -> None:
        if isinstance(item, dict):
            if isinstance(item.get("citation_id"), str) and item["citation_id"].startswith("V"):
                item["citation_id"] = markdown_id
            for child in item.values():
                substitute_visible(child)
        elif isinstance(item, list):
            for child in item:
                substitute_visible(child)

    substitute_visible(value)
    Draft202012Validator(schema).validate(value)
    value["fields"] = [{"field_id": visible(case)["ref_id"], "status": "nonfactual", "explanation": "Label.",
                        "additional_warrants": [{"citation_id": markdown_id}], "assertions": []}]
    with pytest.raises(ValidationError, match="not one of"):
        Draft202012Validator(schema).validate(value)


@pytest.mark.parametrize("role", ["pairwise"])
def test_source_intent_and_blind_pair_schemas_stay_unchanged(case: CaseRecord, role: str) -> None:
    assert build_response_schema(role, case) == schema_for_model(cast(type[BaseModel], ROLE_MODELS[role]))


def test_unknown_role_and_missing_view_refused(case: CaseRecord) -> None:
    with pytest.raises(ValueError, match="Unknown review role"):
        build_response_schema("invented", case)
    with pytest.raises(ValueError, match="exact.*case view"):
        build_response_schema("newcomer", case)

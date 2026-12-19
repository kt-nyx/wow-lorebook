"""Independent AAG checks: private source checking and public-only reading."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from pipeline.aag.contracts import (
    AagAdjudication,
    AagCandidate,
    AagFactAssessment,
    AagFactAssessmentV2,
    AagReaderAssessment,
    AagReaderAssessmentV2,
    AagReaderGrade,
    AagSafetyContext,
    AagSourceCriterionV2,
    AagTask,
    Assessment,
    fact_assessment_type,
    native_schema,
    reader_assessment_type,
)
from pipeline.aag.prompts import policy_record


def reader_request(task: AagTask, candidate: AagCandidate) -> dict[str, Any]:
    return {"instructions": policy_record(task.purpose_policy)["reader"],
            "payload": {"name": task.subject.name, "kind": task.subject.kind,
                        "text": candidate.text},
            "output_schema": native_schema(reader_assessment_type(task.purpose_policy))}


def checker_request(task: AagTask, safety_context: AagSafetyContext,
        candidate: AagCandidate, *, source_events: Sequence[dict[str, Any]] = ()) -> dict[str, Any]:
    return {"instructions": policy_record(task.purpose_policy)["checker"],
            "payload": {"task": task.model_dump(mode="json"),
                        "safety_context": safety_context.model_dump(mode="json"),
                        "candidate": candidate.model_dump(mode="json"),
                        "observed_source_events": list(source_events)},
            "output_schema": native_schema(fact_assessment_type(task.purpose_policy))}


def adjudicator_request(task: AagTask, safety_context: AagSafetyContext,
        candidate: AagCandidate, finding: dict[str, Any], dispute: dict[str, Any]) -> dict[str, Any]:
    return {"instructions": policy_record(task.purpose_policy)["adjudicator"],
            "payload": {"task": task.model_dump(mode="json"),
                        "safety_context": safety_context.model_dump(mode="json"),
                        "candidate": candidate.model_dump(mode="json"),
                        "finding": finding, "dispute": dispute},
            "output_schema": native_schema(AagAdjudication)}


def validate_assessment(assessment: Assessment,
        candidate: AagCandidate) -> None:
    if candidate.text is None:
        raise ValueError("A null AAG candidate cannot be reviewed")
    for name in type(assessment.criteria).model_fields:
        criterion = getattr(assessment.criteria, name)
        if criterion.visible_quote and criterion.visible_quote not in candidate.text:
            raise ValueError(f"{name}: reviewer quote is not exact public text")
        if criterion.state in {"fail", "not_evaluable"}:
            change = (criterion.required_change if isinstance(criterion, AagReaderGrade) else
                      criterion.required_constraint if isinstance(criterion, AagSourceCriterionV2) else criterion.correction)
            if not criterion.visible_quote or not (change or "").strip():
                raise ValueError(f"{name}: a material finding needs exact public words and a focused correction")
        if isinstance(assessment, (AagReaderAssessment, AagReaderAssessmentV2)) and criterion.state == "not_applicable":
            raise ValueError("All AAG reader criteria apply")
        if criterion.state == "pass" and not criterion.visible_quote:
            raise ValueError(f"{name}: a positive judgment needs the actual public words")
    if isinstance(assessment, (AagFactAssessment, AagFactAssessmentV2)):
        support = assessment.criteria.factual_support
        if support.state == "pass" and not assessment.source_account:
            raise ValueError("Factual support pass needs a substantive independent source account")
        if isinstance(assessment, AagFactAssessmentV2):
            v2_support = assessment.criteria.factual_support
            if v2_support.state == "pass" and v2_support.evidence_basis not in {"direct_source", "grounded_inference"}:
                raise ValueError("Factual support pass needs direct or grounded inferential evidence")
            if assessment.criteria.representative_scope.state == "not_applicable":
                raise ValueError("representative_scope applies to every nonempty public description")
        for name in ("factual_support", "depiction_scope", "in_world"):
            if getattr(assessment.criteria, name).state == "not_applicable":
                raise ValueError(f"{name} applies to every nonempty public description")


def findings(assessment: Assessment, *, role: str,
        candidate_id: str) -> list[dict[str, Any]]:
    result = []
    for key in type(assessment.criteria).model_fields:
        criterion = getattr(assessment.criteria, key)
        if criterion.state in {"fail", "not_evaluable"}:
            result.append({"id": f"{candidate_id}.{role}.{key}", "role": role,
                           "criterion": key, **criterion.model_dump(mode="json"),
                           **({"state": criterion.state} if isinstance(criterion, AagReaderGrade) else {})})
    return result


def assessment_passes(assessment: Assessment,
        *, role: str, candidate_id: str, adjudications: Sequence[AagAdjudication] = ()) -> bool:
    rejected = {item.finding_id for item in adjudications if item.decision == "reject"}
    return all(item["id"] in rejected for item in findings(assessment, role=role, candidate_id=candidate_id))

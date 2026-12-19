"""Evidence-bearing semantic contracts for development review.

These checks establish identity, quotation and consistency, not entailment: a
model can quote real words and still misunderstand them. The private assessor
therefore records whether the newcomer actually learned each claimed meaning.
"""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import Field

from pipeline.evaluation.criteria import CRITERION_DEFINITIONS
from pipeline.evaluation.models import CaseRecord, ReviewModel, Text, ViewSnapshot, record_digest
from pipeline.evaluation.policy import PUBLIC_CONTENT_POLICY
from pipeline.research.guide_review import _reader_fields

READER_DIMENSIONS = (
    "section_purposes", "standalone_history", "causal_story", "introductions",
    "major_story_focus", "in_world_voice", "card_usefulness", "disclosure_surface",
)
SOURCE_DIMENSIONS = ("factual_support", "important_coverage", "local_timing")
Criterion = Literal[
    "section_purposes", "standalone_history", "causal_story", "introductions",
    "major_story_focus", "in_world_voice", "card_usefulness", "disclosure_surface",
    "factual_support", "important_coverage", "local_timing",
]
State = Literal["pass", "fail", "not_evaluable", "not_applicable"]


class Warrant(ReviewModel):
    kind: Literal["visible", "source"]
    ref_id: Text
    quote: Text


class Finding(ReviewModel):
    id: Text
    criterion: Criterion
    target: Text
    kind: Literal["incorrect_claim", "omission", "confusion", "disclosure", "style", "uncertainty"]
    materiality: Literal["material", "minor", "optional", "unverified"]
    claim_or_missing_relationship: Text
    warrants: list[Warrant] = Field(min_length=1)
    reader_effect: Text
    earliest_demonstrated_stage: Literal[
        "research", "selection", "planning", "drafting", "projection", "evaluation", "unknown",
    ]
    confidence: Literal["demonstrated", "plausible", "unknown"]
    stage_evidence: list[Warrant]
    correction_stage: Literal[
        "research", "selection", "planning", "drafting", "projection", "evaluation", "unknown",
    ]
    proposed_correction: Text
    preserved_meaning: Text
    uncertainty_or_counterevidence: Text


class CriterionJudgment(ReviewModel):
    criterion: Criterion
    state: State
    explanation: Text
    warrants: list[Warrant]
    finding_ids: list[Text]


class IntentQuestion(ReviewModel):
    id: Text
    question: Text
    importance: Literal["essential", "contextual"]
    importance_reason: Text
    expected_safe_meaning: Text
    source_warrants: list[Warrant] = Field(min_length=1)
    uncertainty: Text


class SourceIntentPayload(ReviewModel):
    schema_version: Literal["source_intent.v1"] = "source_intent.v1"
    evidence_status: Literal["adequate", "inadequate"]
    explanation: Text
    questions: list[IntentQuestion]


class LearnedProposition(ReviewModel):
    id: Text
    meaning: Text
    warrants: list[Warrant] = Field(min_length=1)


class NewcomerPayload(ReviewModel):
    schema_version: Literal["newcomer_assessment.v1"] = "newcomer_assessment.v1"
    criteria: list[CriterionJudgment]
    learned: list[LearnedProposition]
    findings: list[Finding]


class ClaimAssessment(ReviewModel):
    claim: Text
    status: Literal["supported", "contradicted", "unverified"]
    explanation: Text
    warrants: list[Warrant] = Field(min_length=1)


class FieldAssessment(ReviewModel):
    field_id: Text
    status: Literal["supported", "contradicted", "unverified", "nonfactual"]
    explanation: Text
    warrants: list[Warrant] = Field(min_length=1)
    assertions: list[ClaimAssessment]


class IntentDisposition(ReviewModel):
    question_id: Text
    disposition: Literal["covered", "missing", "incidental", "unsafe", "unproved", "disputed"]
    explanation: Text
    warrants: list[Warrant] = Field(min_length=1)
    finding_ids: list[Text]


class ReaderGrounding(ReviewModel):
    proposition_id: Text
    status: Literal["taught", "outside_text", "wrong", "not_evaluable"]
    explanation: Text
    warrants: list[Warrant] = Field(min_length=1)


class SourceAssessmentPayload(ReviewModel):
    schema_version: Literal["source_assessment.v1"] = "source_assessment.v1"
    criteria: list[CriterionJudgment]
    fields: list[FieldAssessment]
    intent_dispositions: list[IntentDisposition]
    reader_grounding: list[ReaderGrounding]
    findings: list[Finding]


class PairwiseDecision(ReviewModel):
    criterion: Literal["clarity", "focus", "voice", "apparent_understanding"]
    preference: Literal["A", "B", "tie", "not_evaluable"]
    explanation: Text
    warrants: list[Warrant]


class PairwisePayload(ReviewModel):
    schema_version: Literal["blind_pair_assessment.v1"] = "blind_pair_assessment.v1"
    decisions: list[PairwiseDecision]


ROLE_MODELS: dict[str, type[ReviewModel]] = {
    "source_intent": SourceIntentPayload, "newcomer": NewcomerPayload,
    "source_assessor": SourceAssessmentPayload, "pairwise": PairwisePayload,
}


def visible_fields(view: ViewSnapshot) -> dict[str, str]:
    """Use the same projected text inventory as existing reader review.

    An archived manuscript inventory must never introduce a hidden field. The
    Markdown is also supplied verbatim but is not an extra authored field.
    """
    fields = {item["key"]: item["text"] for item in _reader_fields(view.display)}
    if view.authored_fields and view.authored_fields != fields:
        raise ValueError("Authored fields differ from the exact visible projection")
    return fields


def applicable_criteria(case: CaseRecord, role: str) -> dict[str, str | None]:
    """The host, rather than a judge, fixes exemptions before dispatch."""
    dimensions = READER_DIMENSIONS if role == "newcomer" else SOURCE_DIMENSIONS
    result: dict[str, str | None] = dict.fromkeys(dimensions)
    if role == "newcomer":
        if case.scope != "complete_guide":
            result["card_usefulness"] = "Entry cards and functional delivery are outside this prose scope."
        if case.scope == "focused_excerpt":
            result["standalone_history"] = "This deliberately bounded excerpt is not a whole History."
    return result


def eligible_sources(case: CaseRecord) -> dict[str, str]:
    return {
        item.id: item.text for item in case.evidence
        if item.eligible_for_factual_pass or (
            case.classification == "fictional_calibration" and item.kind == "synthetic"
            and item.verification == "synthetic_fixture"
        )
    }


def _unique(values: list[str], label: str) -> None:
    if len(values) != len(set(values)):
        raise ValueError(f"Duplicate {label}")


def _has(warrants: list[Warrant], kind: str) -> bool:
    return any(w.kind == kind for w in warrants)


def _warrants(warrants: list[Warrant], fields: dict[str, str], sources: dict[str, str], *, reader: bool) -> None:
    invalid: list[dict[str, str]] = []
    for warrant in warrants:
        if reader and warrant.kind != "visible":
            raise ValueError("Newcomer may cite visible text only")
        texts = fields if warrant.kind == "visible" else sources
        if warrant.ref_id not in texts or warrant.quote not in texts[warrant.ref_id]:
            detail = {"kind": warrant.kind, "ref_id": warrant.ref_id, "quote": warrant.quote,
                      "reason": "unknown_reference" if warrant.ref_id not in texts else "not_contiguous_original_text"}
            if detail not in invalid:
                invalid.append(detail)
    if invalid:
        # Repair feedback stays in private attempts and contains only values
        # already supplied by this role, never an answer or hidden source text.
        raise ValueError("Warrant has an unknown reference or invented quote: " +
                         json.dumps({"invalid_warrants": invalid}, ensure_ascii=False, sort_keys=True))


def _all_warrants(value: Any) -> list[Warrant]:
    if isinstance(value, Warrant):
        return [value]
    if isinstance(value, ReviewModel):
        return [w for name in type(value).model_fields for w in _all_warrants(getattr(value, name))]
    if isinstance(value, list):
        return [w for child in value for w in _all_warrants(child)]
    return []


def _criteria(payload: NewcomerPayload | SourceAssessmentPayload, case: CaseRecord, role: str,
              fields: dict[str, str], sources: dict[str, str]) -> dict[str, CriterionJudgment]:
    _unique([finding.id for finding in payload.findings], "finding IDs")
    _unique([item.criterion for item in payload.criteria], "criterion judgments")
    applicable = applicable_criteria(case, role)
    judgments: dict[str, CriterionJudgment] = {item.criterion: item for item in payload.criteria}
    if judgments.keys() != applicable.keys():
        raise ValueError("Judgments must cover exactly the host-defined role criteria")
    findings = {finding.id: finding for finding in payload.findings}
    for finding in payload.findings:
        if finding.criterion not in applicable:
            raise ValueError("Finding belongs to another role's criterion")
        if finding.target != "guide" and finding.target not in fields:
            raise ValueError("Finding targets an unknown or hidden field")
        if finding.target == "guide" and finding.kind != "omission":
            raise ValueError("Whole-guide target is reserved for a precise omission")
        if finding.kind == "omission" and role == "source_assessor" and not _has(finding.warrants, "source"):
            raise ValueError("A source omission needs original proof")
        if finding.confidence == "demonstrated" and finding.earliest_demonstrated_stage != "unknown":
            if not finding.stage_evidence:
                raise ValueError("A demonstrated stage needs evidence")
        elif finding.earliest_demonstrated_stage != "unknown":
            raise ValueError("A plausible cause must not be labeled a demonstrated failing stage")
    for criterion, item in judgments.items():
        exemption = applicable[criterion]
        if (item.state == "not_applicable") != (exemption is not None):
            raise ValueError("Criterion applicability is fixed by the host scope")
        _unique(item.finding_ids, "criterion finding references")
        for finding_id in item.finding_ids:
            if finding_id not in findings or findings[finding_id].criterion != criterion:
                raise ValueError("Unknown or mismatched criterion finding")
        blocking = {"material"} if role == "newcomer" else {"material", "minor"}
        if item.state == "pass":
            if not _has(item.warrants, "visible"):
                raise ValueError("A pass needs positive visible-text evidence")
            if role == "source_assessor" and not _has(item.warrants, "source"):
                raise ValueError("A source pass needs eligible original evidence")
            if any(findings[f].materiality in blocking for f in item.finding_ids):
                raise ValueError("An actionable unresolved finding contradicts a pass")
        if item.state == "fail":
            if not any(findings[f].materiality in blocking for f in item.finding_ids):
                raise ValueError("Failure needs an actionable finding; newcomer failure needs material reader harm")
            if role == "source_assessor" and not any(
                findings[f].materiality in blocking and _has(findings[f].warrants, "source")
                for f in item.finding_ids
            ):
                raise ValueError("Source failure needs a source-backed correction, not merely unavailable evidence")
    for finding in payload.findings:
        judgment = judgments[finding.criterion]
        if finding.id not in judgment.finding_ids:
            raise ValueError("Every finding must be referenced by its criterion")
        if judgment.state == "not_applicable":
            raise ValueError("Excluded work cannot carry a defect finding")
    _warrants(_all_warrants(payload), fields, sources, reader=role == "newcomer")
    return judgments


def validate_role_payload(role: str, payload: Any, case: CaseRecord,
                          view: ViewSnapshot | None = None,
                          intent: SourceIntentPayload | None = None,
                          newcomer: NewcomerPayload | None = None) -> ReviewModel:
    """Parse and check a completed response; invalid results are never auto-passed."""
    if role not in ROLE_MODELS or role == "pairwise":
        raise ValueError("Use validate_pairwise_payload for an exact blind pair")
    model = ROLE_MODELS[role]
    result = model.model_validate(payload.model_dump() if isinstance(payload, ReviewModel) else payload)
    sources = eligible_sources(case)
    if isinstance(result, SourceIntentPayload):
        _unique([question.id for question in result.questions], "intent question IDs")
        _warrants(_all_warrants(result), {}, sources, reader=False)
        for question in result.questions:
            if any(w.kind != "source" for w in question.source_warrants):
                raise ValueError("Source intent is source-only")
        if result.evidence_status == "adequate" and (
            not sources or not result.questions or not case.private_metadata.get("opening_frame")
        ):
            raise ValueError("Adequate intent needs eligible originals, checked opening and important questions")
        return result
    if view is None or view not in case.views:
        raise ValueError("Assessment requires an exact case view")
    fields = visible_fields(view)
    quote_fields = {**fields, "/markdown": view.markdown}
    if isinstance(result, NewcomerPayload):
        _criteria(result, case, role, quote_fields, sources)
        _unique([item.id for item in result.learned], "learned proposition IDs")
        if any(item.state == "pass" for item in result.criteria) and not result.learned:
            raise ValueError("A positive newcomer assessment needs warranted learned meanings")
        return result
    assert isinstance(result, SourceAssessmentPayload)
    if intent is None or newcomer is None:
        raise ValueError("Source assessment requires frozen intent and newcomer output")
    validate_role_payload("source_intent", intent, case)
    validate_role_payload("newcomer", newcomer, case, view)
    judgments = _criteria(result, case, role, quote_fields, sources)
    _unique([item.field_id for item in result.fields], "field assessments")
    if {item.field_id for item in result.fields} != fields.keys():
        raise ValueError("Factual assessment must account for every declared visible authored field")
    for item in result.fields:
        if not any(w.kind == "visible" and w.ref_id == item.field_id for w in item.warrants):
            raise ValueError("Field assessment needs its own visible warrant")
        if item.status == "nonfactual":
            if item.assertions:
                raise ValueError("Nonfactual fields cannot contain factual assertions")
        elif not item.assertions:
            raise ValueError("Factual fields need checked assertions, not an empty pass")
        for assertion in item.assertions:
            if not any(w.kind == "visible" and w.ref_id == item.field_id for w in assertion.warrants):
                raise ValueError("Claim assessment needs its own field warrant")
            if assertion.status in {"supported", "contradicted"} and not _has(assertion.warrants, "source"):
                raise ValueError("Checked support/contradiction needs eligible original proof")
        statuses = {assertion.status for assertion in item.assertions}
        if item.status == "supported" and (statuses != {"supported"} or not _has(item.warrants, "source")):
            raise ValueError("Supported field must account for all assertions with original evidence")
        if item.status == "contradicted" and "contradicted" not in statuses:
            raise ValueError("Contradicted field needs a contradicted assertion")
        if item.status == "unverified" and "unverified" not in statuses:
            raise ValueError("Unverified field needs an unverified assertion")
    factual = judgments["factual_support"]
    if factual.state == "pass" and (not fields or any(f.status not in {"supported", "nonfactual"} for f in result.fields)):
        raise ValueError("Factual pass cannot leave a visible field unchecked or unsupported")
    if any(f.status == "unverified" for f in result.fields) and factual.state == "pass":
        raise ValueError("Unavailable factual evidence is not a pass")
    if factual.state == "fail" and not any(f.status == "contradicted" for f in result.fields):
        raise ValueError("Missing factual evidence is not_evaluable, not a false-fact verdict")
    questions = {question.id: question for question in intent.questions}
    _unique([item.question_id for item in result.intent_dispositions], "intent dispositions")
    if {item.question_id for item in result.intent_dispositions} != questions.keys():
        raise ValueError("Every source-intent question needs an explicit disposition")
    findings = {finding.id: finding for finding in result.findings}
    for disposition in result.intent_dispositions:
        if not _has(disposition.warrants, "source"):
            raise ValueError("Importance disposition needs eligible original proof")
        if disposition.disposition == "covered" and not _has(disposition.warrants, "visible"):
            raise ValueError("Covered intent needs visible text that teaches the safe meaning")
        for finding_id in disposition.finding_ids:
            if finding_id not in findings or findings[finding_id].criterion != "important_coverage":
                raise ValueError("Intent disposition references an unknown coverage finding")
        if disposition.disposition == "missing" and questions[disposition.question_id].importance == "essential":
            if not any(findings[f].materiality == "material" for f in disposition.finding_ids):
                raise ValueError("A missing essential meaning needs a material coverage finding")
    coverage = judgments["important_coverage"]
    if coverage.state == "pass":
        essential = [item for item in result.intent_dispositions if questions[item.question_id].importance == "essential"]
        if (intent.evidence_status != "adequate" or not any(item.disposition == "covered" for item in essential)
                or any(item.disposition in {"missing", "disputed", "unproved"} for item in essential)):
            raise ValueError("Coverage pass needs supported essential coverage and no unresolved essential disagreement")
    if judgments["local_timing"].state != "not_evaluable" and not case.private_metadata.get("opening_frame"):
        raise ValueError("Local timing is not_evaluable without the checked opening frame")
    _unique([item.proposition_id for item in result.reader_grounding], "reader grounding")
    if {item.proposition_id for item in result.reader_grounding} != {item.id for item in newcomer.learned}:
        raise ValueError("Every volunteered reader proposition needs grounding")
    for grounding in result.reader_grounding:
        if grounding.status == "taught" and not (_has(grounding.warrants, "visible") and _has(grounding.warrants, "source")):
            raise ValueError("Taught meaning requires visible teaching and original support")
        if grounding.status == "wrong" and not _has(grounding.warrants, "source"):
            raise ValueError("Calling a learned meaning wrong requires original proof")
    return result


def validate_pairwise_payload(payload: Any, view_a: ViewSnapshot, view_b: ViewSnapshot) -> PairwisePayload:
    result = PairwisePayload.model_validate(payload.model_dump() if isinstance(payload, ReviewModel) else payload)
    if {item.criterion for item in result.decisions} != {"clarity", "focus", "voice", "apparent_understanding"}:
        raise ValueError("Blind pair must cover exactly its visible-text criteria")
    _unique([item.criterion for item in result.decisions], "pair decisions")
    fields = {f"{label}:{key}": text for label, view in (("A", view_a), ("B", view_b))
              for key, text in {**visible_fields(view), "/markdown": view.markdown}.items()}
    _warrants(_all_warrants(result), fields, {}, reader=True)
    for decision in result.decisions:
        if decision.preference != "not_evaluable":
            labels = {w.ref_id.split(":", 1)[0] for w in decision.warrants}
            if labels != {"A", "B"}:
                raise ValueError("Pair preference, including tie, needs evidence from both texts")
    return result


def swapped_pair_consistency(first: PairwisePayload, swapped: PairwisePayload) -> dict[str, str]:
    """Preserve order disagreement as uncertainty instead of inventing a win."""
    other = {item.criterion: item.preference for item in swapped.decisions}
    reverse = {"A": "B", "B": "A", "tie": "tie", "not_evaluable": "not_evaluable"}
    return {item.criterion: (item.preference if reverse[other[item.criterion]] == item.preference else "uncertain")
            for item in first.decisions}


RUBRIC_VERSION = "guide_development_review.v7"
RUBRIC_SHA256 = record_digest({
    "version": RUBRIC_VERSION,
    "schemas": {role: model.model_json_schema() for role, model in ROLE_MODELS.items()},
    "reader_dimensions": READER_DIMENSIONS, "source_dimensions": SOURCE_DIMENSIONS,
    "criterion_definitions": CRITERION_DEFINITIONS,
    "public_content_policy": PUBLIC_CONTENT_POLICY,
    "policy": "positive-warrants;private-intent;all-reader-propositions;all-visible-fields;material-reader-harm",
})

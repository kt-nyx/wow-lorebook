"""Owner identity and exact assessment continuity, without prose matching."""
from copy import deepcopy
from dataclasses import replace

import pytest

from pipeline.research.guide_question_dependencies import (
    _QUESTION_ASSESSMENT_CAPABILITY,
    AcceptedQuestionAssessment,
    IndependentQuestionAssessment,
    OwnerQuestionAssessment,
    OwnerQuestionRef,
    PlanQuestionDependency,
    independent_field_blockers,
    resolve_plan_question_dependencies,
    validate_owner_question_assessment,
)
from pipeline.research.models import Question
from pipeline.research.runtime import digest


def case():
    original = Question(key="earlier-purpose", question="What was the original purpose?",
        affected_keys=["old-foundation"], material=True, status="open", evidence_ids=["original-1"],
        next_discriminating_source_or_null="Read the charter.", resolution_or_null=None)
    answered = original.model_copy(update={"status": "resolved", "evidence_ids": ["original-1", "charter"],
        "resolution_or_null": "The charter establishes a refuge."})
    reference = OwnerQuestionRef(owner="basis", key=original.key,
        question_sha256=digest(original.model_dump(mode="json")))
    dependency = PlanQuestionDependency(key="history-origin", question_ref=reference,
        dependent_keys=("history-foundation",))
    return original, answered, reference, dependency


def test_exact_answer_resolves_only_its_link_and_field_footprint():
    original, answered, reference, dependency = case()
    identity = (reference.owner, reference.key)
    kwargs = dict(origin_questions={identity: original}, current_questions={identity: original})
    assert resolve_plan_question_dependencies([dependency], **kwargs) == (dependency,)
    assert independent_field_blockers([dependency], ["story-invitation"], **kwargs) == ()
    assert independent_field_blockers([dependency], ["history-foundation"], **kwargs) == (dependency,)
    kwargs["current_questions"] = {identity: answered}
    assert resolve_plan_question_dependencies([dependency], **kwargs) == ()
    assert original.status == "open" and original.evidence_ids == ["original-1"]


@pytest.mark.parametrize("defect", ["owner", "key", "revision", "missing", "text", "scope", "evidence", "materiality"])
def test_unlinked_similar_text_and_wrong_or_changed_versions_do_not_clear_blockers(defect):
    original, answered, reference, dependency = case()
    origins, current = {("basis", original.key): original}, {("basis", original.key): answered}
    if defect in {"owner", "key", "revision"}:
        field, value = {"owner": ("owner", "entries"), "key": ("key", "another-key"),
                        "revision": ("question_sha256", "0" * 64)}[defect]
        dependency = dependency.model_copy(update={"question_ref": reference.model_copy(update={field: value})})
    elif defect == "missing":
        current = {}
    else:
        value = deepcopy(answered)
        if defect == "text":
            value.question = "What was its earlier purpose?"
        elif defect == "scope":
            value.affected_keys = ["another-account"]
        elif defect == "evidence":
            value.evidence_ids = ["charter"]
        else:
            value.material = False
        current = {("basis", original.key): value}
    with pytest.raises(ValueError):
        resolve_plan_question_dependencies([dependency], origin_questions=origins, current_questions=current)


def test_materiality_supersession_needs_two_source_roles_and_positive_retained_meaning():
    original, _, reference, dependency = case()
    assessment = OwnerQuestionAssessment(question_ref=reference, owner_id="source-owner",
        predecessor_assessment_sha256=None, disposition="precision_not_required", assessed_question=original,
        dependent_keys=dependency.dependent_keys, evidence_ids=("charter",),
        retained_safe_meaning_keys=("refuge-founded",), reason="The exact date is unnecessary to explain the supported foundation.")
    independent = IndependentQuestionAssessment(owner_assessment_sha256=digest(assessment.model_dump(mode="json")),
        assessor_id="boundary-assessor", assessor_role="boundary", verdict="accept", evidence_ids=("charter",),
        retained_safe_meaning_keys=("refuge-founded",), reason="The refuge's purpose is independently supported.")
    kwargs = dict(original=original, current=original, owner_delivered_evidence_ids=["original-1", "charter"],
        independent=independent, independent_delivered_evidence_ids=["charter"],
        retained_safe_meaning_keys=["refuge-founded"])
    validate_owner_question_assessment(assessment, **kwargs)
    # This unit fixture explicitly supplies prequalified native provenance. The
    # production factory authenticates it through qualify_question_assessment.
    accepted = AcceptedQuestionAssessment(owner_assessment=assessment, independent_assessment=independent,
        owner_producer_sha256="1" * 64, independent_producer_sha256="2" * 64,
        _capability=_QUESTION_ASSESSMENT_CAPABILITY, _snapshot_sha256="")
    accepted = replace(accepted, _snapshot_sha256=accepted._snapshot())
    assert resolve_plan_question_dependencies([dependency], origin_questions={("basis", original.key): original},
        current_questions={("basis", original.key): original}, accepted_assessments=[accepted]) == ()
    assert original.material and original.status == "open"
    for change in ({"independent": None}, {"independent_delivered_evidence_ids": []},
                   {"retained_safe_meaning_keys": []}, {"required_functional_keys": ["history-foundation"]},
                   {"independent": independent.model_copy(update={"assessor_id": "source-owner"})}):
        with pytest.raises(ValueError):
            validate_owner_question_assessment(assessment, **{**kwargs, **change})
    with pytest.raises(ValueError, match="qualified native"):
        resolve_plan_question_dependencies([dependency], origin_questions={("basis", original.key): original},
            current_questions={("basis", original.key): original},
            accepted_assessments=[replace(accepted, _capability=object())])


@pytest.mark.parametrize("verdict", ["accept", "reject"])
def test_delivered_assessment_fingerprint_is_copyable_and_verdict_neutral(verdict):
    from pipeline.research.guide_question_dependencies import (
        independent_question_assessment_packet,
        validate_independent_question_assessment_binding,
    )
    original, _, reference, dependency = case()
    owner = OwnerQuestionAssessment(question_ref=reference, owner_id="source-owner", predecessor_assessment_sha256=None,
        disposition="precision_not_required", assessed_question=original, dependent_keys=dependency.dependent_keys,
        evidence_ids=("charter",), retained_safe_meaning_keys=("refuge-founded",), reason="The proposal retains exact uncertainty.")
    packet = independent_question_assessment_packet(owner)
    assert packet["owner_assessment"] == owner.model_dump(mode="json")
    assert packet["owner_assessment_sha256"] == digest(packet["owner_assessment"])
    independent = IndependentQuestionAssessment(owner_assessment_sha256=packet["owner_assessment_sha256"],
        assessor_id="independent", assessor_role="source", verdict=verdict, evidence_ids=("charter",),
        retained_safe_meaning_keys=owner.retained_safe_meaning_keys, reason="Independent original-source judgment.")
    validate_independent_question_assessment_binding(independent, assessment=owner, delivered_evidence_ids=["charter"])
    changed = independent.model_copy(update={"owner_assessment_sha256":reference.question_sha256})
    with pytest.raises(ValueError, match=packet["owner_assessment_sha256"]):
        validate_independent_question_assessment_binding(changed, assessment=owner, delivered_evidence_ids=["charter"])
    for field, value in (("assessor_id", owner.owner_id), ("evidence_ids", ("unreceived",))):
        with pytest.raises(ValueError):
            validate_independent_question_assessment_binding(independent.model_copy(update={field:value}), assessment=owner, delivered_evidence_ids=["charter"])
    if verdict == "reject":
        with pytest.raises(ValueError, match="independent exact"):
            validate_owner_question_assessment(owner, original=original, current=original,
                owner_delivered_evidence_ids=["original-1", "charter"], independent=independent,
                independent_delivered_evidence_ids=["charter"], retained_safe_meaning_keys=owner.retained_safe_meaning_keys)

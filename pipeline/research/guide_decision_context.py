"""Resolve saved question assessments once for admission and the actual owner.

Entry research and later selection may assess the same issue differently. This
module binds both versions while selecting the entry owner's real starting state.
It neither acquires sources nor grants delivery or approval.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from pipeline.research.guide_correction_contracts import (
    AssessmentRole,
    CorrectionContractProblem,
    GuideDecisionContext,
    GuideQuestionAssessmentSet,
    GuideQuestionVersion,
    InputRole,
    Owner,
)
from pipeline.research.guide_models import validate_question_continuity
from pipeline.research.models import Question
from pipeline.research.runtime import digest

if TYPE_CHECKING:
    from pipeline.research.guide_correction_inputs import LoadedCorrectionInputs
    from pipeline.research.guide_entries import GuideEntries


def _questions(values: tuple[Question, ...]) -> tuple[Question, ...]:
    if len({q.key for q in values}) != len(values):
        raise CorrectionContractProblem("correction_duplicate_assessment_question")
    return tuple(Question.model_validate_json(q.model_dump_json()) for q in values)


@dataclass(frozen=True)
class EntryQuestionState:
    source_questions: tuple[Question, ...]
    story_gaps: tuple[Question, ...]
    effective_questions: tuple[Question, ...]


def entry_question_state(entries: GuideEntries) -> EntryQuestionState:
    """Explicitly retain the executor's source-over-story assessment rule."""
    sources = _questions(tuple(entries.source_questions))
    gaps = _questions(tuple(entries.story_decisions.source_gaps) if entries.story_decisions else ())
    by_source = {q.key: q for q in sources}
    overlapping = [q for q in gaps if q.key in by_source]
    validate_question_continuity([by_source[q.key] for q in overlapping], overlapping)
    effective = {q.key: q for q in gaps}
    effective.update((q.key, q) for q in sources)
    return EntryQuestionState(sources, gaps, tuple(effective.values()))


@dataclass(frozen=True)
class PreparedDecisionContext:
    context: GuideDecisionContext
    entry_questions: EntryQuestionState
    owner_questions: tuple[Question, ...]
    selection_questions: tuple[Question, ...]


def build_decision_context(inputs: LoadedCorrectionInputs, owner: Owner) -> PreparedDecisionContext:
    """Extract only known collections from the verified typed imported roles."""
    from pipeline.research.guide_correction_entries import entry_owner_records

    state = entry_question_state(inputs.entries)
    selection = _questions(tuple(inputs.selection_proposal.questions) if inputs.selection_proposal else ())
    roles = {role.role: role for role in inputs.artifact_roles}

    def assessment(role: AssessmentRole, values: tuple[Question, ...], input_role: InputRole) -> GuideQuestionAssessmentSet:
        retained = roles.get(input_role)
        if retained is None or not retained.artifacts:
            raise CorrectionContractProblem("correction_assessment_artifact_missing")
        return GuideQuestionAssessmentSet(role=role, artifacts=retained.artifacts,
            collection_sha256=digest([q.model_dump(mode="json") for q in values]),
            questions=tuple(GuideQuestionVersion(key=q.key, assessment_role=role,
                question_sha256=digest(q.model_dump(mode="json"))) for q in values))

    assessments = [assessment("entry_source_questions", state.source_questions, "entries"),
                   assessment("story_source_gaps", state.story_gaps, "entries")]
    if inputs.selection_proposal is not None:
        assessments.append(assessment("selection_questions", selection, "selection_proposal"))
    if owner == "entries":
        records = entry_owner_records(inputs.entries, page_id=inputs.page_id)
        source_keys = {q.key for q in state.source_questions}
        questions = state.effective_questions
        versions = tuple(GuideQuestionVersion(key=q.key,
            assessment_role="entry_source_questions" if q.key in source_keys else "story_source_gaps",
            question_sha256=digest(q.model_dump(mode="json"))) for q in questions)
    else:
        if inputs.selection_proposal is None:
            raise CorrectionContractProblem("correction_selection_context_missing")
        questions = selection
        records = {(c.section, "coverage"): digest(c.model_dump(mode="json"))
                   for c in inputs.selection_proposal.coverage}
        records[inputs.page_id, "characters"] = digest([c.model_dump(mode="json")
                                                       for c in inputs.selection_proposal.characters])
        versions = assessments[-1].questions
    context = GuideDecisionContext(owner=owner, page_id=inputs.page_id, depiction_key=inputs.depiction_key,
        parent_manifest=inputs.parent_manifest, assessment_sets=tuple(assessments),
        owner_question_versions=versions,
        owner_records_sha256=digest([{"target_key": key[0], "field_name": key[1], "sha256": value}
                                    for key, value in sorted(records.items())]), sources=inputs.source_bindings)
    return PreparedDecisionContext(context, state, questions, selection)


def resolve_decision_context(inputs: LoadedCorrectionInputs, context: GuideDecisionContext) -> PreparedDecisionContext:
    """Caller-supplied bindings cannot select a different owner assessment."""
    prepared = build_decision_context(inputs, context.owner)
    if prepared.context != context:
        raise CorrectionContractProblem("correction_decision_context_stale")
    return prepared

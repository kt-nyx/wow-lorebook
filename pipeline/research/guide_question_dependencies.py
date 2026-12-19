"""Exact owner questions shared by planning and scoped correction.

A source answer is a new assessment of an immutable question. A planning
dependency refers to that question's original revision, never similar prose.
Changing whether precision is needed requires a source owner and an independent
source/boundary assessment; readers and writers cannot waive that obligation.
"""
from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Any, Literal, Self

from pydantic import Field, model_validator

from pipeline.research.guide_models import validate_question_continuity
from pipeline.research.models import EditorialModel, Question, Text
from pipeline.research.runtime import digest

SHA256 = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
QuestionOwner = Literal["basis", "entries", "selection"]
QuestionIdentity = tuple[str, str]


class OwnerQuestionRef(EditorialModel):
    owner: QuestionOwner
    key: Text
    question_sha256: SHA256


class PlanQuestionDependency(EditorialModel):
    key: Text
    question_ref: OwnerQuestionRef
    dependent_keys: tuple[Text, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_targets(self) -> Self:
        if len(set(self.dependent_keys)) != len(self.dependent_keys):
            raise ValueError("Question dependency repeats a dependent public meaning or entry")
        return self


class OwnerQuestionAssessment(EditorialModel):
    """Native source-owner proposal; it grants no independent acceptance."""

    schema_version: Literal["owner_question_assessment.v1"] = "owner_question_assessment.v1"
    question_ref: OwnerQuestionRef
    owner_id: Text
    predecessor_assessment_sha256: SHA256 | None
    disposition: Literal["answered", "unresolved", "precision_not_required"]
    assessed_question: Question
    dependent_keys: tuple[Text, ...] = Field(min_length=1)
    evidence_ids: tuple[Text, ...] = Field(min_length=1)
    retained_safe_meaning_keys: tuple[Text, ...]
    reason: Text


class IndependentQuestionAssessment(EditorialModel):
    """Independent source/boundary judgment, bound to the exact owner proposal."""

    schema_version: Literal["independent_question_assessment.v1"] = "independent_question_assessment.v1"
    owner_assessment_sha256: SHA256 = Field(description="Copy the supplied owner_assessment_sha256 exactly; it binds the complete owner assessment, not its question.")
    assessor_id: Text
    assessor_role: Literal["source", "boundary"]
    verdict: Literal["accept", "reject"]
    evidence_ids: tuple[Text, ...] = Field(min_length=1)
    retained_safe_meaning_keys: tuple[Text, ...]
    reason: Text


_QUESTION_ASSESSMENT_CAPABILITY = object()


@dataclass(frozen=True)
class AcceptedQuestionAssessment:
    """Host envelope after authenticating native producers and literal delivery.

    The caller must qualify each artifact/producer before using this record, as
    with the existing owner-input importer. These digests retain that provenance;
    supplying a serialized envelope alone is never producer authentication.
    """

    owner_assessment: OwnerQuestionAssessment
    independent_assessment: IndependentQuestionAssessment | None
    owner_producer_sha256: str
    independent_producer_sha256: str | None
    _capability: object
    _snapshot_sha256: str

    def _snapshot(self) -> str:
        return digest({"owner": self.owner_assessment.model_dump(mode="json"),
            "independent": self.independent_assessment.model_dump(mode="json") if self.independent_assessment else None,
            "owner_producer": self.owner_producer_sha256, "independent_producer": self.independent_producer_sha256})

    def validate(self) -> None:
        if self._capability is not _QUESTION_ASSESSMENT_CAPABILITY or self._snapshot() != self._snapshot_sha256:
            raise ValueError("Question assessment lacks qualified native source authority or changed after qualification")


def validate_owner_question_assessment(
    assessment: OwnerQuestionAssessment, *, original: Question,
    current: Question, owner_delivered_evidence_ids: Collection[str],
    independent: IndependentQuestionAssessment | None = None,
    independent_delivered_evidence_ids: Collection[str] = (),
    retained_safe_meaning_keys: Collection[str] = (),
    required_functional_keys: Collection[str] = (),
    predecessor_assessment_sha256: str | None = None,
) -> None:
    """Validate an exact assessment after the caller authenticates its producers.

    Required people, starts and navigation cannot become nonblocking through a
    precision disposition. Their normal positive qualification remains required.
    """
    reference = assessment.question_ref
    if (reference.key != original.key or reference.question_sha256 != digest(original.model_dump(mode="json"))
            or assessment.predecessor_assessment_sha256 != predecessor_assessment_sha256):
        raise ValueError("Question assessment has a stale origin or predecessor revision")
    validate_question_continuity([current], [original])
    validate_question_continuity([assessment.assessed_question], [current])
    if set(assessment.evidence_ids) - set(owner_delivered_evidence_ids):
        raise ValueError("Owner assessment cites originals not delivered to its producer")
    if set(assessment.assessed_question.evidence_ids) - set(owner_delivered_evidence_ids):
        raise ValueError("Assessed question cites originals not delivered to its producer")
    if assessment.disposition == "answered":
        if assessment.assessed_question.status != "resolved":
            raise ValueError("An answered assessment requires an evidence-backed answer")
    elif assessment.disposition == "unresolved":
        if assessment.assessed_question.status == "resolved":
            raise ValueError("An unresolved assessment cannot contain a resolved answer")
    else:
        if reference.owner not in {"basis", "entries"}:
            raise ValueError("Scope supersession belongs to the source/boundary owner")
        if assessment.assessed_question != current:
            raise ValueError("Scope supersession must retain the unanswered question unchanged")
        if (not assessment.retained_safe_meaning_keys
                or set(assessment.retained_safe_meaning_keys) - set(retained_safe_meaning_keys)
                or set(assessment.dependent_keys) & set(required_functional_keys)):
            raise ValueError("Scope supersession lacks retained meaning or touches required functional coverage")
        if (independent is None or independent.verdict != "accept"
                or independent.assessor_id == assessment.owner_id
                or independent.owner_assessment_sha256 != digest(assessment.model_dump(mode="json"))
                or set(independent.evidence_ids) - set(independent_delivered_evidence_ids)
                or not set(assessment.evidence_ids) & set(independent.evidence_ids)
                or set(independent.retained_safe_meaning_keys) != set(assessment.retained_safe_meaning_keys)):
            raise ValueError("Scope supersession requires an independent exact source/boundary acceptance")


def independent_question_assessment_packet(assessment: OwnerQuestionAssessment) -> dict:
    """Deliver the exact whole-proposal fingerprint; models must copy, not calculate it."""
    raw = assessment.model_dump(mode="json")
    return {"owner_assessment": raw, "owner_assessment_sha256": digest(raw)}


def validate_independent_question_assessment_binding(
    independent: IndependentQuestionAssessment, *, assessment: OwnerQuestionAssessment,
    delivered_evidence_ids: Collection[str],
) -> None:
    """Check verdict-neutral protocol bindings; rejection grants no acceptance."""
    expected = digest(assessment.model_dump(mode="json"))
    if independent.owner_assessment_sha256 != expected:
        raise ValueError("owner_assessment_sha256 must exactly copy the supplied owner_assessment_sha256="
            + expected + "; do not substitute question_ref.question_sha256")
    if independent.assessor_id == assessment.owner_id:
        raise ValueError("Independent assessment needs a different assessor from the source owner")
    if set(independent.evidence_ids) - set(delivered_evidence_ids):
        raise ValueError("Independent assessment cites originals not delivered to its producer")


def resolve_plan_question_dependencies(
    dependencies: Sequence[PlanQuestionDependency], *,
    origin_questions: Mapping[QuestionIdentity, Question],
    current_questions: Mapping[QuestionIdentity, Question],
    accepted_assessments: Sequence[AcceptedQuestionAssessment] = (),
    rank_requirement_effects: Any = None,
) -> tuple[PlanQuestionDependency, ...]:
    """Keep unresolved exact links; legacy text is deliberately outside this API.

    Accepted assessment envelopes must come from the qualified owner importer.
    Wrong owners, revisions, missing questions and contrary current assessments
    remain failures rather than silently removing a blocker.
    """
    if len({item.key for item in dependencies}) != len(dependencies):
        raise ValueError("Duplicate plan question dependency")
    accepted: dict[QuestionIdentity, AcceptedQuestionAssessment] = {}
    for envelope in accepted_assessments:
        envelope.validate()
        assessment = envelope.owner_assessment
        identity = (assessment.question_ref.owner, assessment.question_ref.key)
        if identity in accepted:
            raise ValueError("Ambiguous effective question assessment")
        accepted[identity] = envelope
    if rank_requirement_effects is not None:
        from pipeline.research.guide_selection_corrections import QualifiedRankRequirements

        if not isinstance(rank_requirement_effects, QualifiedRankRequirements):
            raise ValueError("Rank dependency effect requires its qualified native judgment")
        rank_requirement_effects.validate()
    remaining = []
    for dependency in dependencies:
        reference = dependency.question_ref
        identity = (reference.owner, reference.key)
        original, current = origin_questions.get(identity), current_questions.get(identity)
        if (original is None or current is None or reference.key != original.key
                or reference.question_sha256 != digest(original.model_dump(mode="json"))):
            raise ValueError("Plan dependency does not bind an exact owner question origin")
        validate_question_continuity([current], [original])
        envelope = accepted.get(identity)
        if envelope is not None:
            assessment = envelope.owner_assessment
            if (assessment.question_ref != reference or assessment.assessed_question != current
                    or not set(dependency.dependent_keys) <= set(assessment.dependent_keys)):
                raise ValueError("Plan dependency assessment is stale or outside its exact scope")
            if assessment.disposition == "precision_not_required":
                independent = envelope.independent_assessment
                if (independent is None or envelope.independent_producer_sha256 is None
                        or reference.owner not in {"basis", "entries"}
                        or not assessment.retained_safe_meaning_keys
                        or set(independent.retained_safe_meaning_keys) != set(assessment.retained_safe_meaning_keys)
                        or not set(assessment.evidence_ids) & set(independent.evidence_ids)
                        or independent.verdict != "accept" or independent.assessor_id == assessment.owner_id
                        or independent.owner_assessment_sha256 != digest(assessment.model_dump(mode="json"))):
                    raise ValueError("Plan scope supersession lacks independent source authority")
                continue
        if (rank_requirement_effects is not None
                and rank_requirement_effects.permits_dependency(dependency, original, current)):
            continue
        if current.status != "resolved":
            remaining.append(dependency)
    return tuple(remaining)


def qualify_question_assessment(
    owner_phase_binding, independent_phase_binding=None, *, original: Question, current: Question,
    roots: Mapping, native_origins: Mapping[str, str] | None = None,
    retained_safe_meaning_keys: Collection[str] = (), required_functional_keys: Collection[str] = (),
    predecessor_assessment_sha256: str | None = None,
) -> AcceptedQuestionAssessment:
    """Authenticate the separate source producers and their own literal originals.

    A serialized assessment is a proposal, never an acceptance token. This cold
    reader returns an in-memory capability after repeating the source checks.
    """
    from pipeline.research.guide_correction_inputs import _completed_phase, _Root
    from pipeline.research.guide_delivery import phase_original_records
    from pipeline.research.guide_owner_inputs import verify_native_producer

    def phase(binding, model, authority):
        root = _Root(binding.root_id, roots[binding.root_id])
        origin_id = (native_origins or {}).get(binding.root_id, binding.root_id)
        origin = root if origin_id == root.root_id else _Root(origin_id, roots[origin_id])
        if root.read(binding.path, manifested=True)[1] != binding:
            raise ValueError("Question assessment phase lacks its exact manifested binding")
        completed = _completed_phase(root, binding.path, origin=origin if origin is not root else None)
        verify_native_producer(origin, completed)
        if (completed.artifact["header"]["schema_version"] != model.__name__ + ".v1"
                or completed.packet.get("question_assessment_authority") != authority
                or completed.packet.get("original_question") != original.model_dump(mode="json")
                or completed.packet.get("current_question") != current.model_dump(mode="json")):
            raise ValueError("Question assessment has a different native role or immutable question")
        from pipeline.research.runtime import canonical_bytes

        return model.model_validate_json(canonical_bytes(completed.artifact["payload"])), completed

    assessment, owner_phase = phase(owner_phase_binding, OwnerQuestionAssessment, "source_owner")
    independent, independent_phase = (None, None)
    if independent_phase_binding is not None:
        independent, independent_phase = phase(independent_phase_binding, IndependentQuestionAssessment, "independent_source_boundary")
        if (owner_phase_binding == independent_phase_binding
                or owner_phase.artifact["header"]["model_operation_id"] == independent_phase.artifact["header"]["model_operation_id"]
                or independent_phase.packet.get("owner_assessment") != assessment.model_dump(mode="json")
                or ("owner_assessment_sha256" in independent_phase.packet
                    and independent_phase.packet["owner_assessment_sha256"] != digest(assessment.model_dump(mode="json")))):
            raise ValueError("Question scope assessment requires a separate native source/boundary call")
    validate_owner_question_assessment(assessment, original=original, current=current,
        owner_delivered_evidence_ids=set(phase_original_records(owner_phase)), independent=independent,
        independent_delivered_evidence_ids=set(phase_original_records(independent_phase)) if independent_phase else (),
        retained_safe_meaning_keys=retained_safe_meaning_keys, required_functional_keys=required_functional_keys,
        predecessor_assessment_sha256=predecessor_assessment_sha256)
    value = AcceptedQuestionAssessment(assessment, independent, owner_phase_binding.raw_sha256,
        independent_phase_binding.raw_sha256 if independent_phase_binding else None,
        _QUESTION_ASSESSMENT_CAPABILITY, "")
    return AcceptedQuestionAssessment(assessment, independent, value.owner_producer_sha256,
        value.independent_producer_sha256, _QUESTION_ASSESSMENT_CAPABILITY, value._snapshot())


def independent_field_blockers(
    dependencies: Sequence[PlanQuestionDependency], affected_keys: Collection[str], **kwargs,
) -> tuple[PlanQuestionDependency, ...]:
    """Return only unresolved dependencies affecting this admitted field scope.

    Call resolve_plan_question_dependencies on the full set for whole-guide
    readiness. A successful isolated correction never accepts the whole guide.
    """
    unresolved = resolve_plan_question_dependencies(dependencies, **kwargs)
    return tuple(item for item in unresolved if set(item.dependent_keys) & set(affected_keys))


class RosterQuestionRelevanceScope(EditorialModel):
    """An exact unanswered optional-row question; no factual classification rights."""

    row_key: Text
    question_key: Text
    question_sha256: SHA256
    row_sha256: SHA256
    source_gap: Text
    source_gap_sha256: SHA256


def roster_question_relevance_context(entries, scope: RosterQuestionRelevanceScope) -> dict:
    """Bind optional unknown presence without weakening the mandatory roster."""
    cast = entries.cast
    if cast is None or entries.story_decisions is not None:
        raise ValueError("Roster relevance requires an instance cast")
    rows = [row for row in cast.rows if row.proposal.key == scope.row_key]
    questions = [q for q in entries.source_questions if q.key == scope.question_key]
    if len(rows) != 1 or len(questions) != 1:
        raise ValueError("Roster relevance needs one exact existing row and question")
    row, question = rows[0], questions[0]
    if (row.proposal.classification != "unresolved" or row.proposal.rank_only_coverage is not None
            or row.actor_ids or row.proposal.actor_keys or row.proposal.key in cast.required_roster_keys
            or digest(row.model_dump(mode="json")) != scope.row_sha256):
        raise ValueError("Roster relevance cannot waive required actors, mapped actors or rank coverage")
    if (not question.material or question.status == "resolved"
            or digest(question.model_dump(mode="json")) != scope.question_sha256
            or not question.affected_keys
            or set(question.affected_keys) - {cast.inventory.page_id, scope.row_key}
            or scope.source_gap not in cast.gaps
            or digest(scope.source_gap) != scope.source_gap_sha256):
        raise ValueError("Roster relevance changed the bound unanswered question or source gap")
    actors = [actor.id for actor in cast.inventory.actors]
    if not actors or len(set(actors)) != len(actors):
        raise ValueError("Roster relevance needs retained significant and mandatory actor meaning")
    return {"schema_version": "roster_question_relevance_context.v1",
        "page_id": cast.inventory.page_id, "scope": scope.model_dump(mode="json"),
        "cast_sha256": digest(cast.model_dump(mode="json")),
        "inventory_sha256": digest(entries.candidate_inventory.model_dump(mode="json") if entries.candidate_inventory else None),
        "row": row.model_dump(mode="json"), "question": question.model_dump(mode="json"),
        "retained_safe_meaning_keys": actors,
        "required_functional_keys": sorted({*cast.required_roster_keys, *actors}),
        "retained_truth": "Local presence and classification stay unknown. No actor absence, current presence, historical-only status or encounter rank is inferred."}


def apply_roster_question_relevance(entries, scope: RosterQuestionRelevanceScope,
                                   accepted: AcceptedQuestionAssessment):
    """Derive only effective obligations after separate native source acceptance."""
    from dataclasses import replace

    accepted.validate()
    context = roster_question_relevance_context(entries, scope)
    assessment = accepted.owner_assessment
    question = next(q for q in entries.source_questions if q.key == scope.question_key)
    if (assessment.disposition != "precision_not_required" or assessment.question_ref.owner != "entries"
            or assessment.question_ref.key != scope.question_key
            or assessment.question_ref.question_sha256 != scope.question_sha256
            or assessment.assessed_question != question
            or set(assessment.dependent_keys) != {scope.row_key}
            or set(assessment.retained_safe_meaning_keys) != set(context["retained_safe_meaning_keys"])
            or set(assessment.dependent_keys) & set(context["required_functional_keys"])):
        raise ValueError("Roster relevance assessment changed facts, functional obligations or retained actor meaning")
    cast = entries.cast
    assert cast is not None
    removed = {scope.source_gap, "Inspected roster classification remains unresolved: " + scope.row_key}
    if not removed <= set(cast.gaps):
        raise ValueError("Roster relevance does not reproduce its exact source/classification obligations")
    row = next(row for row in cast.rows if row.proposal.key == scope.row_key)
    entry_removed = removed | {"Current roster scope remains unresolved: " + row.proposal.observed_name}
    if not entry_removed <= set(entries.gaps):
        raise ValueError("Roster relevance lacks the exact prior entry obligations")
    inventory = cast.inventory.model_copy(update={"unresolved_questions": [
        gap for gap in cast.inventory.unresolved_questions if gap not in removed]})
    successor = cast.model_copy(update={"gaps": [gap for gap in cast.gaps if gap not in removed],
        "inventory": inventory})
    return replace(entries, cast=successor, gaps=tuple(gap for gap in entries.gaps if gap not in entry_removed))


def roster_relevance_question_keys(entries) -> set[str]:
    """Project a replayed recipe; native authentication belongs to the owner seal."""
    receipt = entries.source_packet.get("roster_question_relevance")
    if receipt is None:
        return set()
    if receipt.get("schema_version") != "roster_question_relevance.v1":
        raise ValueError("Unknown roster question relevance receipt")
    scope = RosterQuestionRelevanceScope.model_validate(receipt["scope"])
    questions = [q for q in entries.source_questions if q.key == scope.question_key]
    if len(questions) != 1 or digest(questions[0].model_dump(mode="json")) != scope.question_sha256:
        raise ValueError("Roster relevance changed its retained unanswered question")
    return {scope.question_key}


def qualify_roster_question_relevance(entries, *, roots: Mapping,
                                     native_origins: Mapping[str, str] | None = None, return_assessment: bool = False):
    """Reproduce the exact host return from the immutable parent and real pair."""
    from dataclasses import replace
    from datetime import datetime

    from pydantic import TypeAdapter

    from pipeline.research.guide_correction_contracts import (
        GuideArtifactBinding,
        verify_artifact_binding,
    )
    from pipeline.research.guide_correction_inputs import _completed_phase, _Root
    from pipeline.research.guide_entries import GuideEntries
    from pipeline.research.guide_owner_inputs import owner_state
    from pipeline.research.runtime import canonical_bytes

    receipt = entries.source_packet.get("roster_question_relevance")
    if receipt is None:
        return entries
    if receipt.get("schema_version") != "roster_question_relevance.v1":
        raise ValueError("Unknown roster question relevance receipt")
    prior_ref = GuideArtifactBinding.model_validate(receipt["predecessor_entries"])
    prior = TypeAdapter(GuideEntries).validate_json(canonical_bytes(verify_artifact_binding(prior_ref, roots).value))
    if prior.source_packet.get("roster_question_relevance") is not None:
        raise ValueError("Roster relevance cannot reset an already used optional-row return")
    scope = RosterQuestionRelevanceScope.model_validate(receipt["scope"])
    context = roster_question_relevance_context(prior, scope)
    owner_ref = GuideArtifactBinding.model_validate(receipt["owner_assessment"])
    transaction_root = _Root(owner_ref.root_id, roots[owner_ref.root_id])
    from pipeline.research.guide_correction_contracts import (
        GuideCorrectionRequestV5,
        parse_correction_request_json,
    )

    request = parse_correction_request_json(canonical_bytes(transaction_root.read("correction/request.json", manifested=True)[0]))
    if (not isinstance(request, GuideCorrectionRequestV5) or request.roster_relevance != scope
            or request.page_id != context["page_id"]
            or transaction_root.manifest["frozen"].get("guide_correction_lineage", {}).get("request_sha256") != digest(request.model_dump(mode="json"))
            or not any(prior_ref == ref for role in request.inputs if role.role == "entries" for ref in role.artifacts)):
        raise ValueError("Roster relevance changed the exact admitted predecessor or correction scope")
    independent_ref = GuideArtifactBinding.model_validate(receipt["independent_assessment"])
    phases = []
    for ref in (owner_ref, independent_ref):
        root = _Root(ref.root_id, roots[ref.root_id])
        origin_id = (native_origins or {}).get(ref.root_id, ref.root_id)
        origin = _Root(origin_id, roots[origin_id]) if origin_id != ref.root_id else None
        phase = _completed_phase(root, ref.path, origin=origin)
        phases.append(phase)
        if (phase.artifact["header"]["subject_id"] != context["page_id"]
                or phase.packet.get("roster_question_relevance_context") != context):
            raise ValueError("Roster relevance native pair changed its exact parent context")
    if datetime.fromisoformat(phases[1].artifact["header"]["created_at"]) <= datetime.fromisoformat(phases[0].artifact["header"]["created_at"]):
        raise ValueError("Roster relevance independent judgment must follow its exact owner proposal")
    question = next(q for q in prior.source_questions if q.key == scope.question_key)
    accepted = qualify_question_assessment(owner_ref, independent_ref, original=question, current=question,
        roots=roots, native_origins=native_origins,
        retained_safe_meaning_keys=context["retained_safe_meaning_keys"],
        required_functional_keys=context["required_functional_keys"])
    successor = apply_roster_question_relevance(prior, scope, accepted)
    # Source coverage/selector phases may follow this recipe; those have their
    # own native replays. This return owns only exact cast/entry obligations.
    if (successor.cast != entries.cast or successor.gaps != entries.gaps
            or successor.source_questions != entries.source_questions):
        raise ValueError("Roster relevance successor changed its exact retained facts or obligations")
    unchanged = {"story_decisions", "story_cards", "map_resolutions", "quests", "entry_scope_applications"}
    if any(owner_state(prior)[key] != owner_state(entries)[key] for key in unchanged):
        raise ValueError("Roster relevance changed unrelated entry decisions")
    if return_assessment:
        return accepted
    return replace(entries, cast=successor.cast, gaps=successor.gaps)


def accepted_roster_question_assessments(owner) -> tuple[AcceptedQuestionAssessment, ...]:
    """Expose the existing qualified source assessment to public/planning consumers."""
    owner.validate()
    if owner.entries.source_packet.get("roster_question_relevance") is None:
        return ()
    return (qualify_roster_question_relevance(owner.entries, roots=owner.artifact_roots,
        native_origins=owner.provenance.native_origins if owner.provenance else {}, return_assessment=True),)

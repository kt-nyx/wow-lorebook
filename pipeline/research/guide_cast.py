"""Freeze a source-qualified cast before writing, then check its real records.

The independent roster floor comes from the host's inspected source rows, not
from names selected by the prose writer. Mechanical checks prove traceability
and coverage. A separate, hash-bound source review judges roles, significance,
entry-time descriptions and disclosure; an encounter column alone proves none
of those judgments.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any, Literal, Self

from pydantic import Field, model_validator

from pipeline.contracts.guide_v2 import (
    ID,
    SHA256,
    CastActor,
    CastInventory,
    CharacterDisclosure,
    InitialRoles,
    InstanceGuideV2,
    Relationship,
)
from pipeline.contracts.models import SourcePointer
from pipeline.research.guide_inventory import _contains, _observed_destinations, finalize_inventory
from pipeline.research.guide_models import (
    CandidateEvidence,
    EvidenceIDs,
    GuideCandidate,
    GuideResearchPayload,
)
from pipeline.research.library import SourceLibrary
from pipeline.research.models import EditorialModel, PageBriefPayload, Question, Text
from pipeline.research.runtime import digest

OPENING_RELATIONSHIP_GUIDANCE = """Initial roles describe a figure's source-supported relationship to visitors at the checked opening, not encounter rank or faction membership. Ally means supported help or cooperation; Enemy means supported opposition or ordinary hostility/danger; Neutral means a positively supported relationship that is neither. Known ordinary presence together with positively qualified current hostility to the relevant audience can support Enemy, including ordinary creatures, without political loyalty, a separate story conflict, an already narrated attack or proof of who strikes first. Qualify the exact actor, version, opening, phase and audience: an unqualified header, mere combat eligibility or data about later combat is insufficient. A request to hunt, cull or remove an actor alone does not establish hostility. Conversely, current service advancing an opposed force can support Enemy despite a neutral game reaction. Explicitly friendly or helpful opening conduct takes precedence over later combat statistics, forced fights or coercion: an initial ally remains Ally. Never infer future control, allegiance or fate. Preserve identity and presence protection and withhold opening roles for genuinely protected involvement. If the relationship or its applicability is genuinely uncertain, retain a source-backed no-badge reason; absence of faction loyalty is not proof of Neutral."""


class RankOnlyCoverageProposal(EditorialModel):
    """Independent floor judgment: include without asserting a private rank."""

    question_keys: list[Text] = Field(min_length=1)
    uncertainty_kind: Literal["encounter_rank_only"] = "encounter_rank_only"
    evidence_ids: EvidenceIDs
    reason: Text


class RankQuestionBinding(EditorialModel):
    question_key: Text
    question_revision_sha256: SHA256


class PendingRankCoverage(EditorialModel):
    row_key: Text
    actor_ids: list[ID] = Field(min_length=1)
    proposal: RankOnlyCoverageProposal
    question_bindings: list[RankQuestionBinding] = Field(min_length=1)
    original_questions: list[Question] = Field(min_length=1)
    source_evidence: list[CandidateEvidence] = Field(min_length=1)


class RankCoverageDecision(EditorialModel):
    row_key: Text
    pending_sha256: SHA256
    cast_sha256: SHA256
    page_sha256: SHA256
    disposition: Literal["approve", "reject"]
    evidence_ids: EvidenceIDs
    reason: Text


class RosterRowProposal(EditorialModel):
    key: Text
    observed_name: Text
    classification: Literal[
        "boss",
        "mini_boss",
        "participant",
        "duplicate_form",
        "incidental_object",
        "historical",
        "unresolved",
    ]
    actor_keys: list[ID]
    evidence_ids: EvidenceIDs = Field(description=(
        "Identity originals containing the literal roster label and supporting its actor identity/alias mapping. "
        "Classification evidence is not automatically identity proof; cite it here too when it establishes the name."))
    classification_evidence_ids: EvidenceIDs = Field(description="Originals supporting roster classification and form context.")
    reason: Text
    rank_only_coverage: RankOnlyCoverageProposal | None = None

    @model_validator(mode="after")
    def row_coverage(self) -> Self:
        if self.rank_only_coverage is not None and (
            self.classification != "unresolved" or not self.actor_keys
        ):
            raise ValueError("Rank-only conservative coverage needs unresolved rank and real actor mappings")
        # Inspection can retain ordinary participant types without selecting a
        # portrait. Their reason and source proofs remain available for review.
        if (
            self.classification in {"boss", "mini_boss", "duplicate_form"}
            and not self.actor_keys
        ):
            raise ValueError("A current actor/encounter row must map to real actor records")
        if self.classification in {"incidental_object", "historical"} and self.actor_keys:
            raise ValueError("An excluded row cannot also claim actor coverage")
        if len(set(self.actor_keys)) != len(self.actor_keys):
            raise ValueError("Duplicate actor mapping within a roster row")
        return self


class CastRoleProposal(EditorialModel):
    audience: Literal["shared", "alliance", "horde"]
    relationship: Relationship
    evidence_ids: EvidenceIDs
    reason: Text


class CastActorProposal(EditorialModel):
    candidate: GuideCandidate
    presence_kind: Literal["ordinary", "conditional", "spirit", "voice", "later_created"]
    presence_description: Text
    presence_evidence_ids: EvidenceIDs
    conditional_presence: bool | None = Field(default=None, description=(
        "Whether this actor's local availability depends on a condition, independently of physical/spirit/voice form "
        "and independently of identity or presence spoilers. New research must supply true or false; null is for "
        "reading older saved proposals only. Later-created actors and the legacy conditional kind require true."
    ))
    conditional_presence_evidence_ids: list[Text] = Field(default_factory=list, description=(
        "Delivered original passages establishing the local availability condition when conditional_presence is true. "
        "Existing creation/presence evidence may also establish the condition. Use [] when false; form, an encounter "
        "classification or a spoiler flag does not establish conditional availability."
    ))
    roles: list[CastRoleProposal]
    no_badge_reason: Text | None
    no_badge_evidence_ids: list[Text]
    disclosure: CharacterDisclosure
    identity_disclosure_evidence_ids: list[Text]
    presence_disclosure_evidence_ids: list[Text]
    disclosure_basis: Literal[
        "ordinary_known_identity",
        "explicit_identity_reveal",
        "explicit_presence_secret",
        "both_protected",
        "known_routine_appearance",
        "routine_appearance_identity_reveal",
    ]
    disclosure_reason: Text
    aliases: list[Text] = Field(default_factory=list, description=(
        "Private, literally sourced alternate names for this same actor, including a public persona when applicable. "
        "Their same-person relationship must have original support; separate name occurrences are insufficient. "
        "An alias is not automatically an opening-safe default name and does not authorize a canonical URL or image."
    ))

    @model_validator(mode="after")
    def independent_relationship_and_disclosure(self) -> Self:
        if self.candidate.kind != "character":
            raise ValueError("Cast proposals require character identities")
        if len({role.audience for role in self.roles}) != len(self.roles):
            raise ValueError("Duplicate initial relationship scope")
        routine_appearance = self.disclosure_basis in {
            "known_routine_appearance", "routine_appearance_identity_reveal",
        }
        if routine_appearance:
            if self.disclosure.presence_is_spoiler:
                raise ValueError("A qualified routine appearance cannot also be a presence revelation")
            if not self.presence_disclosure_evidence_ids:
                raise ValueError("A routine non-reveal decision requires positive original presence evidence")
        if self.presence_kind == "later_created" and not routine_appearance:
            if self.roles:
                raise ValueError(
                    "Later-created actors have no relationship at the guide opening; "
                    "their first active appearance is a later event"
                )
            if not self.disclosure.presence_is_spoiler:
                raise ValueError("Later-created actors require protected presence and no default card")
        if self.conditional_presence is False and self.presence_kind in {"conditional", "later_created"}:
            raise ValueError("Conditional or later-created presence cannot be declared unconditional")
        if self.conditional_presence is True and not self.conditional_presence_evidence_ids:
            raise ValueError("Conditional availability requires positive original condition evidence")
        if self.conditional_presence is not True and self.conditional_presence_evidence_ids:
            raise ValueError("Condition evidence requires an explicit conditional availability decision")
        InitialRoles.model_validate({role.audience: role.relationship for role in self.roles})
        if not self.roles and (not self.no_badge_reason or not self.no_badge_evidence_ids):
            raise ValueError(
                "Unknown initial relationship needs an explicit source-backed no-badge gap"
            )
        identity, presence = (
            self.disclosure.identity_is_spoiler,
            self.disclosure.presence_is_spoiler,
        )
        if routine_appearance:
            expected = "routine_appearance_identity_reveal" if identity else "known_routine_appearance"
        else:
            expected = (
                "both_protected"
                if identity and presence
                else "explicit_identity_reveal"
                if identity
                else "explicit_presence_secret"
                if presence
                else "ordinary_known_identity"
            )
        if self.disclosure_basis != expected:
            raise ValueError("Disclosure basis must match actual identity/presence protection")
        if (
            identity
            and not self.identity_disclosure_evidence_ids
            or presence
            and not self.presence_disclosure_evidence_ids
        ):
            raise ValueError("Identity/presence protection requires positive original evidence")
        return self

    @property
    def resolved_conditional_presence(self) -> bool:
        """Preserve the old derivation only for proposals predating this decision."""
        if self.conditional_presence is not None:
            return self.conditional_presence
        return self.presence_kind in {"conditional", "later_created"}


class CastResearchPayload(EditorialModel):
    rows: list[RosterRowProposal]
    actors: list[CastActorProposal]
    source_coverage_evidence_ids: list[Text]
    source_gaps: list[Text]

    @model_validator(mode="after")
    def unique_keys(self) -> Self:
        if len({row.key for row in self.rows}) != len(self.rows):
            raise ValueError("Duplicate roster row key")
        keys = {actor.candidate.key for actor in self.actors}
        if len(keys) != len(self.actors):
            raise ValueError("Duplicate cast actor key")
        if {key for row in self.rows for key in row.actor_keys} - keys:
            raise ValueError("Roster row maps to an undeclared actor")
        return self


class SupportedCastActor(EditorialModel):
    id: ID
    proposal: CastActorProposal
    source_evidence: list[CandidateEvidence]


class SupportedRosterRow(EditorialModel):
    proposal: RosterRowProposal
    actor_ids: list[ID]
    source_evidence: list[CandidateEvidence]


class FinalizedCast(EditorialModel):
    schema_version: Literal["qualified_cast.v2"] = "qualified_cast.v2"
    inventory: CastInventory
    actors: list[SupportedCastActor]
    rows: list[SupportedRosterRow]
    observed_roster_keys: list[Text]
    required_roster_keys: list[Text]
    source_coverage: list[CandidateEvidence]
    gaps: list[Text]
    pending_rank_coverage: list[PendingRankCoverage] = Field(default_factory=list)


def _proofs(
    library: SourceLibrary,
    ids: Collection[str],
    offered: Collection[str],
    documents: Collection[str],
) -> list[CandidateEvidence]:
    allowed, docs = set(offered), set(documents)
    result = []
    for eid in dict.fromkeys(ids):
        if eid not in allowed:
            raise ValueError("Cast evidence was not delivered to this research role")
        row = library.record(eid)
        pointer = row.get("pointer")
        if (
            row["document_id"] not in docs
            or row.get("pointer_status") != "resolved"
            or not isinstance(pointer, SourcePointer)
            or row.get("source_provenance") == "legacy_derived_parser_observation"
        ):
            raise ValueError("Cast judgments require delivered original source passages")
        if library.resolve(pointer, document_id=row["document_id"])["text"] != row["text"]:
            raise ValueError("Cast source pointer no longer resolves to its original excerpt")
        result.append(
            CandidateEvidence(evidence_id=eid, source_ref=pointer, document_id=row["document_id"])
        )
    return result


def _actor_proof_ids(actor: CastActorProposal) -> list[str]:
    return [
        *actor.presence_evidence_ids,
        *actor.conditional_presence_evidence_ids,
        *actor.no_badge_evidence_ids,
        *actor.identity_disclosure_evidence_ids,
        *actor.presence_disclosure_evidence_ids,
        *(eid for role in actor.roles for eid in role.evidence_ids),
    ]


def finalize_cast_research(
    payload: CastResearchPayload,
    *,
    brief: PageBriefPayload,
    library: SourceLibrary,
    instance_id: str,
    depiction_key: str,
    offered_evidence_ids: Collection[str],
    offered_documents: Collection[str],
    applicable_representation_refs: Collection[str],
    observed_roster_keys: Collection[str],
    required_roster_keys: Collection[str],
    rejected_scope_evidence_ids: Collection[str] = (),
    require_explicit_presence: bool = False,
    rank_only_floor: Mapping[str, RankOnlyCoverageProposal] | None = None,
    source_questions: Collection[Question] = (),
) -> FinalizedCast:
    """Freeze the independent cast; incomplete source coverage stays a gap.

    ``observed_roster_keys`` and ``required_roster_keys`` come from host-held
    source inspection and independent roster judgment before writer selection.
    Never regenerate them from a manuscript's selected names or this payload.
    Production research requires explicit availability decisions. The default
    compatibility mode preserves older proposals without repairing saved flags.
    """
    payload = CastResearchPayload.model_validate(payload.model_dump(mode="json"))
    if require_explicit_presence and any(actor.conditional_presence is None for actor in payload.actors):
        raise ValueError("New cast research requires an explicit conditional_presence true/false decision for every actor")
    if not instance_id.startswith("instance-"):
        raise ValueError("Cast inventory requires an instance guide")
    observed, required = set(observed_roster_keys), set(required_roster_keys)
    rank_floor = dict(rank_only_floor or {})
    if set(rank_floor) - required:
        raise ValueError("Rank-only coverage must belong to the independently required floor")
    if required - observed:
        raise ValueError("Required roster floor contains an unobserved row")
    supplied = {row.key for row in payload.rows}
    if supplied - observed:
        raise ValueError("Cast payload invents a row outside the inspected source inventory")
    gaps = list(payload.source_gaps)
    gaps.extend(
        f"Inspected roster row remains unresolved: {key}" for key in sorted(observed - supplied)
    )
    if not payload.source_coverage_evidence_ids:
        gaps.append("No original source evidence for roster coverage")
    candidates = finalize_inventory(
        GuideResearchPayload(
            brief=brief, candidates=[actor.candidate for actor in payload.actors], coverage=[]
        ),
        library=library,
        subject_page_id=instance_id,
        depiction_key=depiction_key,
        offered_evidence_ids=offered_evidence_ids,
        offered_documents=offered_documents,
        applicable_representation_refs=applicable_representation_refs,
        rejected_scope_evidence_ids=rejected_scope_evidence_ids,
    )
    by_key = {item.proposal.key: item for item in candidates.candidates}

    def proofs(ids: Collection[str]) -> list[CandidateEvidence]:
        return _proofs(library, ids, offered_evidence_ids, offered_documents)

    extra_ids = [
        *payload.source_coverage_evidence_ids,
        *(eid for actor in payload.actors for eid in _actor_proof_ids(actor)),
        *(
            eid
            for row in payload.rows
            for eid in [*row.evidence_ids, *row.classification_evidence_ids]
        ),
    ]
    if set(extra_ids) & set(rejected_scope_evidence_ids):
        raise ValueError("Cast proof uses evidence rejected for the selected depiction")
    proofs(extra_ids)
    rows, actors, pending = [], [], []
    identity_errors = []
    mandatory_keys = {actor.candidate.key for actor in payload.actors if actor.candidate.required}
    classification: dict[str, Literal["boss", "mini_boss", "participant", "other"]] = {}
    for row in payload.rows:
        if row.rank_only_coverage != rank_floor.get(row.key):
            raise ValueError("Cast research cannot grant, remove or alter independent rank-only coverage")
        row_texts = [library.record(eid)["text"] for eid in row.evidence_ids]
        if not any(_contains(text, row.observed_name) for text in row_texts):
            identity_errors.append(
                f"Roster row name has not been read in its original evidence: {row.key} ({row.observed_name})"
            )
        for key in row.actor_keys:
            actor = next(actor for actor in payload.actors if actor.candidate.key == key)
            if not any(
                _contains(text, name)
                for text in row_texts
                for name in [actor.candidate.observed_name, *actor.aliases]
            ):
                identity_errors.append(
                    "Roster mapping does not identify its actor or observed alias: "
                    f"row={row.key}, actor={key}. Supply a literally read private alias "
                    "or original context containing the actor's full identity."
                )
        if row.key in required and (
            not row.actor_keys
            or row.classification not in {"boss", "mini_boss", "duplicate_form"}
            and row.rank_only_coverage is None
        ):
            gaps.append(f"Required roster row has no supported required actor mapping: {row.key}")
        if row.classification == "unresolved" and row.rank_only_coverage is None:
            gaps.append(f"Inspected roster classification remains unresolved: {row.key}")
        if row.classification in {"boss", "mini_boss"} or row.key in required:
            mandatory_keys.update(row.actor_keys)
        for key in row.actor_keys:
            if row.rank_only_coverage is not None:
                classification.setdefault(key, "other")
            if row.classification in {"boss", "mini_boss"}:
                prior = classification.get(key)
                if prior != "boss":
                    classification[key] = "boss" if row.classification == "boss" else "mini_boss"
        if row.rank_only_coverage is not None:
            marker = row.rank_only_coverage
            if len(set(marker.question_keys)) != len(marker.question_keys):
                raise ValueError("Rank-only coverage repeats a question binding")
            questions = {question.key: question for question in source_questions}
            if len(questions) != len(source_questions):
                raise ValueError("Rank-only coverage needs unambiguous original questions")
            bindings = []
            allowed_targets = {instance_id, row.observed_name, row.key, *row.actor_keys,
                               *(by_key[key].id for key in row.actor_keys)}
            for key in marker.question_keys:
                question = questions.get(key)
                if (question is None or not question.material or question.status == "resolved"
                        or not question.affected_keys or set(question.affected_keys) - allowed_targets):
                    raise ValueError("Rank-only coverage must bind an original unresolved material question scoped to its mapped actors")
                bindings.append(RankQuestionBinding(question_key=key,
                    question_revision_sha256=digest(question.model_dump(mode="json"))))
            if set(marker.evidence_ids) & set(rejected_scope_evidence_ids):
                raise ValueError("Rank-only coverage cites evidence rejected for the depiction")
            pending.append(PendingRankCoverage(row_key=row.key, actor_ids=[by_key[key].id for key in row.actor_keys],
                proposal=marker, question_bindings=bindings, original_questions=[questions[key] for key in marker.question_keys],
                source_evidence=proofs(marker.evidence_ids)))
        rows.append(
            SupportedRosterRow(
                proposal=row,
                actor_ids=[by_key[key].id for key in row.actor_keys],
                source_evidence=proofs([*row.evidence_ids, *row.classification_evidence_ids]),
            )
        )
    if identity_errors:
        raise ValueError("\n".join(identity_errors))
    inventory_actors = []
    for actor in payload.actors:
        candidate = by_key[actor.candidate.key]
        if actor.candidate.scope.applicability != "current":
            gaps.append(f"Current presence scope remains unresolved: {candidate.id}")
        if actor.candidate.audience == "unknown":
            gaps.append(f"Audience eligibility remains unresolved: {candidate.id}")
        roster_keys = [row.key for row in payload.rows if actor.candidate.key in row.actor_keys]
        sources = {
            proof.evidence_id: proof
            for proof in [*candidate.source_evidence, *proofs(_actor_proof_ids(actor))]
        }
        actors.append(
            SupportedCastActor(
                id=candidate.id, proposal=actor, source_evidence=list(sources.values())
            )
        )
        inventory_actors.append(
            CastActor(
                id=candidate.id,
                canonical_name=actor.candidate.observed_name,
                inclusion="required" if actor.candidate.key in mandatory_keys else "significant",
                encounter_classification=classification.get(actor.candidate.key, "participant"),
                audience=actor.candidate.audience,
                presence_scope=actor.presence_description,
                variant_keys=list(actor.candidate.scope.representation_refs),
                conditional_presence=actor.resolved_conditional_presence,
                later_created=actor.presence_kind == "later_created",
                source_refs=list(
                    {
                        digest(proof.source_ref.model_dump(mode="json")): proof.source_ref
                        for proof in sources.values()
                    }.values()
                ),
                aliases=actor.aliases,
                npc_ids=[item.value for item in actor.candidate.identifiers if item.kind == "npc"],
                roster_row_keys=roster_keys,
            )
        )
    return FinalizedCast(
        inventory=CastInventory(
            page_id=instance_id,
            depiction_key=depiction_key,
            actors=inventory_actors,
            unresolved_questions=list(dict.fromkeys(gaps)),
        ),
        actors=actors,
        rows=rows,
        observed_roster_keys=sorted(observed),
        required_roster_keys=sorted(required),
        source_coverage=proofs(payload.source_coverage_evidence_ids),
        gaps=list(dict.fromkeys(gaps)),
        pending_rank_coverage=pending,
    )


def provisional_rank_question_keys(cast: FinalizedCast | None, questions: Collection[Question]) -> set[str]:
    """Project only exact bound questions; never alter their unknown factual state."""
    if cast is None or not cast.pending_rank_coverage:
        return set()
    current = {question.key: question for question in questions}
    result = set()
    for item in cast.pending_rank_coverage:
        for binding in item.question_bindings:
            question = current.get(binding.question_key)
            if question is None:
                raise ValueError("Pending rank coverage lost its original question")
            if not question.material or digest(question.model_dump(mode="json")) != binding.question_revision_sha256:
                raise ValueError("Pending rank coverage does not bind this exact original question revision")
            result.add(binding.question_key)
    return result


def rank_coverage_inputs(cast: FinalizedCast, page: InstanceGuideV2) -> list[dict[str, Any]]:
    """Exact independent-review obligations, separate from ordinary prose review."""
    return [{"pending": item.model_dump(mode="json"), "pending_sha256": digest(item.model_dump(mode="json")),
             "cast_sha256": digest(cast.model_dump(mode="json")), "page_sha256": digest(page.model_dump(mode="json"))}
            for item in cast.pending_rank_coverage]


def validate_rank_coverage_decisions(
    cast: FinalizedCast, page: InstanceGuideV2, decisions: Collection[RankCoverageDecision], *,
    library: SourceLibrary, offered_evidence_ids: Collection[str], offered_documents: Collection[str],
) -> list[str]:
    """Require independent positive qualification of every conservatively included row."""
    pending = {item.row_key: item for item in cast.pending_rank_coverage}
    by_key = {decision.row_key: decision for decision in decisions}
    if len(by_key) != len(decisions) or set(by_key) - set(pending):
        raise ValueError("Rank coverage review duplicates or invents a pending row")
    gaps = []
    actual = {actor.id for actor in page.characters}
    inventory = {actor.id: actor for actor in cast.inventory.actors}
    rows = {row.proposal.key: row for row in cast.rows}
    for key, item in pending.items():
        row = rows.get(key)
        if (row is None or row.proposal.classification != "unresolved" or row.proposal.rank_only_coverage != item.proposal
                or row.actor_ids != item.actor_ids or key not in cast.required_roster_keys
                or any(actor_id not in actual or actor_id not in inventory
                       or inventory[actor_id].inclusion != "required" for actor_id in item.actor_ids)):
            gaps.append("Pending rank coverage lacks its complete mandatory actor records: " + key)
        decision = by_key.get(key)
        if decision is None:
            gaps.append("Independent rank-only coverage approval is missing: " + key)
            continue
        _proofs(library, decision.evidence_ids, offered_evidence_ids, offered_documents)
        if (decision.pending_sha256 != digest(item.model_dump(mode="json"))
                or decision.cast_sha256 != digest(cast.model_dump(mode="json"))
                or decision.page_sha256 != digest(page.model_dump(mode="json"))):
            raise ValueError("Rank coverage decision does not bind these exact records")
        if decision.disposition == "approve" and not set(decision.evidence_ids).intersection(item.proposal.evidence_ids):
            raise ValueError("Rank coverage approval must inspect original encounter-risk proof")
        if decision.disposition != "approve":
            gaps.append("Independent rank-only coverage was rejected: " + key)
    return gaps


class CharacterFieldProof(EditorialModel):
    character_id: ID
    field_path: Literal[
        "/default/name",
        "/default/description",
        "/default/wiki_url",
        "/default/image",
        "/revealed/name",
        "/revealed/description",
        "/revealed/wiki_url",
        "/revealed/image",
    ]
    evidence_ids: EvidenceIDs


class CastSemanticReview(EditorialModel):
    inventory_sha256: SHA256
    page_sha256: SHA256
    disposition: Literal["pass", "revise", "blocked"]
    reviewed_actor_ids: list[ID]
    complete_roster_reviewed: bool
    reason: Text
    rank_coverage_decisions: list[RankCoverageDecision] = Field(default_factory=list)


class CastPublicationCheck(EditorialModel):
    disposition: Literal["pass", "blocked"]
    covered_roster_keys: list[Text]
    gaps: list[Text]


def validate_cast_publication(
    page: InstanceGuideV2,
    cast: FinalizedCast,
    *,
    field_proofs: list[CharacterFieldProof],
    library: SourceLibrary,
    offered_evidence_ids: Collection[str],
    offered_documents: Collection[str],
    semantic_review: CastSemanticReview | None = None,
    asset_evidence: Mapping[str, Collection[str]] | None = None,
) -> CastPublicationCheck:
    """Verify full records, including concealed entries, against the frozen cast.

    A source editor must review both actual disclosure views separately. Its
    receipt binds the exact inventory/page; a previous review cannot cover edits.
    """
    page = InstanceGuideV2.model_validate(page.model_dump(mode="json"))
    cast = FinalizedCast.model_validate(cast.model_dump(mode="json"))
    if page.instance_id != cast.inventory.page_id:
        raise ValueError("Cast inventory belongs to another instance")
    from pipeline.research.guide_inventory import _url, withheld_public_link_keys

    blocked = set()
    withheld_actors = set()
    for actor in cast.actors:
        keys = withheld_public_link_keys(actor.proposal.candidate, library=library,
            offered_evidence_ids=offered_evidence_ids)
        if keys:
            withheld_actors.add(actor.id)
            blocked.update(keys)
    gaps = list(cast.gaps)
    if blocked and any(_url(reference.wiki_url)[0] in blocked for reference in page.references):
        gaps.append("Public lore link reintroduces an explicitly withheld character article")
    gaps.extend(validate_rank_coverage_decisions(cast, page,
        semantic_review.rank_coverage_decisions if semantic_review else [], library=library,
        offered_evidence_ids=offered_evidence_ids, offered_documents=offered_documents))
    actual = {entry.id: entry for entry in page.characters}
    planned = {entry.id: entry for entry in cast.actors}
    if set(actual) - set(planned):
        gaps.append("Published character was not in the independent cast inventory")
    proof_map: dict[tuple[str, str], CharacterFieldProof] = {}
    for proof in field_proofs:
        key = proof.character_id, proof.field_path
        if key in proof_map:
            raise ValueError("Duplicate character-field source proof")
        _proofs(library, proof.evidence_ids, offered_evidence_ids, offered_documents)
        proof_map[key] = proof
    for actor in cast.inventory.actors:
        entry = actual.get(actor.id)
        if entry is None:
            label = "Required actor" if actor.inclusion == "required" else "Selected significant actor"
            gaps.append(f"{label} has no real published/concealed record: {actor.id}")
            continue
        proposal = planned[actor.id].proposal
        roles = InitialRoles.model_validate(
            {role.audience: role.relationship for role in proposal.roles}
        )
        if (
            entry.audience != proposal.candidate.audience
            or entry.initial_roles != roles
            or entry.disclosure != proposal.disclosure
        ):
            gaps.append(
                f"Character audience/initial role/disclosure differs from the independently sourced proposal: {actor.id}"
            )
        for view in ("default", "revealed"):
            portrait = getattr(entry, view)
            if portrait is None:
                continue
            for field in ("name", "description", "wiki_url", "image"):
                value = getattr(portrait, field)
                if value is None:
                    continue
                if field == "wiki_url" and actor.id in withheld_actors:
                    gaps.append(f"Character public wiki link was explicitly withheld: {actor.id}/{view}")
                field_proof = proof_map.get((actor.id, f"/{view}/{field}"))
                if field_proof is None:
                    gaps.append(
                        f"Character field lacks original source proof: {actor.id}/{view}/{field}"
                    )
                    continue
                if field == "wiki_url":
                    identity = proposal.candidate.model_copy(
                        update={
                            "observed_name": portrait.name,
                            "identity_evidence_ids": field_proof.evidence_ids,
                        }
                    )
                    observed = _observed_destinations(
                        identity,
                        {eid: library.record(eid) for eid in field_proof.evidence_ids},
                        library,
                    )
                    if value not in observed.values():
                        gaps.append(
                            f"Character wiki destination was not observed for this portrait: {actor.id}/{view}"
                        )
                elif field == "image":
                    bound = set((asset_evidence or {}).get(value.asset_id, ()))
                    if not bound.intersection(field_proof.evidence_ids):
                        gaps.append(
                            f"Character image has no source-bound packaged asset: {actor.id}/{view}"
                        )
    covered = []
    for row in cast.rows:
        if (
            row.proposal.key in cast.required_roster_keys
            and row.actor_ids
            and all(actor_id in actual for actor_id in row.actor_ids)
        ):
            covered.append(row.proposal.key)
    if set(cast.required_roster_keys) - set(covered):
        gaps.append("Independent required roster floor is not fully covered")
    if (
        semantic_review is None
        or semantic_review.inventory_sha256 != digest(cast.model_dump(mode="json"))
        or semantic_review.page_sha256 != digest(page.model_dump(mode="json"))
        or semantic_review.disposition != "pass"
        or not semantic_review.complete_roster_reviewed
        or set(semantic_review.reviewed_actor_ids) != set(actual)
    ):
        gaps.append(
            "Current independent source/disclosure review is missing or does not bind these exact records"
        )
    return CastPublicationCheck(
        disposition="blocked" if gaps else "pass",
        covered_roster_keys=sorted(covered),
        gaps=list(dict.fromkeys(gaps)),
    )


class CastPublicLinkIntentDecision(EditorialModel):
    schema_version: Literal["cast_public_link_intent_decision.v1"] = "cast_public_link_intent_decision.v1"
    context_sha256: Text
    disposition: Literal["withhold", "blocked"]
    evidence_ids: list[Text]
    reason: Text


def cast_public_link_intent_context(entries, scope, *, library):
    from pipeline.research.guide_inventory import withheld_public_link_keys
    from pipeline.research.guide_models import WITHHELD_PUBLIC_WIKI_URL, CandidateMetadata

    cast = entries.cast
    actors = [actor for actor in cast.actors if actor.id == scope.actor_id] if cast else []
    if (len(actors) != 1 or digest(cast.model_dump(mode="json")) != scope.cast_sha256
            or digest(actors[0].proposal.candidate.model_dump(mode="json")) != scope.candidate_sha256
            or digest(scope.prior_cast_gap) != scope.prior_cast_gap_sha256
            or any(rows.count(scope.prior_cast_gap) != 1 for rows in
                (cast.gaps, cast.inventory.unresolved_questions, entries.gaps))):
        raise ValueError("Public-link intent changed its exact actor, cast or prior conditional gap")
    candidate = actors[0].proposal.candidate
    if candidate.wiki_url is not None or any(row.field == WITHHELD_PUBLIC_WIKI_URL for row in candidate.metadata):
        raise ValueError("Public-link intent requires an unlinked, previously unmarked candidate")
    marker = CandidateMetadata(field=WITHHELD_PUBLIC_WIKI_URL, value=scope.withheld_wiki_url,
        evidence_ids=list(scope.evidence_ids))
    marked = candidate.model_copy(update={"metadata": [*candidate.metadata, marker]})
    withheld_public_link_keys(marked, library=library, offered_evidence_ids=entries.offered_evidence_ids)
    return {"page_id": cast.inventory.page_id, "scope": scope.model_dump(mode="json"),
        "prior_actor": actors[0].model_dump(mode="json"),
        "technical_capability": "Both portrait URLs stay null; public writer and repair catalogs exclude the exact article and observed identity aliases; final links and all disclosure views reject reintroduction. Identity, inclusion, roles, disclosure, rank and original questions remain unchanged."}


def apply_cast_public_link_intent(entries, scope, decision, *, library, delivered_evidence_ids):
    from dataclasses import replace

    from pipeline.research.guide_models import WITHHELD_PUBLIC_WIKI_URL, CandidateMetadata

    context = cast_public_link_intent_context(entries, scope, library=library)
    if (decision.context_sha256 != digest(context) or decision.disposition != "withhold"
            or not set(scope.evidence_ids) <= set(decision.evidence_ids)
            or set(decision.evidence_ids) - set(delivered_evidence_ids)):
        raise ValueError("Public-link intent lacks its exact source-owner decision and originals")
    cast = entries.cast
    actors = []
    for actor in cast.actors:
        if actor.id == scope.actor_id:
            candidate = actor.proposal.candidate
            marker = CandidateMetadata(field=WITHHELD_PUBLIC_WIKI_URL, value=scope.withheld_wiki_url,
                evidence_ids=list(scope.evidence_ids))
            actor = actor.model_copy(update={"proposal": actor.proposal.model_copy(update={"candidate":
                candidate.model_copy(update={"metadata": [*candidate.metadata, marker]})})})
        actors.append(actor)
    def remaining(rows):
        return [row for row in rows if row != scope.prior_cast_gap]
    updated = cast.model_copy(update={"actors": actors, "gaps": remaining(cast.gaps), "inventory":
        cast.inventory.model_copy(update={"unresolved_questions": remaining(cast.inventory.unresolved_questions)})})
    return replace(entries, cast=updated, gaps=tuple(remaining(entries.gaps)))


def qualify_cast_public_link_intent(entries, *, roots, library, native_origins=None):
    """Authenticate the new intent owner, then reproduce only its explicit host overlay."""
    from pydantic import TypeAdapter

    from pipeline.research.guide_correction_contracts import (
        CastPublicLinkIntentScope,
        GuideArtifactBinding,
        GuideCorrectionRequestV7,
        parse_correction_request_json,
        verify_artifact_binding,
    )
    from pipeline.research.guide_correction_inputs import _completed_phase, _Root
    from pipeline.research.guide_delivery import phase_original_records
    from pipeline.research.guide_entries import GuideEntries
    from pipeline.research.guide_owner_inputs import (
        authenticated_native_action,
        owner_state,
        verify_native_producer,
    )
    from pipeline.research.runtime import canonical_bytes

    receipt = entries.source_packet.get("cast_public_link_intent")
    if receipt is None:
        return entries
    if receipt.get("schema_version") != "cast_public_link_intent.v1":
        raise ValueError("Unknown cast public-link intent receipt")
    prior_ref = GuideArtifactBinding.model_validate(receipt["predecessor_entries"])
    prior = TypeAdapter(GuideEntries).validate_json(canonical_bytes(verify_artifact_binding(prior_ref, roots).value))
    if prior.source_packet.get("cast_public_link_intent") is not None:
        raise ValueError("Public-link intent cannot reset a prior intent return")
    scope = CastPublicLinkIntentScope.model_validate_json(canonical_bytes(receipt["scope"]))
    ref = GuideArtifactBinding.model_validate(receipt["intent_phase"])
    if verify_artifact_binding(ref, roots).value is None:
        raise ValueError("Public-link intent producer missing")
    root = _Root(ref.root_id, roots[ref.root_id])
    origin_id = (native_origins or {}).get(ref.root_id, ref.root_id)
    origin = root if origin_id == ref.root_id else _Root(origin_id, roots[origin_id])
    phase = _completed_phase(root, ref.path, origin=origin if origin is not root else None)
    verify_native_producer(origin, phase)
    action, _ = authenticated_native_action(origin, phase.artifact["header"]["model_operation_id"], phase.artifact["history"])
    if (phase.artifact["header"]["schema_version"] != "CastPublicLinkIntentDecision.v1"
            or action["name"] != "submit_cast_public_link_intent"):
        raise ValueError("Public-link intent has a different native source-owner role")
    request = parse_correction_request_json(canonical_bytes(root.read("correction/request.json", manifested=True)[0]))
    context = cast_public_link_intent_context(prior, scope, library=library)
    if (not isinstance(request, GuideCorrectionRequestV7) or request.requalification_scope != scope
            or request.page_id != context["page_id"]
            or root.manifest["frozen"].get("guide_correction_lineage", {}).get("request_sha256") != digest(request.model_dump(mode="json"))
            or not any(prior_ref == value for role in request.inputs if role.role == "entries" for value in role.artifacts)
            or phase.artifact["header"]["subject_id"] != context["page_id"]
            or phase.packet.get("cast_public_link_intent_context") != context):
        raise ValueError("Public-link intent changed its admitted scope, predecessor or native context")
    successor = apply_cast_public_link_intent(prior, scope,
        CastPublicLinkIntentDecision.model_validate(phase.artifact["payload"]), library=library,
        delivered_evidence_ids=phase_original_records(phase))
    expected, actual = owner_state(successor), owner_state(entries)
    # Coverage may be freshly requalified later; this receipt owns no such grant.
    for key in ("cast", "gaps", "source_questions", "story_decisions", "story_cards", "map_resolutions", "quests", "entry_scope_applications"):
        if expected[key] != actual[key]:
            raise ValueError("Public-link intent successor changed retained facts or exceeded marker-only scope")
    return successor

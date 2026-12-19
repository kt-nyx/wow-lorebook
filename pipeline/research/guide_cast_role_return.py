"""Source-owned opening-role corrections; no new cast, prose or disclosure rights.

The ordinary selector derives roles from the cast. A saved native proposal and
independent source check can supersede only the explicitly admitted role fields.
The same deterministic functions reproduce that change when a result is reopened.
"""
from __future__ import annotations

from collections.abc import Collection, Mapping
from copy import deepcopy
from dataclasses import dataclass, replace
from typing import Any, Literal, Self

from pydantic import Field, model_validator

from pipeline.contracts.guide_v2 import SHA256, InitialRoles, InstanceGuideV2
from pipeline.research.guide_cast import (
    OPENING_RELATIONSHIP_GUIDANCE,
    CastActorProposal,
    CastRoleProposal,
)
from pipeline.research.guide_correction_authoring import GuideCorrectionAuthoringReceipt
from pipeline.research.guide_correction_contracts import (
    GuideArtifactBinding,
    verify_artifact_binding,
)
from pipeline.research.models import EditorialModel, Text
from pipeline.research.runtime import canonical_bytes, digest

RECEIPT_KEY = "cast_role_return"
ROLE_FIELDS = frozenset({"roles", "no_badge_reason", "no_badge_evidence_ids"})


class CastRoleReturnRow(EditorialModel):
    actor_id: Text
    roles: list[CastRoleProposal]
    no_badge_reason: Text | None
    no_badge_evidence_ids: list[Text]

    @model_validator(mode="after")
    def explicit_relationship_or_supported_absence(self) -> Self:
        if len({r.audience for r in self.roles}) != len(self.roles):
            raise ValueError("Role return repeats an audience")
        InitialRoles.model_validate({r.audience: r.relationship for r in self.roles})
        if self.roles and (self.no_badge_reason is not None or self.no_badge_evidence_ids):
            raise ValueError("A source-supported relationship cannot retain an obsolete no-badge explanation")
        if not self.roles and (not self.no_badge_reason or not self.no_badge_evidence_ids):
            raise ValueError("Withholding a relationship requires positive original no-badge proof")
        return self


class CastRoleReturnProposal(EditorialModel):
    context_sha256: SHA256
    disposition: Literal["ready", "blocked"]
    rows: list[CastRoleReturnRow]
    reason: Text


class CastRoleReturnAssessmentRow(EditorialModel):
    actor_id: Text
    supported: bool
    opening_safe: bool
    qualification_preserved: bool
    evidence_ids: list[Text] = Field(min_length=1)
    reason: Text


class CastRoleReturnAssessment(EditorialModel):
    context_sha256: SHA256
    proposal_sha256: SHA256
    disposition: Literal["pass", "blocked"]
    rows: list[CastRoleReturnAssessmentRow]
    reason: Text


class CastRoleReturnReceipt(EditorialModel):
    schema_version: Literal["cast_role_return.v1"] = "cast_role_return.v1"
    authority: GuideArtifactBinding
    scope_sha256: SHA256
    context_sha256: SHA256
    owner_phase: GuideArtifactBinding
    assessment_phase: GuideArtifactBinding
    proposal_sha256: SHA256
    assessment_sha256: SHA256
    original_records_sha256: SHA256
    successor_entries_sha256: SHA256
    successor_selection_sha256: SHA256
    previous: dict[str, Any] | None
    publication_approved: Literal[False] = False


@dataclass(frozen=True)
class CastRoleReturnResult:
    entries: Any
    selection: Any
    receipt: CastRoleReturnReceipt
    original_records: Mapping[str, dict[str, Any]]


class CastRoleAuthoringReceipt(GuideCorrectionAuthoringReceipt):
    """A host metadata projection, never a new or impersonated native draft."""

    schema_version: Literal["cast_role_authoring_receipt.v1"] = "cast_role_authoring_receipt.v1"  # type: ignore[assignment]
    authority: GuideArtifactBinding
    role_receipt_sha256: SHA256
    actor_ids: tuple[Text, ...] = Field(min_length=1)
    retained_caption: GuideArtifactBinding | None = None
    binding_only_revalidation: Literal[False] = False
    prose_changed: Literal[False] = False
    writing_calls: Literal[0] = 0
    writer_phases: Literal[0] = 0
    writer_operation_id: None = None
    field_evidence_preserved: Literal[True] = True
    raw_link_intentions_preserved: Literal[True] = True

    @model_validator(mode="after")
    def exact_unique_targets(self) -> Self:
        if len(set(self.actor_ids)) != len(self.actor_ids):
            raise ValueError("Cast-role authoring receipt repeats an actor")
        return self


def role_state_sha256(actor: Any) -> str:
    return digest(actor.proposal.model_dump(mode="json", include=ROLE_FIELDS))


def role_preserved_records(entries: Any, selection: Any, raw_draft: Any,
        plan_proposal: Any, prepared_plan: Any, actor_ids: Collection[str]) -> dict[str, str]:
    """Hash retained facts honestly, excluding only this typed role derivation.

    Serialized old artifacts remain immutable. These are semantic preservation
    records for the successor, rather than false claims that its wrapper bytes
    or admitted badge fields have not changed.
    """
    from collections import Counter

    from pipeline.research.guide_owner_inputs import owner_state

    def raw(value):
        return deepcopy(value.model_dump(mode="json") if hasattr(value, "model_dump") else dict(value))

    def mask_characters(value):
        found = set()
        for actor in value["characters"]:
            if actor["id"] in targets:
                found.add(actor["id"])
                actor["initial_roles"] = "admitted-opening-role-fields"
        if found != targets:
            raise ValueError("Cast-role preservation lost an exact manuscript/selection actor")

    targets = set(actor_ids)
    if not targets:
        raise ValueError("Cast-role preservation requires exact actor targets")
    entry = owner_state(entries)
    cast = entry.get("cast")
    if cast is None:
        raise ValueError("Cast-role preservation requires the actual retained cast")
    found = set()
    for actor in cast["actors"]:
        if actor["id"] in targets:
            found.add(actor["id"])
            for field in ROLE_FIELDS:
                actor["proposal"][field] = "admitted-opening-role-fields"
    if found != targets:
        raise ValueError("Cast-role preservation lost an exact source actor")
    # Only appended, typed role-return proof is excluded. Other source receipts,
    # old warnings, source questions and every unrelated phase remain protected.
    removed = Counter()
    current = entry["source_packet"].pop(RECEIPT_KEY, None)
    while current is not None:
        receipt = CastRoleReturnReceipt.model_validate(current)
        removed.update((receipt.owner_phase.path, receipt.assessment_phase.path))
        current = receipt.previous
    retained_paths = []
    for path in reversed(entry["phase_paths"]):
        if removed[path]:
            removed[path] -= 1
        else:
            retained_paths.append(path)
    if any(removed.values()):
        raise ValueError("Cast-role receipt lacks its declared appended native phases")
    entry["phase_paths"] = list(reversed(retained_paths))
    selected = raw(selection)
    selection_hash = digest(selected)
    mask_characters(selected)
    draft = raw(raw_draft)
    mask_characters(draft["page"])
    plan = raw(prepared_plan)
    if plan["selection_sha256"] != selection_hash:
        raise ValueError("Cast-role preserved plan does not bind its actual selection")
    plan["selection_sha256"] = "derived-selection-binding"
    # The checked public meanings are retained, so their own original selection
    # binding is protected verbatim. Only the final plan's current structure
    # wrapper changes when an approved badge is projected.
    return {"entries": digest(entry), "cast": digest(cast), "selection": digest(selected),
        "raw_author_payload": digest(draft), "plan_proposal": digest(raw(plan_proposal)), "prepared_plan": digest(plan)}


def cast_role_plan_arguments(prior_inputs: Any, successor_owner: Any = None) -> dict[str, Any]:
    """Reuse approved public meanings and question maps without a new selection."""
    from pipeline.research.guide_authoring import PlanProposalV2, owner_question_maps
    from pipeline.research.guide_owner_inputs import qualified_loaded_planning_inputs
    from pipeline.research.guide_public_selection_io import qualify_public_selection
    from pipeline.research.guide_question_dependencies import accepted_roster_question_assessments
    from pipeline.research.guide_selection_corrections import provisional_rank_drafting
    from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions

    if prior_inputs.protected_authoring is None:
        raise ValueError("Cast-role plan context requires its exact protected predecessor")
    if not isinstance(prior_inputs.protected_authoring.plan_proposal, PlanProposalV2):
        return {}
    planning = qualified_loaded_planning_inputs(prior_inputs)
    owner = prior_inputs.owner_inputs
    owner.validate()
    basis = authoring_basis_with_entry_dispositions(owner.basis, owner.selection_proposal.questions,
        library=prior_inputs.library, offered_evidence_ids=owner.authorized_original_ids,
        entries=owner.entries, selection=owner.selection)
    if planning.public_selection_receipt is None:
        raise ValueError("Cast-role metadata return lacks its checked original public meanings")
    public = qualify_public_selection(planning.public_selection_receipt, owner=owner, basis=basis,
        selection=owner.selection, library=prior_inputs.library, roots=prior_inputs.artifact_roots,
        native_origins=owner.provenance.native_origins if owner.provenance else {})
    origin, current = owner_question_maps(basis, owner)
    arguments = {"effective_public_obligations": public.effective, "origin_questions": origin,
        "current_questions": current, "accepted_question_assessments": accepted_roster_question_assessments(owner)}
    if successor_owner is not None:
        successor_owner.validate()
        rank = provisional_rank_drafting(successor_owner, successor_owner.selection)
        if rank is not None:
            arguments.update(owner_inputs=successor_owner, rank_drafting_context=rank.packet())
    return arguments


def cast_role_retained_caption(prior_inputs: Any) -> tuple[GuideArtifactBinding | None, Any]:
    """Carry the exact already-authenticated caption; never draft or research one."""
    from pipeline.research.guide_authoring_artifacts import authoring_caption_binding, read_model
    from pipeline.research.guide_caption import PreparedCaption

    protected = prior_inputs.protected_authoring
    if protected is None:
        raise ValueError("Cast-role caption retention requires protected predecessor authoring")
    protected.validate(library=prior_inputs.library)
    authored = prior_inputs.authoring_artifacts
    if authored is None:
        return None, None
    ref = authoring_caption_binding(authored, prior_inputs.artifact_roots)
    if ref is None:
        return None, None
    component = read_model(ref, prior_inputs.artifact_roots, PreparedCaption)
    schema = component.schema_version
    if schema == "aag_web_component.v1":
        from pipeline.aag.guide_adapter import validate_web_component

        validate_web_component(component)
        page_id = component.page_id
    elif schema in {"prepared_aag_caption.v2", "prepared_aag_caption.v3", "prepared_aag_caption.v4"}:
        from pipeline.research.guide_aag_caption import validate_aag_caption

        validate_aag_caption(component, library=prior_inputs.library)
        page_id = component.result.page_id
    elif schema == "prepared_caption.v1":
        # Protected authoring has authenticated the original native component.
        # Retaining it must not apply a later caption prompt/policy retroactively.
        if (component.component_sha256 != digest(component.model_dump(mode="json", exclude={"component_sha256"}))
                or component.result_sha256 != digest(component.result.model_dump(mode="json"))
                or component.producer.output_sha256 != component.result_sha256):
            raise ValueError("Retained legacy caption component lost its original integrity")
        page_id = component.result.page_id
    else:
        raise ValueError("Unsupported retained caption component")
    if (not component.ready or page_id != prior_inputs.page_id
            or component.result.text != protected.raw_draft.page.at_a_glance.text):
        raise ValueError("Retained caption differs from the accepted guide's identity or exact text")
    return ref, component


def cast_role_return_context(basis: Any, entries: Any, selection: Any, scope: Any) -> dict[str, Any]:
    cast = entries.cast
    targets = set(scope.actor_role_revisions)
    if (cast is None or basis.metadata.kind != "instance" or cast.inventory.page_id != basis.metadata.id
            or selection.page_id != basis.metadata.id
            or digest(cast.model_dump(mode="json")) != scope.prior_cast_sha256
            or not targets or set(scope.actor_evidence_ids) != targets):
        raise ValueError("Cast-role scope changed its current cast, instance or exact targets")
    actors = {actor.id: actor for actor in cast.actors}
    if targets - actors.keys() or targets - {c.id for c in selection.characters}:
        raise ValueError("Cast-role target is not an existing selected actor")
    for key in targets:
        ids = scope.actor_evidence_ids[key]
        if (scope.actor_role_revisions[key] != role_state_sha256(actors[key])
                or not ids or len(set(ids)) != len(ids) or set(ids) - entries.offered_evidence_ids):
            raise ValueError("Cast-role target changed its prior roles or delivered original evidence")
    return {"page_id": basis.metadata.id, "depiction_key": cast.inventory.depiction_key,
        "opening_boundary": basis.boundary.model_dump(mode="json"),
        "prior_cast_sha256": scope.prior_cast_sha256,
        "prior_selection_sha256": digest(selection.model_dump(mode="json")),
        "actors": [actors[key].model_dump(mode="json") for key in sorted(targets)],
        "actor_role_revisions": dict(scope.actor_role_revisions),
        "actor_evidence_ids": {key: list(scope.actor_evidence_ids[key]) for key in sorted(targets)},
        "permitted_fields": sorted(ROLE_FIELDS)}


def validate_cast_role_return_scope(owner: Any, scope: Any, *, library: Any) -> dict[str, Any]:
    from pipeline.research.guide_owner_inputs import VerifiedGuideOwnerInputs

    if not isinstance(owner, VerifiedGuideOwnerInputs):
        raise ValueError("Cast-role return requires qualified retained owner inputs")
    owner.validate()
    producers = owner.provenance.producers if owner.provenance else None
    if (producers is None or scope.entries != producers.entries or scope.cast_producer != producers.cast
            or scope.selection_proposal != producers.selection_proposal or scope.selection != producers.selection
            or owner.selection_proposal is None or owner.selection is None):
        raise ValueError("Cast-role return changed its retained source/selector producer bindings")
    context = cast_role_return_context(owner.basis, owner.entries, owner.selection, scope)
    for ids in scope.actor_evidence_ids.values():
        for eid in ids:
            if eid not in owner.authorized_original_ids or library.record(eid) != owner.library.record(eid):
                raise ValueError("Cast-role return borrowed another source original")
    return context


def _row_ids(row: CastRoleReturnRow) -> set[str]:
    return set(row.no_badge_evidence_ids) | {eid for role in row.roles for eid in role.evidence_ids}


def validate_role_proposal(proposal: CastRoleReturnProposal, context: Mapping[str, Any],
        delivered_evidence_ids: Collection[str]) -> None:
    targets = set(context["actor_role_revisions"])
    if proposal.context_sha256 != digest(context):
        raise ValueError("Cast-role proposal changed its exact opening/source context")
    ids = [row.actor_id for row in proposal.rows]
    if len(set(ids)) != len(ids) or (proposal.disposition == "ready" and set(ids) != targets) or set(ids) - targets:
        raise ValueError("Cast-role proposal changed or repeated its exact actor set")
    for row in proposal.rows:
        if _row_ids(row) - set(delivered_evidence_ids):
            raise ValueError("Cast-role proposal cites originals not actually delivered")


def validate_role_assessment(check: CastRoleReturnAssessment, proposal: CastRoleReturnProposal,
        context: Mapping[str, Any], delivered_evidence_ids: Collection[str]) -> None:
    keys = [row.actor_id for row in check.rows]
    if (check.context_sha256 != digest(context) or check.proposal_sha256 != digest(proposal.model_dump(mode="json"))
            or len(set(keys)) != len(keys) or set(keys) != set(context["actor_role_revisions"])):
        raise ValueError("Cast-role assessment changed its proposal, context or exact actor set")
    for row in check.rows:
        if set(row.evidence_ids) - set(delivered_evidence_ids):
            raise ValueError("Cast-role assessment cites originals not actually delivered")
    if check.disposition == "pass" and (proposal.disposition != "ready" or
            any(not (r.supported and r.opening_safe and r.qualification_preserved) for r in check.rows)):
        raise ValueError("A passing cast-role assessment must uphold all source/opening qualifications")


def apply_cast_role_return(basis: Any, entries: Any, selection: Any, scope: Any,
        proposal: CastRoleReturnProposal, assessment: CastRoleReturnAssessment, *,
        delivered_evidence_ids: Collection[str]) -> Any:
    """Overlay only the admitted role tuple; preserve every old obligation and fact."""
    context = cast_role_return_context(basis, entries, selection, scope)
    if {eid for ids in scope.actor_evidence_ids.values() for eid in ids} - set(delivered_evidence_ids):
        raise ValueError("Cast-role return omitted its admitted original source context")
    validate_role_proposal(proposal, context, delivered_evidence_ids)
    validate_role_assessment(assessment, proposal, context, delivered_evidence_ids)
    if proposal.disposition != "ready" or assessment.disposition != "pass":
        raise ValueError("Cast-role source owner or independent source check remains blocked")
    changes = {row.actor_id: row for row in proposal.rows}
    actors = []
    for actor in entries.cast.actors:
        row = changes.get(actor.id)
        if row is None:
            actors.append(actor)
            continue
        raw = actor.proposal.model_dump(mode="json")
        raw.update(row.model_dump(mode="json", exclude={"actor_id"}))
        amended = CastActorProposal.model_validate_json(canonical_bytes(raw))
        actors.append(actor.model_copy(update={"proposal": amended}))
    cast = entries.cast.model_copy(update={"actors": actors})
    return replace(entries, cast=cast)


def _assert_role_projection(before: Any, after: Any, actor_ids: Collection[str]) -> None:
    left, right = deepcopy(before.model_dump(mode="json")), deepcopy(after.model_dump(mode="json"))
    targets = set(actor_ids)
    for value in (left, right):
        found = set()
        for actor in value["characters"]:
            if actor["id"] in targets:
                found.add(actor["id"])
                actor["initial_roles"] = "qualified-role-projection"
        if found != targets:
            raise ValueError("Role projection lost an exact selected character")
    if left != right:
        raise ValueError("Cast-role derivation changed more than targeted initial roles")


def project_cast_role_page(page: InstanceGuideV2, prior_selection: Any, selection: Any,
        actor_ids: Collection[str]) -> InstanceGuideV2:
    """No writer: preserve all text, disclosure and links while replacing exact badges."""
    _assert_role_projection(prior_selection, selection, actor_ids)
    old = {row.id: row.initial_roles for row in prior_selection.characters}
    new = {row.id: row.initial_roles for row in selection.characters}
    raw = page.model_dump(mode="json")
    targets = set(actor_ids)
    if targets - {row["id"] for row in raw["characters"]}:
        raise ValueError("Cast-role page lacks its exact selected characters")
    for actor in raw["characters"]:
        if actor["id"] in targets:
            if actor["initial_roles"] != old[actor["id"]].model_dump(mode="json"):
                raise ValueError("Cast-role page disagrees with its original selection")
            actor["initial_roles"] = new[actor["id"]].model_dump(mode="json")
    result = InstanceGuideV2.model_validate_json(canonical_bytes(raw))
    _assert_role_projection(page, result, targets)
    return result


def rebind_cast_role_authoring(
    role_result: CastRoleReturnResult, scope: Any, *, original_draft_payload: Mapping[str, Any],
    prior_bound: Any, plan_proposal: Any, parent_plan: Any, parent_selection: Any,
    parent_plan_proposal_sha256: str, selection: Any, depiction_key: str, library: Any,
    offered_evidence_ids: Collection[str], lore_targets: list[Any], source_packet: dict[str, Any],
    required_account_keys: Collection[str], allowed_account_keys: Collection[str],
    retained_link_repair: Any = None, prior_prepared: Any = None, retained_link_derivation: Any = None,
    host_owner_inputs: Any = None, rank_requirement_effects: Any = None,
    retained_plan_arguments: Mapping[str, Any] | None = None,
    retained_caption: GuideArtifactBinding | None = None, aag_caption: Any = None,
) -> Any:
    """Rebind the actual old draft with one explicitly proved role-only projection."""
    from pipeline.research.guide_authoring import AuthorDraftPayload, bind_author_prose
    from pipeline.research.guide_correction_authoring import (
        CorrectionAuthoringResult,
        _compile,
        _original_draft,
        _receipt,
        _stable_field,
        _structural_owner_ids,
        refinalize_correction_plan,
        reindex_authoring_metadata,
    )

    if (prior_prepared is None or role_result.selection != selection
            or role_result.receipt.scope_sha256 != digest(scope.model_dump(mode="json"))
            or role_result.receipt.successor_selection_sha256 != digest(selection.model_dump(mode="json"))):
        raise ValueError("Cast-role authoring lost its exact qualified result, scope or prepared predecessor")
    original = _original_draft(original_draft_payload, prior_bound, library)
    if (prior_bound.plan_sha256 != parent_plan.plan_sha256
            or prior_bound.selection_sha256 != digest(parent_selection.model_dump(mode="json"))):
        raise ValueError("Cast-role manuscript belongs to different original plan/selection wrappers")
    page = project_cast_role_page(original.page, parent_selection, selection, scope.actor_role_revisions)
    draft_value = original.model_dump(mode="json")
    draft_value["page"] = page.model_dump(mode="json")
    draft = AuthorDraftPayload.model_validate_json(canonical_bytes(draft_value))
    if host_owner_inputs is not None:
        from pipeline.research.guide_correction_assembly import (
            HOST_STRUCTURAL_SOURCE_POLICY,
            _host_structural_source_packet,
        )
        from pipeline.research.guide_delivery import merge_original_records, packet_original_records
        from pipeline.research.guide_owner_inputs import VerifiedGuideOwnerInputs

        if not isinstance(host_owner_inputs, VerifiedGuideOwnerInputs):
            raise ValueError("Cast-role source projection requires qualified successor owner inputs")
        host_owner_inputs.validate()
        if host_owner_inputs.selection != selection or host_owner_inputs.entries != role_result.entries:
            raise ValueError("Cast-role authoring changed its qualified successor owner")
        required = set(prior_bound.offered_evidence_ids) | _structural_owner_ids(host_owner_inputs)
        records = merge_original_records(host_owner_inputs.source_records, packet_original_records(prior_bound.source_packet))
        source_packet = deepcopy(source_packet)
        source_packet.setdefault("host_structural_source_closure", {"policy": HOST_STRUCTURAL_SOURCE_POLICY})
        source_packet, offered_evidence_ids = _host_structural_source_packet(source_packet, library=library,
            required_ids=required, qualified_records=records)
    plan = refinalize_correction_plan(plan_proposal, parent_plan=parent_plan, parent_selection=parent_selection,
        parent_plan_proposal_sha256=parent_plan_proposal_sha256, selection=selection, depiction_key=depiction_key,
        library=library, offered_evidence_ids=offered_evidence_ids, required_account_keys=required_account_keys,
        allowed_account_keys=allowed_account_keys, rank_requirement_effects=rank_requirement_effects,
        retained_plan_arguments=retained_plan_arguments)
    if (retained_caption is None) != (aag_caption is None):
        raise ValueError("Cast-role caption retention requires both its exact binding and component")
    caption_args = {}
    if aag_caption is not None:
        if retained_caption.canonical_payload_sha256 != digest(aag_caption.model_dump(mode="json")):
            raise ValueError("Cast-role caption binding differs from its actual retained component")
        if aag_caption.schema_version in {"aag_web_component.v1", "prepared_aag_caption.v3", "prepared_aag_caption.v4"}:
            caption_args["aag_caption"] = aag_caption
    bound = bind_author_prose(draft, prepared_plan=plan, selection=selection, library=library,
        offered_evidence_ids=offered_evidence_ids, lore_targets=lore_targets, source_packet=source_packet,
        rank_requirement_effects=rank_requirement_effects, **caption_args)
    if bound.draft.model_dump(mode="json") != draft_value:
        raise ValueError("Cast-role binding changed the retained draft beyond admitted metadata")
    proposals = original.lore_links
    effective_derivation = None
    if retained_link_derivation is not None:
        from pipeline.research.guide_correction_assembly import _old_effective
        from pipeline.research.guide_correction_output import EffectiveLinkDerivationV1

        proposals = _old_effective(prior_bound, prior_prepared, retained_link_repair, retained_link_derivation, library)
        effective_derivation = EffectiveLinkDerivationV1(
            original_bound_prose_sha256=prior_bound.bound_prose_sha256,
            original_raw_proposals_sha256=digest([r.model_dump(mode="json") for r in original.lore_links]),
            retained_repair_sha256=digest(retained_link_repair.model_dump(mode="json")) if retained_link_repair else None,
            retained_derivation_sha256=digest(retained_link_derivation.model_dump(mode="json")),
            original_effective_proposals_sha256=digest([r.model_dump(mode="json") for r in proposals]),
            successor_bound_prose_sha256=bound.bound_prose_sha256,
            successor_raw_proposals_sha256=digest([r.model_dump(mode="json") for r in bound.draft.lore_links]),
            effective_proposals_sha256=digest([r.model_dump(mode="json") for r in proposals]),
            path_map=reindex_authoring_metadata(original, bound.draft.page).path_map,
            preserved_fields=[_stable_field(original.page, r.field_path) for r in original.lore_links])
    elif retained_link_repair is not None:
        from pipeline.research.guide_authoring import LinkRepairPayload

        retained_link_repair = LinkRepairPayload.model_validate(retained_link_repair.model_dump(mode="json"))
        if retained_link_repair.bound_prose_sha256 != prior_bound.bound_prose_sha256 or lore_targets != prior_bound.lore_targets:
            raise ValueError("Cast-role return changed retained link repair authority or targets")
        if original.lore_links and not retained_link_repair.lore_links:
            raise ValueError("Cast-role return erased original link intentions")
        proposals = retained_link_repair.lore_links
    prepared = _compile(bound, proposals, library)
    expected = project_cast_role_page(prior_prepared.page, parent_selection, selection, scope.actor_role_revisions)
    if prepared.page != expected:
        raise ValueError("Cast-role compilation changed retained prose or effective links")
    base = _receipt(raw=original_draft_payload, prior=prior_bound, proposal=plan_proposal,
        plan=plan, bound=bound, prepared=prepared, binding_only=False,
        retained_repair=None if retained_link_derivation is not None else retained_link_repair)
    receipt = CastRoleAuthoringReceipt.model_validate_json(canonical_bytes({**base.model_dump(mode="json"),
        "schema_version": "cast_role_authoring_receipt.v1", "authority": role_result.receipt.authority.model_dump(mode="json"),
        "role_receipt_sha256": digest(role_result.receipt.model_dump(mode="json")),
        "retained_caption": retained_caption.model_dump(mode="json") if retained_caption is not None else None,
        "actor_ids": sorted(scope.actor_role_revisions), "prose_changed": False, "writing_calls": 0,
        "writer_phases": 0, "writer_operation_id": None}))
    return CorrectionAuthoringResult(plan, bound, prepared, receipt, effective_link_derivation=effective_derivation)


ROLE_MEANING = OPENING_RELATIONSHIP_GUIDANCE

OWNER_INSTRUCTION = ROLE_MEANING + "\n" + """Reconsider only the supplied actors' opening relationships using the delivered originals and local opening boundary. Judge the combined account: current presence, actions and interaction, any direct request concerning these actors, and the applicability of reaction metadata under the shared role definition. Establish whether hostility describes this actor's ordinary presence at this opening rather than mere combat eligibility or a later phase. It is valid to support ally, enemy, neutral, audience-specific relationships, or a source-backed withheld badge. Do not assume the previous role/no-badge decision is correct; do not optimize toward any requested label. Preserve identities, roster, presence, disclosure, ranks, questions and all prose. Return blocked if any necessary fact or applicability is unsupported. Bind context_sha256 and cite only delivered original evidence IDs."""

CHECK_INSTRUCTION = ROLE_MEANING + "\n" + """Independently assess each exact proposed opening relationship against the delivered originals and local boundary. The owner's proposal is a claim to check, not factual authority. Consider the combined current account and source qualification under the shared role definition. Check whether presence and hostility apply to this actor, version, opening, phase and audience; distinguish qualified ordinary hostility from mere combat eligibility, a request to hunt, or later combat. Judge every actor for support, opening safety and preserved qualifications; reject unsupported inferences. No new roles, prose, questions, identities, roster, rank or disclosure edits. Blocked is a valid terminal outcome; never retry toward a preferred label. Bind both supplied hashes and cite delivered originals."""


def _authority(owner: Any, scope: Any, binding: GuideArtifactBinding, roots: Mapping[str, Any]) -> Any:
    from pipeline.research.guide_correction_contracts import parse_correction_request_json

    request = parse_correction_request_json(canonical_bytes(verify_artifact_binding(binding, roots).value))
    if (request.schema_version != "guide_correction_request.v8" or request.kind != "cast_role_return"
            or request.owner != "entries" or request.work_scope != scope or request.page_id != owner.selection.page_id):
        raise ValueError("Cast-role return requires its exact admitted current V8 entry-owner request")
    return request


def _packet(owner: Any, context: Mapping[str, Any], *, proposal: CastRoleReturnProposal | None = None) -> dict[str, Any]:
    from pipeline.research.guide_research import select_guide_sources
    from pipeline.research.packets import referenced_evidence

    required = referenced_evidence(context) | {eid for ids in context["actor_evidence_ids"].values() for eid in ids}
    # Opening proof and the old actor's qualifications must accompany new evidence.
    packet = select_guide_sources(owner.library, offered_evidence_ids=owner.authorized_original_ids,
        required_evidence_ids=required, max_chars=160_000, max_records=1024)
    packet.update(subject={"id": context["page_id"]}, cast_role_context=dict(context), context_sha256=digest(context))
    if proposal is not None:
        packet.update(proposal=proposal.model_dump(mode="json"), proposal_sha256=digest(proposal.model_dump(mode="json")))
    return packet


def _phase(reference: GuideArtifactBinding, roots: Mapping[str, Any], *, native_origins: Any,
        terminal: str, role: str, packet: Mapping[str, Any], request: Any) -> Any:
    from pipeline.research.guide_correction_inputs import _completed_phase, _Root
    from pipeline.research.guide_owner_inputs import (
        authenticated_native_action,
        verify_native_producer,
    )

    root = _Root(reference.root_id, roots[reference.root_id])
    if root.read(reference.path, manifested=True)[1] != reference:
        raise ValueError("Cast-role native phase binding changed")
    origin_id = (native_origins or {}).get(reference.root_id, reference.root_id)
    origin = _Root(origin_id, roots[origin_id]) if origin_id != reference.root_id else root
    phase = _completed_phase(root, reference.path, origin=origin if origin is not root else None)
    verify_native_producer(origin, phase)
    request_value = request.model_dump(mode="json")
    if (origin.manifest["frozen"].get("run_id") != request.execution.child_run_id
            or origin.read("correction/request.json", manifested=True)[0] != request_value
            or origin.manifest["frozen"].get("guide_correction_lineage", {}).get("request_sha256") != digest(request_value)):
        raise ValueError("Cast-role native source/check changed its current admitted request")
    operation = phase.artifact["header"]["model_operation_id"]
    action, _ = authenticated_native_action(origin, operation, phase.artifact["history"])
    native = origin.read("model-operations/" + operation + "/codex-request.json")[0]
    if (action.get("name") != terminal or native.get("role") != role
            or native.get("run_id") != origin.manifest["frozen"]["run_id"]
            or phase.artifact["header"]["subject_id"] != packet["subject"]["id"]
            or any(phase.packet.get(key) != value for key, value in packet.items())):
        raise ValueError("Cast-role native owner/check changed its exact role, subject or original context")
    return phase


def _derive(owner: Any, scope: Any, proposal: CastRoleReturnProposal, check: CastRoleReturnAssessment,
        *, delivered_evidence_ids: Collection[str], library: Any, rank_discharge: Any = None) -> tuple[Any, Any]:
    from pipeline.research.guide_entries import finalize_selection

    entries = apply_cast_role_return(owner.basis, owner.entries, owner.selection, scope, proposal, check,
        delivered_evidence_ids=delivered_evidence_ids)
    selection = finalize_selection(owner.selection_proposal, basis=owner.basis, entries=entries, library=library,
        rank_discharge=rank_discharge)
    _assert_role_projection(owner.selection, selection, scope.actor_role_revisions)
    return entries, selection


def qualify_cast_role_return(owner: Any, scope: Any, *, receipt: CastRoleReturnReceipt | Mapping[str, Any],
        roots: Mapping[str, Any], library: Any, authority_binding: GuideArtifactBinding,
        native_origins: Any = None, rank_discharge: Any = None) -> CastRoleReturnResult:
    """Reopen real native proof and reproduce its permitted result from old owners."""
    from pipeline.research.guide_delivery import (
        merge_original_records,
        phase_original_records,
        validate_original_records,
    )
    from pipeline.research.guide_owner_inputs import owner_state

    record = CastRoleReturnReceipt.model_validate(receipt)
    context = validate_cast_role_return_scope(owner, scope, library=library)
    request = _authority(owner, scope, authority_binding, roots)
    if (record.authority != authority_binding or record.scope_sha256 != digest(scope.model_dump(mode="json"))
            or record.context_sha256 != digest(context) or record.previous != owner.entries.source_packet.get(RECEIPT_KEY)):
        raise ValueError("Cast-role receipt changed its request, exact scope or predecessor")
    page = context["page_id"]
    source = _phase(record.owner_phase, roots, native_origins=native_origins,
        terminal="submit_cast_role_return", role=page + "-research", packet=_packet(owner, context), request=request)
    proposal = CastRoleReturnProposal.model_validate(source.artifact["payload"])
    assessment = _phase(record.assessment_phase, roots, native_origins=native_origins,
        terminal="submit_cast_role_return_assessment", role=page + "-review", packet=_packet(owner, context, proposal=proposal), request=request)
    check = CastRoleReturnAssessment.model_validate(assessment.artifact["payload"])
    if source.artifact["header"]["model_operation_id"] == assessment.artifact["header"]["model_operation_id"]:
        raise ValueError("Cast-role independent check reused the source-owner operation")
    for phase in (source, assessment):
        validate_original_records(library, phase_original_records(phase))
        validate_original_records(owner.library, phase_original_records(phase))
    source_ids, check_ids = phase_original_records(source), phase_original_records(assessment)
    validate_role_proposal(proposal, context, source_ids)
    validate_role_assessment(check, proposal, context, check_ids)
    required = {eid for ids in scope.actor_evidence_ids.values() for eid in ids}
    if (required - source_ids.keys() or required - check_ids.keys()
            or (source_ids.keys() | check_ids.keys()) - owner.authorized_original_ids):
        raise ValueError("Cast-role source/check omitted required originals or borrowed foreign evidence")
    originals = merge_original_records(source_ids, check_ids)
    entries, selection = _derive(owner, scope, proposal, check,
        delivered_evidence_ids=source_ids.keys() & check_ids.keys(), library=library, rank_discharge=rank_discharge)
    if (record.proposal_sha256 != digest(proposal.model_dump(mode="json"))
            or record.assessment_sha256 != digest(check.model_dump(mode="json"))
            or record.original_records_sha256 != digest(originals)
            or record.successor_entries_sha256 != digest(owner_state(entries))
            or record.successor_selection_sha256 != digest(selection.model_dump(mode="json"))):
        raise ValueError("Cast-role receipt does not reproduce its exact native source decision and role-only result")
    entries = replace(entries, source_packet={**entries.source_packet, RECEIPT_KEY: record.model_dump(mode="json")},
        phase_paths=(*entries.phase_paths, record.owner_phase.path, record.assessment_phase.path))
    return CastRoleReturnResult(entries, selection, record, originals)


def run_cast_role_return(run: Any, owner: Any, scope: Any, *, authority_binding: GuideArtifactBinding,
        rank_discharge: Any = None) -> CastRoleReturnResult:
    from pipeline.research.guide_correction_inputs import _completed_phase
    from pipeline.research.guide_delivery import merge_original_records, phase_original_records
    from pipeline.research.guide_owner_inputs import (
        _current_root,
        owner_producer_binding,
        owner_state,
    )

    root = _current_root(run)
    roots = {**owner.artifact_roots, root.root_id: root.path}
    _authority(owner, scope, authority_binding, roots)
    context = validate_cast_role_return_scope(owner, scope, library=run.library)
    page = context["page_id"]
    source = run.phase(page, "component-cast-role-owner", page + "-research", CastRoleReturnProposal,
        OWNER_INSTRUCTION, _packet(owner, context), terminal="submit_cast_role_return", max_turns=2,
        source_tools=False, semantic_validator=lambda value, ids: validate_role_proposal(value, context, ids))
    proposal = CastRoleReturnProposal.model_validate(source.payload.model_dump(mode="json"))
    if proposal.disposition != "ready":
        raise ValueError("Cast-role source owner remains blocked")
    independent = run.phase(page, "component-cast-role-independent", page + "-review", CastRoleReturnAssessment,
        CHECK_INSTRUCTION, _packet(owner, context, proposal=proposal), terminal="submit_cast_role_return_assessment",
        max_turns=1, source_tools=False,
        semantic_validator=lambda value, ids: validate_role_assessment(value, proposal, context, ids))
    check = CastRoleReturnAssessment.model_validate(independent.payload.model_dump(mode="json"))
    if source.artifact_path is None or independent.artifact_path is None:
        raise ValueError("Cast-role owner/check requires saved native producers")
    first = _completed_phase(_current_root(run), source.artifact_path)
    second = _completed_phase(_current_root(run), independent.artifact_path)
    originals = merge_original_records(phase_original_records(first), phase_original_records(second))
    entries, selection = _derive(owner, scope, proposal, check,
        delivered_evidence_ids=set(originals), library=run.library, rank_discharge=rank_discharge)
    record = CastRoleReturnReceipt(authority=authority_binding, scope_sha256=digest(scope.model_dump(mode="json")),
        context_sha256=digest(context), owner_phase=owner_producer_binding(run, source.artifact_path),
        assessment_phase=owner_producer_binding(run, independent.artifact_path),
        proposal_sha256=digest(proposal.model_dump(mode="json")), assessment_sha256=digest(check.model_dump(mode="json")),
        original_records_sha256=digest(originals), successor_entries_sha256=digest(owner_state(entries)),
        successor_selection_sha256=digest(selection.model_dump(mode="json")),
        previous=owner.entries.source_packet.get(RECEIPT_KEY))
    return qualify_cast_role_return(owner, scope, receipt=record, roots={**roots, _current_root(run).root_id: _current_root(run).path},
        library=run.library, authority_binding=authority_binding,
        native_origins=owner.provenance.native_origins if owner.provenance else {}, rank_discharge=rank_discharge)


def qualified_cast_role_owner_inputs(run: Any, retained: Any, result: CastRoleReturnResult, *,
        authority_binding: GuideArtifactBinding, artifact_roots: Mapping[str, Any] | None = None,
        rank_discharge: Any = None) -> Any:
    """Seal only a result reproduced from its actual source/check operations."""
    from pipeline.research.guide_correction_contracts import parse_correction_request_json
    from pipeline.research.guide_delivery import merge_original_records
    from pipeline.research.guide_owner_inputs import _current_root, _verified_owner_inputs

    retained.validate()
    root = _current_root(run)
    roots = {**retained.artifact_roots, **dict(artifact_roots or {}), root.root_id: root.path}
    request = parse_correction_request_json(canonical_bytes(verify_artifact_binding(authority_binding, roots).value))
    reproduced = qualify_cast_role_return(retained, request.work_scope, receipt=result.receipt,
        roots=roots, library=run.library, authority_binding=authority_binding,
        native_origins=retained.provenance.native_origins if retained.provenance else {}, rank_discharge=rank_discharge)
    if reproduced != result:
        raise ValueError("Cast-role owner successor differs from its actual native producer replay")
    records = merge_original_records(retained.source_records, reproduced.original_records)
    owners = {key: set(value) for key, value in retained.by_owner.items()}
    owners.setdefault("entries", set()).update(reproduced.original_records)
    refs = [*retained.producer_bindings, authority_binding, result.receipt.owner_phase, result.receipt.assessment_phase]
    return _verified_owner_inputs(basis=retained.basis, entries=result.entries, library=run.library,
        records=records, by_owner=owners, producer_bindings=refs, selection_proposal=retained.selection_proposal,
        selection=result.selection, provenance=retained.provenance, artifact_roots=roots)


@dataclass(frozen=True)
class VerifiedCastRoleReturn:
    """Existing owner-factory capability, bound to one cold-reproduced role return."""

    prior_loaded: Any
    result: CastRoleReturnResult
    _digest: str
    _capability: Any

    @property
    def prior(self) -> Any:
        return self.prior_loaded.owner_inputs

    def _snapshot(self) -> str:
        from pipeline.research.guide_owner_inputs import owner_state

        return digest({"prior": self.prior.snapshot_sha256,
            "entries": owner_state(self.result.entries), "selection": self.result.selection.model_dump(mode="json"),
            "receipt": self.result.receipt.model_dump(mode="json"), "original_records": self.result.original_records})

    def validate(self, entries: Any, proposal: Any, selection: Any) -> None:
        from pipeline.research.guide_owner_inputs import _CAPABILITY

        self.prior.validate()
        if (self._capability is not _CAPABILITY or self._snapshot() != self._digest
                or entries != self.result.entries or proposal != self.prior.selection_proposal
                or selection != self.result.selection):
            raise ValueError("Qualified cast-role owner component changed after cold reproduction")


def qualify_loaded_cast_role_return(loaded: Any) -> VerifiedCastRoleReturn | None:
    """Replay the admitted prior owner and both real new native source judgments."""
    from pathlib import Path

    from pipeline.research.guide_correction_contracts import parse_correction_request_json
    from pipeline.research.guide_correction_inputs import _Root, load_accepted_component_inputs
    from pipeline.research.guide_owner_inputs import (
        _CAPABILITY,
        _qualified_rank_component_from_bundle,
        owner_state,
    )
    from pipeline.research.results import _verify_correction_result

    raw = loaded.entries.source_packet.get(RECEIPT_KEY)
    if raw is None:
        return None
    receipt = CastRoleReturnReceipt.model_validate(raw)
    authority = receipt.authority
    request = parse_correction_request_json(canonical_bytes(verify_artifact_binding(authority, loaded.artifact_roots).value))
    if request.schema_version != "guide_correction_request.v8" or request.kind != "cast_role_return":
        raise ValueError("Cast-role successor lacks its exact V8 owner request")
    current = _Root(authority.root_id, loaded.artifact_roots[authority.root_id])
    _verify_correction_result(current.path, current.manifest, current.read("guide-report.json", manifested=True)[0])
    parent = _Root(request.parent_manifest.root_id, loaded.artifact_roots[request.parent_manifest.root_id])
    if parent.manifest_binding != request.parent_manifest or request.page_id != loaded.page_id:
        raise ValueError("Cast-role predecessor manifest or subject changed")
    prior = load_accepted_component_inputs(parent.path, loaded.page_id,
        seed_root=Path(loaded.source_seed_path).parent.parent / ("cast-role-prior-" + request.parent_manifest.raw_sha256),
        lineage_roots=loaded.artifact_roots, work_scope=request.work_scope)
    rank = (_qualified_rank_component_from_bundle(prior.owner_inputs.provenance, prior)
        if prior.owner_inputs.provenance is not None else None)
    result = qualify_cast_role_return(prior.owner_inputs, request.work_scope, receipt=receipt,
        roots=loaded.artifact_roots, library=loaded.library, authority_binding=authority,
        native_origins=prior.owner_inputs.provenance.native_origins if prior.owner_inputs.provenance else {},
        rank_discharge=rank.rank_discharge if rank is not None else None)
    if (owner_state(result.entries) != owner_state(loaded.entries)
            or prior.selection_proposal != loaded.selection_proposal or result.selection != loaded.selection):
        raise ValueError("Loaded cast-role state differs from its exact predecessor and native source/check result")
    token = VerifiedCastRoleReturn(prior, result, "", _CAPABILITY)
    return replace(token, _digest=token._snapshot())

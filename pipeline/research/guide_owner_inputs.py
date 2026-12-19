"""Verified decisions and originals shared by forward and correction consumers.

A saved bundle names inputs; it does not authorize them. Admission verifies the
bound native deliveries and re-runs the existing domain finalizers before an
in-memory capability can supply inherited originals to another owner.
"""
from __future__ import annotations

import base64
import json
from collections.abc import Collection, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Self, cast

from pydantic import Field, TypeAdapter, field_serializer, model_validator

from pipeline.contracts.guide_v2 import SHA256, InstanceGuideV2
from pipeline.research.archive_read_context import archive_identity_path
from pipeline.research.guide_authoring import (
    ApprovedLoreTarget,
    BoundAuthorProse,
    CurrentLoreCatalogEligibility,
    GuideSelection,
    LoreLinkOccurrence,
    PlanProposal,
    PreparedDraft,
    PreparedGuidePlan,
)
from pipeline.research.guide_correction_contracts import (
    GuideArtifactBinding,
    GuideCorrectionInputRole,
    verify_artifact_binding,
)
from pipeline.research.guide_correction_output import EffectiveLinkDerivationV1
from pipeline.research.guide_entries import GuideEntries, SelectionProposal
from pipeline.research.guide_research import GuideBasis, select_guide_sources
from pipeline.research.historical_verification import (
    exclude_current_output,
    historical_verification_operation,
)
from pipeline.research.models import EditorialModel, Text
from pipeline.research.packets import referenced_evidence
from pipeline.research.runtime import canonical_bytes, digest

Owner = Literal["basis", "entries", "selection"]


def owner_state(value: Any) -> dict[str, Any]:
    """Stable semantic snapshot for the existing set-bearing host dataclasses."""
    result = TypeAdapter(type(value)).dump_python(value, mode="json")
    for key in ("offered_evidence_ids", "offered_documents"):
        if key in result:
            result[key] = sorted(result[key])
    return cast(dict[str, Any], result)


def authoring_basis_frame(basis: GuideBasis) -> dict[str, Any]:
    """Bind runtime guide constraints without changing old serialization hashes."""
    result = owner_state(basis)
    result["boundary"] = basis.boundary.model_dump(mode="json")
    return result


def _qualified_basis_frame(basis: GuideBasis, qualified: GuideBasis) -> GuideBasis:
    """Restore guide-only boundary fields from their qualified owning summary.

    Persisted GuideBasis uses the legacy base boundary annotation. The common
    loader/current owner retains the actual GuideBoundaryCheckPayload subtype;
    that independently qualified object, rather than a planner packet, supplies
    any omitted guide-only scope decisions.
    """
    from dataclasses import replace

    from pipeline.research.guide_models import GuideBoundaryCheckPayload

    if owner_state(basis)["boundary"] != owner_state(qualified)["boundary"]:
        raise ValueError("Authoring boundary differs from its qualified owning basis")
    if isinstance(qualified.boundary, GuideBoundaryCheckPayload):
        if (isinstance(basis.boundary, GuideBoundaryCheckPayload)
                and basis.boundary != qualified.boundary):
            raise ValueError("Authoring guide scope differs from its qualified owning boundary")
        return replace(basis, boundary=qualified.boundary.model_copy(deep=True))
    return basis


class OwnerSourceSegment(EditorialModel):
    root_id: Text
    operations: list[Text]
    start_view: SHA256
    final_view: SHA256
    journal_prefix: Text = "sources/results/"


class OwnerSourcePrefix(EditorialModel):
    """Actual failed request prefix admitted for source delivery, never decisions."""
    artifact: GuideArtifactBinding
    operation_id: Text


class OwnerInputProducers(EditorialModel):
    basis_root_id: Text
    basis_prefix: str = ""
    entries: GuideArtifactBinding
    roster_floor: GuideArtifactBinding | None = None
    cast: GuideArtifactBinding | None = None
    selection_proposal: GuideArtifactBinding | None = None
    selection: GuideArtifactBinding | None = None
    maps: dict[str, GuideArtifactBinding] = Field(default_factory=dict)


class OwnerInputLink(EditorialModel):
    """An existing input receipt's exact bound hash/reference to another artifact."""
    source: GuideArtifactBinding
    target: GuideArtifactBinding
    kind: Literal["raw_sha256", "artifact_binding"]


class OwnerInputManifest(EditorialModel):
    """Hash inventory of inherited input files, separately from decision authority."""
    manifest: GuideArtifactBinding
    files: list[GuideArtifactBinding]
    files_member: Literal["files", "artifacts"] = "files"


class OwnerProviderArchive(EditorialModel):
    root_id: Text
    directory: Text
    files: dict[Text, SHA256]


class OwnerStoryQuestionAugmentation(EditorialModel):
    """Exact native story plus a verified, host-retained question assessment."""
    story_producer: GuideArtifactBinding
    question_packet: GuideArtifactBinding


class OwnerRankDependencies(EditorialModel):
    """Read-only proof closure; none of these objects becomes a mutable owner."""
    page: GuideArtifactBinding
    prepared_draft: GuideArtifactBinding
    source_review: GuideArtifactBinding
    review_result: GuideArtifactBinding
    plan_proposal: GuideArtifactBinding
    prepared_plan: GuideArtifactBinding
    author_draft: GuideArtifactBinding
    bound_prose: GuideArtifactBinding
    metadata_audit: GuideArtifactBinding


class OwnerRankDerivation(EditorialModel):
    derivation: GuideArtifactBinding
    original_proposal: GuideArtifactBinding
    original_selection: GuideArtifactBinding
    original_page: GuideArtifactBinding
    source_review: GuideArtifactBinding
    metadata_audit: GuideArtifactBinding


class _OwnerInputData(EditorialModel):
    page_id: Text
    depiction_key: Text
    basis: GuideBasis
    entries: GuideEntries
    selection_proposal: SelectionProposal | None = None
    selection: GuideSelection | None = None
    producers: OwnerInputProducers
    initial_source_view: GuideArtifactBinding
    source_store_root_id: Text | None = None
    source_segments: list[OwnerSourceSegment] = Field(min_length=1)
    source_prefixes: list[OwnerSourcePrefix] = Field(default_factory=list)
    immutable_inputs: list[GuideArtifactBinding] = Field(default_factory=list)
    lineage_links: list[OwnerInputLink] = Field(default_factory=list)
    inherited_input_manifests: list[OwnerInputManifest] = Field(default_factory=list)
    rank_dependencies: OwnerRankDependencies | None = None
    native_origins: dict[str, str] = Field(default_factory=dict)
    native_phases: list[GuideArtifactBinding] = Field(default_factory=list)
    provider_archives: list[OwnerProviderArchive] = Field(default_factory=list)
    rank_derivation: OwnerRankDerivation | None = None
    story_question_augmentation: OwnerStoryQuestionAugmentation | None = None

    @field_serializer("basis", "entries")
    def stable_host_state(self, value: Any) -> dict[str, Any]:
        return owner_state(value)

    @model_validator(mode="after")
    def coherent_subject(self) -> Self:
        if self.basis.metadata.id != self.page_id or (self.selection and self.selection.page_id != self.page_id):
            raise ValueError("Owner-input bundle belongs to a different page")
        if (self.selection is None) != (self.selection_proposal is None):
            raise ValueError("Owner-input selection requires its exact proposal")
        if len({(row.root_id, operation) for row in self.source_segments for operation in row.operations}) != sum(
                len(row.operations) for row in self.source_segments):
            raise ValueError("Owner-input source history repeats an operation")
        return self


class GuideOwnerInputState(_OwnerInputData):
    """Manifested producer state; contains no self-referencing final manifest."""
    schema_version: Literal["guide_owner_input_state.v1"] = "guide_owner_input_state.v1"
    frozen_digest: SHA256
    producer_root_id: Text
    artifact_roots: dict[str, str] = Field(default_factory=dict)


class GuideOwnerInputBundle(_OwnerInputData):
    """Closed-parent export, bound externally to the terminal manifest."""
    schema_version: Literal["guide_owner_inputs.v1"] = "guide_owner_inputs.v1"
    parent_manifest: GuideArtifactBinding


class GuideOwnerInputStateV2(_OwnerInputData):
    """Current saved identity; V1 bytes and default fields remain unchanged."""
    schema_version: Literal["guide_owner_input_state.v2"] = "guide_owner_input_state.v2"
    frozen_digest: SHA256
    producer_root_id: Text
    artifact_roots: dict[str, str] = Field(default_factory=dict)
    authoring_output: GuideArtifactBinding | None = None
    reviewed_output: GuideArtifactBinding | None = None


class GuideOwnerInputBundleV2(_OwnerInputData):
    schema_version: Literal["guide_owner_inputs.v2"] = "guide_owner_inputs.v2"
    parent_manifest: GuideArtifactBinding
    authoring_output: GuideArtifactBinding | None = None
    reviewed_output: GuideArtifactBinding | None = None


def parse_owner_input_state(value: Any) -> GuideOwnerInputState | GuideOwnerInputStateV2:
    model: Any = {"guide_owner_input_state.v1": GuideOwnerInputState,
             "guide_owner_input_state.v2": GuideOwnerInputStateV2}.get(value.get("schema_version"))
    if model is None:
        raise ValueError("Unsupported owner-input state version")
    return cast(GuideOwnerInputState | GuideOwnerInputStateV2, model.model_validate_json(canonical_bytes(value)))


def parse_owner_input_bundle(value: Any) -> GuideOwnerInputBundle | GuideOwnerInputBundleV2:
    model: Any = {"guide_owner_inputs.v1": GuideOwnerInputBundle,
             "guide_owner_inputs.v2": GuideOwnerInputBundleV2}.get(value.get("schema_version"))
    if model is None:
        raise ValueError("Unsupported owner-input bundle version")
    return cast(GuideOwnerInputBundle | GuideOwnerInputBundleV2, model.model_validate_json(canonical_bytes(value)))


def owner_bundle_from_state(state: Any, parent_manifest: GuideArtifactBinding) -> Any:
    return parse_owner_input_bundle({
        **state.model_dump(mode="json", exclude={"schema_version", "frozen_digest", "producer_root_id", "artifact_roots"}),
        "schema_version": "guide_owner_inputs.v2" if isinstance(state, GuideOwnerInputStateV2) else "guide_owner_inputs.v1",
        "parent_manifest": parent_manifest.model_dump(mode="json")})


class ProtectedAuthoringRecipe(EditorialModel):
    """Original authored work, kept separately from a later entry decision.

    These bindings are an inventory, not permission. Loading the recipe repeats
    the original entry, selection, plan, writer and link finalizers.
    """
    schema_version: Literal["guide_protected_authoring.v1"] = "guide_protected_authoring.v1"
    owner: GuideOwnerInputBundle
    plan_proposal: GuideArtifactBinding
    prepared_plan: GuideArtifactBinding
    author_draft: GuideArtifactBinding
    bound_prose: GuideArtifactBinding
    prepared_draft: GuideArtifactBinding
    page: GuideArtifactBinding
    link_repair: GuideArtifactBinding | None = None
    authoring_receipt: GuideArtifactBinding | None = None


class ProtectedAuthoringRecipeV2(EditorialModel):
    schema_version: Literal["guide_protected_authoring.v2"] = "guide_protected_authoring.v2"
    owner: GuideOwnerInputBundle | GuideOwnerInputBundleV2
    authoring_output: GuideArtifactBinding
    plan_proposal: GuideArtifactBinding
    prepared_plan: GuideArtifactBinding
    author_draft: GuideArtifactBinding
    bound_prose: GuideArtifactBinding
    prepared_draft: GuideArtifactBinding
    page: GuideArtifactBinding
    link_repair: GuideArtifactBinding | None = None
    authoring_receipt: GuideArtifactBinding | None = None


def parse_protected_authoring_recipe(value: Any) -> ProtectedAuthoringRecipe | ProtectedAuthoringRecipeV2:
    model: Any = {"guide_protected_authoring.v1": ProtectedAuthoringRecipe,
             "guide_protected_authoring.v2": ProtectedAuthoringRecipeV2}.get(value.get("schema_version"))
    if model is None:
        raise ValueError("Unsupported protected authoring version")
    return cast(ProtectedAuthoringRecipe | ProtectedAuthoringRecipeV2, model.model_validate_json(canonical_bytes(value)))


_CAPABILITY = object()


@dataclass(frozen=True)
class VerifiedGuideOwnerInputs:
    basis: GuideBasis
    entries: GuideEntries
    selection_proposal: SelectionProposal | None
    selection: GuideSelection | None
    library: Any
    source_records: Mapping[str, dict[str, Any]]
    by_owner: Mapping[str, frozenset[str]]
    producer_bindings: tuple[GuideArtifactBinding, ...]
    snapshot_sha256: str
    _capability: object
    provenance: GuideOwnerInputBundle | GuideOwnerInputBundleV2 | None = None
    artifact_roots: Mapping[str, Path] = field(default_factory=dict)

    @property
    def authorized_original_ids(self) -> frozenset[str]:
        return frozenset().union(*self.by_owner.values())

    def validate(self) -> None:
        if self._capability is not _CAPABILITY or self.snapshot_sha256 != _snapshot(
                self.basis, self.entries, self.selection_proposal, self.selection, self.source_records, self.by_owner,
                self.producer_bindings, self.provenance, self.artifact_roots):
            raise ValueError("Verified owner inputs changed after qualification")


_AUTHORING_CAPABILITY = object()


@dataclass(frozen=True)
class VerifiedProtectedAuthoringInputs:
    """An old manuscript remains protected while its replacement entries evolve."""
    owner_inputs: VerifiedGuideOwnerInputs
    plan_proposal: Any
    prepared_plan: Any
    raw_draft: Any
    original_draft_payload: dict[str, Any]
    bound_prose: Any
    prepared_draft: Any
    retained_link_repair: Any
    recipe: ProtectedAuthoringRecipe | ProtectedAuthoringRecipeV2
    _capability: object = field(repr=False)
    _digest: str = field(repr=False)
    rank_requirement_effects: Any = field(default=None, repr=False)
    native_planning_origin: Any = field(default=None, repr=False)
    retained_predecessor: Any = field(default=None, repr=False)

    @property
    def selection(self) -> Any:
        return self.owner_inputs.selection

    @property
    def artifact_roots(self) -> Mapping[str, Path]:
        return self.owner_inputs.artifact_roots

    @property
    def artifact_roles(self) -> tuple[GuideCorrectionInputRole, ...]:
        return (GuideCorrectionInputRole(role="author_draft", artifacts=(self.recipe.author_draft,), absence=None),)

    def _snapshot(self) -> str:
        value = {"owner": self.owner_inputs.snapshot_sha256,
            "recipe": self.recipe.model_dump(mode="json"), "raw": self.original_draft_payload,
            **{name: getattr(self, name).model_dump(mode="json") if getattr(self, name) is not None else None
               for name in ("plan_proposal", "prepared_plan", "raw_draft", "bound_prose", "prepared_draft", "retained_link_repair")}}
        if self.rank_requirement_effects is not None:
            value["rank_requirement_effects"] = self.rank_requirement_effects._snapshot()
        if self.native_planning_origin is not None:
            value["native_planning_origin"] = self.native_planning_origin._digest
        if self.retained_predecessor is not None:
            value["retained_predecessor"] = self.retained_predecessor._digest
        return digest(value)

    def validate(self, *, library: Any) -> None:
        from pipeline.research.guide_delivery import validate_original_records

        self.owner_inputs.validate()
        if self._capability is not _AUTHORING_CAPABILITY or self._digest != self._snapshot():
            raise ValueError("Protected authoring changed after qualification")
        if self.rank_requirement_effects is not None:
            from pipeline.research.guide_retained_authoring import RetainedRequirements
            effect = self.rank_requirement_effects
            if isinstance(effect, RetainedRequirements):
                effect.validate_plan(self.plan_proposal, self.selection)
                effect.validate_draft(self.raw_draft, self.selection)
            else:
                from pipeline.research.guide_selection_corrections import QualifiedRankRequirements

                effect = self.rank_requirement_effects
                if not isinstance(effect, QualifiedRankRequirements) or self.recipe.owner.rank_derivation is None:
                    raise ValueError("Protected rank disposition lacks its qualified explicit recipe")
                effect.validate_plan(self.plan_proposal, self.selection)
                effect.validate_draft(self.raw_draft, self.selection)
                record = verify_artifact_binding(self.recipe.owner.rank_derivation.derivation, self.artifact_roots).value
                if (record.get("schema_version") != "host_rank_coverage_return.v1"
                        or record["context_sha256"] != digest(effect.context.packet_context)
                        or record["satisfied_plan_dependencies"] != sorted(effect.plan_dependency_hashes)
                        or record["satisfied_warning_indices"] != {str(i): v for i,v in effect.satisfied_warning_indices.items()}):
                    raise ValueError("Protected rank disposition changed its authenticated host derivation")
        validate_original_records(library, self.owner_inputs.source_records)
        if isinstance(self.recipe, ProtectedAuthoringRecipeV2):
            verify_artifact_binding(self.recipe.authoring_output, self.owner_inputs.artifact_roots)
        for name in ("plan_proposal", "prepared_plan", "author_draft", "bound_prose", "prepared_draft", "page", "link_repair", "authoring_receipt"):
            reference = getattr(self.recipe, name)
            if reference is not None:
                verify_artifact_binding(reference, self.owner_inputs.artifact_roots)


def qualified_protected_authoring_inputs(loaded: Any, *, owner: VerifiedGuideOwnerInputs,
                              phases: Sequence[Any], _depth: int = 0,
                              recorded_qualification: GuideArtifactBinding | None = None,
                              source_coverage_return: _VerifiedSourceCoverageReturn | None = None,
                              cast_role_return: Any = None,
                              rank_component_handoff: Any = None
        ) -> tuple[VerifiedProtectedAuthoringInputs | None, VerifiedGuideOwnerInputs, VerifiedCurrentManuscriptQualification | None]:
    """Reproduce an existing immutable recipe, or record one from a qualified parent.

    This uses the already admitted reader and native inventory. It neither imports
    sources again nor makes the old selection the current entry owner's selection.
    """
    from dataclasses import replace
    from hashlib import sha256

    from pipeline.evaluation.store import create_only
    from pipeline.research.guide_authoring import (
        AuthorDraftPayload,
        BoundAuthorProse,
        LinkRepairPayload,
        PreparedDraft,
        bind_author_prose,
        finalize_bound_links,
        finalize_guide_plan,
    )
    from pipeline.research.guide_correction_inputs import _completed_phase, _Root
    from pipeline.research.guide_delivery import phase_original_records
    from pipeline.research.guide_entries import EntryMapPayload, finalize_selection

    native_planning_origin = None
    retained_predecessor = None
    owner.validate()
    if _depth >= 16:
        raise ValueError("Protected authoring derivation chain is cyclic or too deep")
    if owner.provenance is None:
        return None, owner, None
    roots = dict(owner.artifact_roots)
    cached_roots = {phase.root.root_id: phase.root for phase in phases}

    def root_at(root_id: str) -> Any:
        if root_id not in cached_roots:
            cached_roots[root_id] = _Root(root_id, roots[root_id])
        root = cached_roots[root_id]
        if archive_identity_path(root.path) != archive_identity_path(Path(roots[root_id])):
            raise ValueError("Protected producer namespace changed")
        return root
    candidates = []
    for reference in owner.provenance.immutable_inputs:
        value = verify_artifact_binding(reference, roots).value
        if isinstance(value, dict) and value.get("schema_version") in {"guide_protected_authoring.v1", "guide_protected_authoring.v2"}:
            candidates.append((reference, parse_protected_authoring_recipe(value)))
    if len(candidates) > 1:
        raise ValueError("Protected authoring has ambiguous immutable recipes")
    previous_recipe_refs = {ref.model_dump_json() for ref, _ in candidates}
    if candidates and loaded.raw_draft is not None:
        old_raw = verify_artifact_binding(candidates[0][1].author_draft, roots).value
        if old_raw.get("payload", old_raw) != loaded.raw_draft.model_dump(mode="json"):
            # A genuine later writer supersedes the protected context. The old
            # recipe remains nested in its authenticated predecessor inventory.
            candidates = []

    def whole(reference: GuideArtifactBinding) -> GuideArtifactBinding:
        verify_artifact_binding(reference, roots)
        root = root_at(reference.root_id)
        return cast(GuideArtifactBinding, root.read(reference.path, manifested=True)[1])

    role_rows = loaded.artifact_roles
    recipe_owner = deepcopy(owner.provenance)
    recoverable = loaded.bound_prose is not None and loaded.prepared_draft is not None
    if not candidates and not recoverable:
        recovered = _protected_original_request_inputs(loaded, owner=owner)
        if recovered is not None:
            recipe_owner, role_rows = recovered
            recoverable = True
    current_artifacts = getattr(loaded, "authoring_artifacts", None)
    current_reference = getattr(loaded, "authoring_reference", None)
    recipe: ProtectedAuthoringRecipe | ProtectedAuthoringRecipeV2
    if current_artifacts is not None and current_reference is not None:
        from pipeline.research.guide_authoring_artifacts import (
            HostCompositionProducerV1,
            HostCompositionProducerWeb,
            SavedGuideOutputV1,
            read_model,
        )

        saved = read_model(current_artifacts.saved_output, roots, SavedGuideOutputV1)
        effective = (verify_artifact_binding(current_artifacts.effective_links, roots).value
                     if current_artifacts.effective_links is not None else {})
        recipe = ProtectedAuthoringRecipeV2(owner=recipe_owner, authoring_output=current_reference,
            plan_proposal=current_artifacts.plan_proposal, prepared_plan=current_artifacts.prepared_plan,
            author_draft=current_artifacts.draft, bound_prose=current_artifacts.bound_prose,
            prepared_draft=saved.prepared_draft, page=saved.page,
            link_repair=current_artifacts.effective_links if effective.get("header", {}).get("schema_version") == "LinkRepair.v1" else None,
            authoring_receipt=(current_artifacts.producer.composition_receipt
                if isinstance(current_artifacts.producer, (HostCompositionProducerV1, HostCompositionProducerWeb)) else current_artifacts.derivation_receipt))
        seed = archive_identity_path(Path(loaded.source_seed_path).parent)
        recipe_root = "protected-authoring-" + loaded.parent_run_id
        roots[recipe_root] = seed
        data = canonical_bytes(recipe.model_dump(mode="json"))
        path = "protected-authoring/" + digest(recipe.model_dump(mode="json")) + ".json"
        create_only(seed / path, data)
        recipe_reference = GuideArtifactBinding(root_id=recipe_root, path=path,
            raw_sha256=sha256(data).hexdigest(), canonical_payload_sha256=digest(recipe.model_dump(mode="json")))
    elif candidates:
        recipe_reference, recipe = candidates[0]
    elif recoverable:
        def role(name: str) -> GuideArtifactBinding:
            refs = [ref for row in role_rows if row.role == name for ref in row.artifacts
                if ref.json_member is None or ref.json_member == "payload"]
            if len(refs) != 1:
                raise ValueError("Protected authoring lacks one exact original role: " + name)
            return whole(refs[0])

        writer = role("author_draft")
        writer_root = root_at(writer.root_id)
        revision = writer.path.rsplit("guide-draft-", 1)[-1].removesuffix(".json")
        prefix = writer.path.rsplit("/", 1)[0] + "/"
        bound_ref = writer_root.read(prefix + f"guide-bound-prose-{revision}.json", manifested=True)[1]
        link_path = prefix + f"guide-links-{revision}.json"
        link_ref = writer_root.read(link_path, manifested=True)[1] if link_path in writer_root.files else None
        recipe = ProtectedAuthoringRecipe(owner=cast(GuideOwnerInputBundle, recipe_owner),
            plan_proposal=role("plan_proposal"), prepared_plan=role("prepared_plan"), author_draft=writer,
            bound_prose=bound_ref, prepared_draft=role("prepared_draft"), page=role("page"), link_repair=link_ref,
            authoring_receipt=writer_root.read("correction/authoring-receipt.json", manifested=True)[1]
                if "correction/authoring-receipt.json" in writer_root.files else None)
        seed = archive_identity_path(Path(loaded.source_seed_path).parent)
        recipe_root = "protected-authoring-" + loaded.parent_run_id
        roots[recipe_root] = seed
        data = canonical_bytes(recipe.model_dump(mode="json"))
        path = "protected-authoring/" + digest(recipe.model_dump(mode="json")) + ".json"
        create_only(seed / path, data)
        recipe_reference = GuideArtifactBinding(root_id=recipe_root, path=path,
            raw_sha256=sha256(data).hexdigest(), canonical_payload_sha256=digest(recipe.model_dump(mode="json")))
    else:
        return None, owner, None

    verify_bundle_bindings(recipe.owner, roots)
    if (owner_state(recipe.owner.basis) != owner_state(loaded.basis)
            or recipe.owner.page_id != loaded.page_id or recipe.owner.depiction_key != loaded.depiction_key):
        raise ValueError("Protected authoring belongs to a different basis or depiction")
    # Resolve each actual producer in its original namespace, not the current
    # child's identically named path or an inferred predecessor filename.
    def native(reference: GuideArtifactBinding) -> Any:
        whole_ref = whole(reference)
        root = root_at(whole_ref.root_id)
        origin_id = recipe.owner.native_origins.get(root.root_id, root.root_id)
        origin = root_at(origin_id)
        phase = _completed_phase(root, whole_ref.path, origin=origin if origin is not root else None)
        verify_native_producer(origin, phase)
        if phase.artifact["header"]["subject_id"] != loaded.page_id:
            raise ValueError("Protected authoring producer belongs to another page")
        return phase

    def typed_value(reference: GuideArtifactBinding, model: Any) -> Any:
        raw = verify_artifact_binding(reference, roots).value
        if model is PreparedGuidePlan:
            from pipeline.research.guide_authoring import decode_prepared_guide_plan

            return decode_prepared_guide_plan(raw)
        return model.model_validate_json(canonical_bytes(raw))

    if recipe.owner.producers.selection_proposal is None or recipe.owner.selection is None:
        raise ValueError("Protected authoring lacks its original selected decisions")
    rank_inputs = replace(loaded, selection=recipe.owner.selection,
        selection_proposal=recipe.owner.selection_proposal, entries=recipe.owner.entries)
    if rank_component_handoff is not None and not isinstance(rank_component_handoff, _QualifiedLoadedRankComponent):
        raise ValueError("Protected authoring needs an actual same-load rank handoff")
    rank_component = (rank_component_handoff.for_inputs(recipe.owner, rank_inputs)
        if rank_component_handoff is not None else None)
    if rank_component is None:
        rank_component = _qualified_rank_component_from_bundle(recipe.owner, rank_inputs)
    selection_reference = (recipe.owner.rank_derivation.original_proposal if rank_component is not None
        else recipe.owner.producers.selection_proposal)
    selection_value = verify_artifact_binding(selection_reference, roots).value
    if selection_value.get("schema_version") == "host_rank_selection_proposal.v1":
        from types import SimpleNamespace

        selector, proposal = _selection_predecessor_producer(SimpleNamespace(
            proposal=selection_reference, entries=recipe.owner.producers.entries), roots,
            native_origins=recipe.owner.native_origins)
    else:
        selector = native(selection_reference)
        proposal = SelectionProposal.model_validate(selector.artifact["payload"])
    if rank_component is not None:
        proposal = rank_component.proposal
    children = selection_producer_children(selector)
    map_proposals = {}
    for route, reference in recipe.owner.producers.maps.items():
        phase = native(reference)
        matches = [row for row in EntryMapPayload.model_validate(phase.artifact["payload"]).entries if row.route_key == route]
        if len(matches) != 1:
            raise ValueError("Protected authoring map lacks its exact native route")
        map_proposals[route] = matches[0]
    # The common loader has already reconstructed this exact owning basis from
    # its native summary. Keep its runtime GuideBoundaryCheckPayload subtype:
    # the historical dataclass serialization uses BoundaryCheckPayload and can
    # omit guide-only fields such as question_scope_decisions. The complete
    # serialized basis equality above still protects every retained base field.
    old = replace(loaded, basis=_qualified_basis_frame(recipe.owner.basis, loaded.basis), entries=recipe.owner.entries,
        selection=recipe.owner.selection, selection_proposal=proposal, child_guides=children,
        artifact_roots=roots, map_proposals=map_proposals)
    question_bindings = _normal_owner_question_bindings(recipe.owner, old)
    source_component = source_coverage_return
    if old.entries.source_packet.get("source_coverage_return") is None:
        source_component = None
    elif cast_role_return is None and (source_component is None or source_component.result.entries != old.entries or source_component.result.selection != old.selection):
        source_component = qualify_loaded_source_coverage_return(old)
    if source_component is not None:
        source_component.validate(old.entries, old.selection_proposal, old.selection)
        qualified_maps = referenced_evidence(source_component.prior.entries.map_resolutions)
    else:
        qualified_maps = (referenced_evidence(cast_role_return.prior.entries.map_resolutions) if cast_role_return is not None else
            _requalify_entry_state(recipe.owner, old, question_bindings=question_bindings))
    reproduced_selection = (cast_role_return.result.selection if cast_role_return is not None else
        rank_component.selection if rank_component is not None else
        finalize_selection(proposal, basis=old.basis, entries=old.entries, library=old.library, child_guides=children))
    if proposal != recipe.owner.selection_proposal or reproduced_selection != old.selection:
        raise ValueError("Protected authoring selection does not reproduce")
    from pipeline.research.guide_authoring_artifacts import (
        GuideAuthoringArtifactsV1,
        HostCompositionProducerV1,
        HostCompositionProducerWeb,
        HostDerivationProducerV1,
        read_model,
        validate_authoring_artifacts,
    )

    current_record = read_model(recipe.authoring_output, roots, GuideAuthoringArtifactsV1) if isinstance(recipe, ProtectedAuthoringRecipeV2) else None
    if current_record is not None:
        validate_authoring_artifacts(current_record, roots, native_origins=recipe.owner.native_origins)
        from pipeline.research.guide_authoring_artifacts import (
            GuideAuthoringArtifactsV2,
            validate_composition_frame,
        )

        if isinstance(current_record, GuideAuthoringArtifactsV2):
            validate_composition_frame(current_record, roots, old.basis)
    retained_composition = None
    retained_prose_request = None
    if current_record is not None and isinstance(current_record.producer, (HostCompositionProducerV1, HostCompositionProducerWeb)):
        from pipeline.research.guide_retained_authoring import composition_retained_options
        body_ref = current_record.producer.body_phase
        body_root = root_at(body_ref.root_id)
        body_origin = root_at(recipe.owner.native_origins.get(body_ref.root_id, body_ref.root_id))
        body_native = _completed_phase(body_root, body_ref.path, origin=body_origin if body_origin is not body_root else None)
        options = composition_retained_options(body_native.packet, roots=roots, library=loaded.library)
        retained_composition = options.get("retained_context")
        retained_prose_request = options.get("prose_request")
    composed = current_record is not None and isinstance(current_record.producer, (HostCompositionProducerV1, HostCompositionProducerWeb))
    host = current_record is not None and isinstance(current_record.producer, (HostDerivationProducerV1, HostCompositionProducerV1, HostCompositionProducerWeb))
    planner = native(recipe.plan_proposal)
    manuscript_phase = None if host else native(recipe.author_draft)
    from pipeline.research.guide_authoring import PlanProposalV2, decode_plan_proposal

    plan_proposal = decode_plan_proposal(planner.artifact["payload"])
    plan = typed_value(recipe.prepared_plan, PreparedGuidePlan)
    native_plan_matches = planner.packet.get("guide_selection") == old.selection.model_dump(mode="json")
    if native_plan_matches and not isinstance(plan_proposal, PlanProposalV2) and finalize_guide_plan(plan_proposal, selection=old.selection, depiction_key=loaded.depiction_key,
            library=loaded.library, offered_evidence_ids=set(phase_original_records(planner)),
            required_account_keys=planner.packet["required_chapter_account_keys"],
            allowed_account_keys=planner.packet["allowed_chapter_account_keys"], mode=plan.mode) != plan:
        raise ValueError("Protected authoring plan does not reproduce")
    raw_value = verify_artifact_binding(recipe.author_draft, roots).value
    raw = AuthorDraftPayload.model_validate(raw_value.get("payload", raw_value))
    bound = typed_value(recipe.bound_prose, BoundAuthorProse)
    # Historical packet/audit authentication and current catalog qualification
    # run independently in _qualify_current_manuscript_parts below. Do not ask
    # today's interpreter to regenerate the old offered-catalog judgment.
    if manuscript_phase is not None:
        if bind_author_prose(raw, prepared_plan=plan, selection=old.selection, library=loaded.library,
                offered_evidence_ids=set(phase_original_records(manuscript_phase)), lore_targets=bound.lore_targets,
                source_packet=bound.source_packet) != bound:
            raise ValueError("Protected bound manuscript does not reproduce")
    native_context = None
    if manuscript_phase is not None:
        native_context = _validate_historical_native_writer_context(recipe=recipe, bound=bound,
            selection=old.selection, plan=plan, roots=roots, library=loaded.library,
            authenticated_writer_phase=manuscript_phase)
    prepared = typed_value(recipe.prepared_draft, PreparedDraft)
    repair = None
    retained_derivation: Any = None
    if recipe.link_repair is not None:
        linker = native(recipe.link_repair)
        repair = LinkRepairPayload.model_validate(linker.artifact["payload"])
        if linker.packet.get("bound_prose_sha256") != bound.bound_prose_sha256:
            raise ValueError("Protected linker input belongs to a different bound manuscript")
        if (prepared.link_assembly is None or prepared.link_assembly.original_proposals != repair.lore_links
                or linker.artifact["payload"] != repair.model_dump(mode="json")):
            raise ValueError("Protected repair differs from its exact accepted proposal artifact")
        attached = referenced_evidence(prepared.link_assembly.assembled_proposals)
        if attached - phase_original_records(linker).keys():
            raise ValueError("Protected link witnesses were absent from their own native delivery")
    else:
        attached = referenced_evidence(prepared.link_assembly.assembled_proposals) if prepared.link_assembly else set()
        if manuscript_phase is not None and attached - phase_original_records(manuscript_phase).keys():
            raise ValueError("Protected link witnesses were absent from their own native delivery")
    if verify_artifact_binding(recipe.page, roots).value != prepared.page.model_dump(mode="json"):
        raise ValueError("Protected prepared page differs from its exact saved artifact")
    old = replace(old, plan_proposal=plan_proposal, prepared_plan=plan, raw_draft=raw,
        original_draft_payload=raw.model_dump(mode="json"), bound_prose=bound, prepared_draft=prepared,
        artifact_roles=tuple(row for row in old.artifact_roles if row.role != "plan_proposal") + (
            GuideCorrectionInputRole(
                role="plan_proposal", artifacts=(recipe.plan_proposal,), absence=None),))
    if current_record is not None:
        # The declared component/host producer remains the original writer authority.
        # An unfinished child need not have emitted another authoring record.
        old = replace(old, authoring_artifacts=current_record, authoring_reference=recipe.authoring_output)
    # This replays the exact historical owner's declared closure. The current
    # import's additional provider context belongs only to the current owner.
    old_owner = qualify_loaded_owner_inputs(old, phases, provenance=recipe.owner, qualified_map_sources=qualified_maps,
        include_imported_provider_closure=False, source_coverage_return=source_component, cast_role_return=cast_role_return)
    if retained_composition is not None:
        from pipeline.research.guide_retained_authoring import conserve_retained_authoring_originals
        old_owner = conserve_retained_authoring_originals(old_owner, retained_composition.current, library=loaded.library)
    from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions

    assert old_owner.selection_proposal is not None
    frame = authoring_basis_with_entry_dispositions(old_owner.basis, old_owner.selection_proposal.questions,
        library=loaded.library, offered_evidence_ids=set(old_owner.authorized_original_ids),
        entries=old_owner.entries, selection=old_owner.selection)
    if composed:
        from pipeline.research.guide_authoring_artifacts import validate_composition_owner

        validate_composition_owner(current_record, roots, owner=old_owner, basis=frame, library=loaded.library)
    if retained_composition is not None:
        retained_composition.validate_current(old_owner, old.selection, plan)
        if plan_proposal != retained_composition.current.plan_proposal:
            raise ValueError("Retained composition changed its accepted native plan proposal")
        native_planning_origin = retained_composition.origin_planning
        retained_predecessor = retained_composition.current
    elif native_plan_matches and (not host or composed):
        planner_root = root_at(recipe.plan_proposal.root_id)
        native_root = root_at(recipe.owner.native_origins.get(planner_root.root_id, planner_root.root_id))
        native_planning_origin = _qualified_planning_inputs(old_owner, root=planner_root, native_root=native_root, phase=planner,
            prepared=recipe.prepared_plan, basis=frame, depiction_key=loaded.depiction_key, library=loaded.library)
    else:
        # An explicit existing authoring receipt can rebind the original native
        # plan to an authorized structural correction. Re-run that owner; do
        # not pretend its original native request carried the later selection.
        from pipeline.research.guide_correction_authoring import (
            GuideCorrectionAuthoringReceiptV2,
            GuideCorrectionAuthoringReceiptV3,
            GuideCorrectionAuthoringReceiptV4,
            parse_correction_authoring_receipt,
            rebind_unchanged_author_draft,
            refinalize_correction_plan,
            replay_targeted_correction,
            require_current_receipt_qualification,
            resolve_historical_correction_receipt,
            retained_effective_link_derivation,
            verify_dependent_planning_return,
        )

        if recipe.authoring_receipt is None:
            raise ValueError("Protected plan lacks its original authoring frame or exact host refinalization")
        parsed_receipt = parse_correction_authoring_receipt(verify_artifact_binding(recipe.authoring_receipt, roots).value)
        if isinstance(parsed_receipt, GuideCorrectionAuthoringReceiptV3):
            historical_inventory = resolve_historical_correction_receipt(parsed_receipt, roots=roots)
            receipt = historical_inventory.operation
        else:
            historical_inventory = None
            receipt = parsed_receipt
        prior_owner = old_owner
        if current_record is not None and current_record.predecessor is not None:
            assert old_owner.provenance is not None
            parent_provenance = deepcopy(old_owner.provenance)
            parent_provenance.immutable_inputs = [current_record.predecessor]
            prior_owner = _verified_owner_inputs(basis=old_owner.basis, entries=old_owner.entries, library=loaded.library,
                records=old_owner.source_records, by_owner=old_owner.by_owner, producer_bindings=old_owner.producer_bindings,
                selection_proposal=old_owner.selection_proposal, selection=old_owner.selection,
                provenance=parent_provenance, artifact_roots=roots)
        if cast_role_return is not None:
            prior_inputs = cast_role_return.prior_loaded
            prior, prior_qualification = prior_inputs.protected_authoring, prior_inputs.current_manuscript_qualification
        elif rank_component is not None:
            prior_inputs = rank_component.requirement_effects.context.inputs
            prior, prior_qualification = prior_inputs.protected_authoring, prior_inputs.current_manuscript_qualification
        else:
            prior, _, prior_qualification = qualified_protected_authoring_inputs(replace(old, raw_draft=None, bound_prose=None, prepared_draft=None,
                    authoring_artifacts=None, authoring_reference=None),
                owner=prior_owner, phases=phases, _depth=_depth + 1,
                recorded_qualification=historical_inventory.envelope.qualification if historical_inventory is not None else None)
        if prior is None:
            raise ValueError("Protected host plan lacks its qualified original planning context")
        if isinstance(receipt, GuideCorrectionAuthoringReceiptV4):
            from pipeline.research.guide_correction_contracts import parse_correction_request_json
            from pipeline.research.guide_decision_context import entry_question_state

            request = parse_correction_request_json(canonical_bytes(verify_artifact_binding(receipt.request, roots).value))
            returned = verify_dependent_planning_return(receipt.dependent_planning, request,
                prior_proposal=prior.plan_proposal,
                current_questions=entry_question_state(old_owner.entries).effective_questions,
                roots=roots, native_origins=recipe.owner.native_origins)
            if returned != plan_proposal:
                raise ValueError("Protected host plan differs from its exact linked-question planning return")
        elif prior.plan_proposal != plan_proposal:
            raise ValueError("Protected host plan lacks its qualified original planning context")
        operation_bound = prior.bound_prose
        operation_prepared = prior.prepared_draft
        operation_derivation = retained_effective_link_derivation(prior, roots)
        if historical_inventory is not None:
            if prior_qualification is None:
                raise ValueError("Historical envelope lost its exact OLD-to-WORKING qualification")
            require_current_receipt_qualification(historical_inventory, prior_qualification,
                roots=roots, library=loaded.library)
            if prior_qualification.historical is not prior:
                raise ValueError("Historical qualification selected another protected predecessor")
            operation_bound = prior_qualification.working_bound
            operation_prepared = prior_qualification.working_prepared
            operation_derivation = prior_qualification.working_effective_derivation
        elif prior_qualification is not None and prior_qualification.projection_required:
            raise ValueError("A required historical projection needs its explicit V3 receipt envelope")
        if receipt.schema_version == "cast_role_authoring_receipt.v1":
            from pipeline.research.guide_cast_role_return import cast_role_plan_arguments
        reproduced_plan = (finalize_guide_plan(plan_proposal, selection=old.selection, depiction_key=loaded.depiction_key,
            library=loaded.library, offered_evidence_ids=set(old_owner.authorized_original_ids),
            required_account_keys=planner.packet["required_chapter_account_keys"],
            allowed_account_keys=planner.packet["allowed_chapter_account_keys"], mode=prior.prepared_plan.mode)
            if isinstance(receipt, GuideCorrectionAuthoringReceiptV4) else
            refinalize_correction_plan(plan_proposal, parent_plan=prior.prepared_plan,
                parent_selection=prior.selection, parent_plan_proposal_sha256=digest(plan_proposal.model_dump(mode="json")),
                selection=old.selection, depiction_key=loaded.depiction_key, library=loaded.library,
                offered_evidence_ids=set(old_owner.authorized_original_ids),
                required_account_keys=planner.packet["required_chapter_account_keys"],
                allowed_account_keys=planner.packet["allowed_chapter_account_keys"],
                rank_requirement_effects=rank_component.requirement_effects if rank_component is not None else None,
                retained_plan_arguments=(cast_role_plan_arguments(cast_role_return.prior_loaded, successor_owner=old_owner)
                    if receipt.schema_version == "cast_role_authoring_receipt.v1" else None)))
        if (receipt.original_draft_payload_sha256 != digest(prior.original_draft_payload)
                or receipt.original_bound_prose_sha256 != operation_bound.bound_prose_sha256
                or receipt.original_selection_sha256 != digest(prior.selection.model_dump(mode="json"))
                or receipt.original_plan_sha256 != prior.prepared_plan.plan_sha256
                or receipt.successor_bound_prose_sha256 != bound.bound_prose_sha256
                or receipt.successor_selection_sha256 != digest(old.selection.model_dump(mode="json"))
                or receipt.successor_plan_sha256 != plan.plan_sha256
                or reproduced_plan != plan):
            raise ValueError("Protected host authoring refinalization does not reproduce")
        if host and isinstance(receipt, GuideCorrectionAuthoringReceiptV2):
            _, actual_records = replay_targeted_correction(receipt, prior=prior, owner=old_owner,
                plan=plan, bound=bound, prepared=prepared, roots=roots, library=loaded.library,
                qualification=prior_qualification if historical_inventory is not None else None,
                historical_inventory=historical_inventory)
            from pipeline.research.guide_delivery import merge_original_records

            old_owner = _verified_owner_inputs(basis=old_owner.basis, entries=old_owner.entries, library=loaded.library,
                records=merge_original_records(old_owner.source_records, prior.owner_inputs.source_records, actual_records),
                by_owner={**old_owner.by_owner, "retained_authoring": set(prior.owner_inputs.authorized_original_ids),
                          "targeted_native_originals": set(actual_records)}, producer_bindings=old_owner.producer_bindings,
                selection_proposal=old_owner.selection_proposal, selection=old_owner.selection,
                provenance=old_owner.provenance, artifact_roots=roots)
            repair = prior.retained_link_repair
            retained_derivation = EffectiveLinkDerivationV1.model_validate_json(canonical_bytes(
                verify_artifact_binding(receipt.effective_link_derivation, roots).value))
            attached = referenced_evidence(prepared.link_assembly.assembled_proposals) if prepared.link_assembly else set()
        elif host:
            rebound_factory = rebind_unchanged_author_draft
            rebound_options = {}
            if rank_component is not None and (operation_bound.source_packet.get("aag_visual_component")
                    or operation_bound.source_packet.get("aag_web_component")):
                from pipeline.research.guide_cast_role_return import cast_role_retained_caption
                _, retained_caption = cast_role_retained_caption(prior_inputs)
                if getattr(retained_caption, "schema_version", None) in {
                        "aag_web_component.v1", "prepared_aag_caption.v3", "prepared_aag_caption.v4"}:
                    rebound_options["aag_caption"] = retained_caption
            if receipt.schema_version == "cast_role_authoring_receipt.v1":
                from functools import partial

                from pipeline.research.guide_cast_role_return import rebind_cast_role_authoring
                from pipeline.research.guide_correction_contracts import (
                    parse_correction_request_json,
                )
                if cast_role_return is None:
                    raise ValueError("Cast-role manuscript lost its qualified source/check derivation")
                role_request = parse_correction_request_json(canonical_bytes(verify_artifact_binding(receipt.authority, roots).value))
                from pipeline.research.guide_cast_role_return import (
                    cast_role_plan_arguments,
                    cast_role_retained_caption,
                )
                caption_ref, caption = cast_role_retained_caption(cast_role_return.prior_loaded)
                if caption_ref != receipt.retained_caption:
                    raise ValueError("Cold role authoring changed its exact accepted caption component")
                rebound_factory = partial(rebind_cast_role_authoring, cast_role_return.result, role_request.work_scope,
                    retained_plan_arguments=cast_role_plan_arguments(cast_role_return.prior_loaded, successor_owner=old_owner),
                    retained_caption=caption_ref, aag_caption=caption)
            rebound = rebound_factory(**rebound_options, original_draft_payload=prior.original_draft_payload,
                prior_bound=operation_bound, plan_proposal=plan_proposal, parent_plan=prior.prepared_plan,
                parent_selection=prior.selection, parent_plan_proposal_sha256=digest(plan_proposal.model_dump(mode="json")),
                selection=old.selection, depiction_key=loaded.depiction_key, library=loaded.library,
                offered_evidence_ids=bound.offered_evidence_ids, lore_targets=bound.lore_targets,
                source_packet=bound.source_packet, required_account_keys=planner.packet["required_chapter_account_keys"],
                allowed_account_keys=planner.packet["allowed_chapter_account_keys"], retained_link_repair=prior.retained_link_repair,
                prior_prepared=operation_prepared, retained_link_derivation=operation_derivation,
                host_owner_inputs=old_owner if bound.source_packet.get("host_structural_source_closure") else None,
                rank_requirement_effects=rank_component.requirement_effects if rank_component is not None else None)
            if rebound.bound != bound or rebound.prepared != prepared or rebound.receipt != receipt:
                raise ValueError("Protected binding-only host manuscript does not reproduce")
            if rebound.effective_link_derivation is not None and (current_record is None or current_record.effective_links is None
                    or verify_artifact_binding(current_record.effective_links, roots).value != rebound.effective_link_derivation.model_dump(mode="json")):
                raise ValueError("Protected binding-only effective-link derivation does not reproduce")
            repair = prior.retained_link_repair
            retained_derivation = rebound.effective_link_derivation or receipt
            attached = referenced_evidence(prepared.link_assembly.assembled_proposals) if prepared.link_assembly else set()
    if host and not composed and current_record is not None and (
            cast_role_return is not None or rank_component is not None or recipe.owner.rank_derivation is not None):
        from pipeline.research.guide_retained_authoring import conserve_retained_authoring_originals
        retained_predecessor = prior
        native_planning_origin = prior.native_planning_origin
        old_owner = conserve_retained_authoring_originals(old_owner, prior, library=loaded.library)
    provenance = deepcopy(owner.provenance)
    provenance.immutable_inputs = [ref for ref in provenance.immutable_inputs
        if ref.model_dump_json() not in previous_recipe_refs] + [recipe_reference]
    from pipeline.research.guide_delivery import merge_original_records

    # Selected compiled label witnesses are host-attached originals, distinct
    # from optional native context_evidence_ids. Their actual producer delivery
    # and full compiler result were checked above; retain precisely this closure.
    old_owner = _verified_owner_inputs(basis=old_owner.basis, entries=old_owner.entries, library=loaded.library,
        records=old_owner.source_records, by_owner={**old_owner.by_owner, "compiled_links": attached},
        producer_bindings=old_owner.producer_bindings, selection_proposal=old_owner.selection_proposal,
        selection=old_owner.selection, provenance=old_owner.provenance, artifact_roots=old_owner.artifact_roots)
    raw_original_ids = referenced_evidence(raw)
    if composed:
        from pipeline.research.guide_authoring_artifacts import HostCompositionProducerV2

        if isinstance(current_record.producer, HostCompositionProducerV2):
            from pipeline.research.guide_caption import PreparedCaption

            component = read_model(current_record.producer.prepared_caption, roots, PreparedCaption)
            if component.schema_version in {"prepared_aag_caption.v3", "prepared_aag_caption.v4"}:
                # The exact composition was authenticated above, including body
                # isolation. Its used visual references retain their component
                # proof; only text IDs enter protected original-source authority.
                visual = {row.id for row in component.brief.visual_observations}
                raw_original_ids -= visual & set(component.result.evidence_ids)
    if cast_role_return is not None:
        from pipeline.research.guide_cast_role_return import cast_role_retained_caption
        _, component = cast_role_retained_caption(cast_role_return.prior_loaded)
        if getattr(component, "schema_version", None) in {"prepared_aag_caption.v3", "prepared_aag_caption.v4"}:
            raw_original_ids -= {row.id for row in component.brief.visual_observations} & set(component.result.evidence_ids)
    protected_ids = raw_original_ids | referenced_evidence(plan_proposal, repair) | attached
    if protected_ids - old_owner.authorized_original_ids:
        raise ValueError("Protected authored fields lack their exact producer original authority")
    protected_records = {key: old_owner.source_records[key] for key in protected_ids}
    updated_owner = _verified_owner_inputs(basis=owner.basis, entries=owner.entries, library=loaded.library,
        records=merge_original_records(owner.source_records, protected_records),
        by_owner={**owner.by_owner, "protected_authoring": protected_ids}, producer_bindings=owner.producer_bindings,
        selection_proposal=owner.selection_proposal, selection=owner.selection, provenance=provenance, artifact_roots=roots)
    from pipeline.research.stage import _code_fingerprints, _code_profile

    parts = None
    if prepared.link_assembly is not None:
        parts = _qualify_current_manuscript_parts(recipe=recipe, owner=old_owner, bound=bound, prepared=prepared,
            plan=plan, repair=repair, library=loaded.library, code_profile=_code_profile(),
            code_sha256=digest(_code_fingerprints(_code_profile())),
            authenticated_writer_phase=manuscript_phase, retained_effective_derivation=retained_derivation,
            recorded_qualification=recorded_qualification, historical_native_context=native_context,
            rank_requirement_effects=(retained_composition.requirements_for(raw, retained_prose_request)
                if retained_composition is not None else rank_component.requirement_effects if rank_component is not None else None))
    else:
        # An ordinary pending draft has no accepted effective-link set. Preserve
        # its existing strict path; do not invent a current projection/approval.
        from pipeline.research.guide_authoring import _lore_label_witnesses, prepare_unlinked_draft

        _lore_label_witnesses(bound.lore_targets, library=loaded.library,
            offered_evidence_ids=bound.offered_evidence_ids)
        try:
            reproduced = finalize_bound_links(bound, raw.lore_links, library=loaded.library)
        except ValueError as error:
            if current_record is None or current_record.link_state != "pending":
                raise
            reproduced = prepare_unlinked_draft(bound, str(error))
        if reproduced != prepared:
            raise ValueError("Protected pending manuscript does not reproduce")
    result = VerifiedProtectedAuthoringInputs(old_owner, plan_proposal, plan, raw, raw.model_dump(mode="json"),
        bound, prepared, repair, recipe, _AUTHORING_CAPABILITY, "",
        rank_requirement_effects=(retained_composition.requirements_for(raw, retained_prose_request)
            if retained_composition is not None else rank_component.requirement_effects if rank_component is not None else None),
        native_planning_origin=native_planning_origin, retained_predecessor=retained_predecessor)
    result = replace(result, _digest=result._snapshot())
    current = _seal_current_manuscript(result, parts) if parts is not None else None
    # The current capability carries the immutable recipe and namespace. It is
    # deliberately separate from the old selected authoring capability above.
    return result, updated_owner, current



def protected_authoring_inputs(loaded: Any, *, owner: VerifiedGuideOwnerInputs,
                              phases: Sequence[Any], _depth: int = 0
        ) -> tuple[VerifiedProtectedAuthoringInputs | None, VerifiedGuideOwnerInputs]:
    """Compatibility API; callers unable to carry a required projection stop."""
    protected, inherited, qualification = qualified_protected_authoring_inputs(
        loaded, owner=owner, phases=phases, _depth=_depth)
    if qualification is not None and qualification.projection_required:
        raise ValueError("Current manuscript qualification is required; use the explicit three-value loader API")
    return protected, inherited


def _original_child_normalized_entries(entries: GuideEntries, *, request: Any,
        historical: Mapping[str, Path], library: Any) -> GuideEntries:
    """Replay the ordinary import's bound child-navigation preparation."""
    from pipeline.research.guide_correction_inputs import _Root
    from pipeline.research.guide_entries import resolve_child_metadata
    from pipeline.research.projection import PageMetadata

    verify_artifact_binding(request.parent_manifest, historical)
    parent = _Root(request.parent_manifest.root_id, historical[request.parent_manifest.root_id])
    if parent.manifest_binding != request.parent_manifest:
        raise ValueError("Original child preparation changed its parent manifest")
    child_path = f"editorial/{request.page_id}/guide-child-metadata.json"
    if child_path not in parent.files:
        raise ValueError("Original child preparation lacks manifested child metadata")
    raw = parent.read(child_path, manifested=True)[0]
    children = tuple(PageMetadata(**row) for row in raw["child_guides"])
    role = next((row for row in request.inputs if row.role == "child_metadata"), None)
    if role is None or not role.artifacts:
        raise ValueError("Original child preparation lacks its bound child metadata")
    adapter = TypeAdapter(tuple[PageMetadata, ...])
    for reference in role.artifacts:
        bound = verify_artifact_binding(reference, historical).value
        if adapter.validate_json(canonical_bytes(bound)) != children:
            raise ValueError("Original child preparation differs from its bound child metadata")
    resolved = resolve_child_metadata(children, entries=entries, library=library)
    if tuple(resolved.child_guides) != children:
        raise ValueError("Original child metadata does not reproduce")
    return resolved.entries


def verify_original_entry_role(request: Any, *, artifact_roots: Mapping[str, Path],
        library: Any) -> tuple[GuideArtifactBinding, GuideEntries]:
    """Verify the raw owner and its exact prepared input companions.

    This is a binding/host-derivation check, not native or source authority.
    Owning finalizers still authenticate and validate the returned raw state.
    """
    roles = [row for row in request.inputs if row.role == "entries"]
    if len(roles) != 1 or not roles[0].artifacts:
        raise ValueError("Original entries role is missing or ambiguous")
    references = roles[0].artifacts
    owning = [reference for reference in references if reference.json_member is None]
    if (len(owning) != 1
            or any(reference.json_member != "entries" for reference in references if reference != owning[0])):
        raise ValueError("Original entries role lacks one whole producer and explicit entries companions")
    verified = [(reference, TypeAdapter(GuideEntries).validate_json(canonical_bytes(
        verify_artifact_binding(reference, artifact_roots).value))) for reference in references]
    entries = next(value for reference, value in verified if reference == owning[0])
    expected = owner_state(entries)
    normalized = None
    for _, companion in verified:
        value = owner_state(companion)
        if value == expected:
            continue
        if normalized is None:
            if library is None:
                raise ValueError("Original entries preparation requires its admitted source reader")
            normalized = owner_state(_original_child_normalized_entries(entries,
                request=request, historical=artifact_roots, library=library))
        if value != normalized:
            raise ValueError("Original entries companion changed its whole qualified state")
    return owning[0], entries


def _protected_original_request_inputs(loaded: Any, *, owner: VerifiedGuideOwnerInputs
        ) -> tuple[GuideOwnerInputBundle | GuideOwnerInputBundleV2, tuple[GuideCorrectionInputRole, ...]] | None:
    """Recover old protected context from an actual correction's bound inputs.

    This supports an earlier producer which persisted accepted entries before
    it knew how to retain their protected manuscript. The actual old request,
    its manifested namespace and all its companion bindings remain mandatory.
    """
    from pipeline.research.guide_authoring import AuthorDraftPayload, PreparedDraft
    from pipeline.research.guide_correction_contracts import parse_correction_request_json
    from pipeline.research.guide_correction_inputs import _Root

    root = _Root(loaded.parent_manifest.root_id, loaded.parent_root)
    if root.manifest_binding != loaded.parent_manifest or "correction/request.json" not in root.files:
        return None
    selected = root.manifest.get("guide_owner_input_states", {}).get(loaded.page_id)
    if selected is None:
        return None
    state = parse_owner_input_state(root.read(selected, manifested=True)[0])
    if state.frozen_digest != root.manifest["frozen_digest"] or owner_state(state.entries) != owner_state(owner.entries):
        raise ValueError("Original protected context changed its accepted owner state")
    historical = {**owner.artifact_roots, **{key: Path(path) for key, path in state.artifact_roots.items()}}
    request = parse_correction_request_json(canonical_bytes(root.read("correction/request.json", manifested=True)[0]))
    if (request.execution.child_run_id != loaded.parent_run_id or request.page_id != loaded.page_id
            or request.depiction_key != loaded.depiction_key):
        raise ValueError("Original protected context changed its owning correction")
    rows: dict[str, GuideCorrectionInputRole] = {row.role: row for row in request.inputs}
    required = ("entries", "selection_proposal", "selection", "plan_proposal", "prepared_plan", "author_draft", "prepared_draft", "page")
    if not any(row.field_name == "retained_author_payload" for row in request.preserved_records):
        return None
    if any(name not in rows or not rows[name].artifacts for name in required):
        raise ValueError("Original protected authoring has incomplete bound roles")
    verify_artifact_binding(request.parent_manifest, historical)
    refs: dict[str, GuideArtifactBinding] = {}
    values: dict[str, Any] = {}
    entry_reference, original_entries = verify_original_entry_role(request,
        artifact_roots=historical, library=loaded.library)
    for name in required:
        if name == "entries":
            if archive_identity_path(Path(historical[entry_reference.root_id])) != archive_identity_path(Path(owner.artifact_roots[entry_reference.root_id])):
                raise ValueError("Original protected producer alias conflicts with the admitted namespace")
            refs[name], values[name] = entry_reference, owner_state(original_entries)
            continue
        owning = [ref for ref in rows[name].artifacts if ref.json_member in {None, "payload"}]
        if len(owning) != 1:
            raise ValueError("Original protected authoring has ambiguous bound role: " + name)
        reference = owning[0]
        value = verify_artifact_binding(reference, historical).value
        def semantic(raw: Any) -> Any:
            if name in {"author_draft", "selection_proposal", "plan_proposal"} and isinstance(raw, dict) and "header" in raw:
                return raw["payload"]
            return raw
        value = semantic(value)
        # Normalized input companions are checked in their ORIGINAL namespace,
        # before the new import replaces its correction-seed alias.
        for companion in rows[name].artifacts:
            companion_value = semantic(verify_artifact_binding(companion, historical).value)
            if companion_value == value:
                continue
            raise ValueError("Original protected authoring companion changed: " + name)
        if archive_identity_path(Path(historical[reference.root_id])) != archive_identity_path(Path(owner.artifact_roots[reference.root_id])):
            raise ValueError("Original protected producer alias conflicts with the admitted namespace")
        refs[name], values[name] = reference, value
    raw = AuthorDraftPayload.model_validate(values["author_draft"])
    prepared = PreparedDraft.model_validate(values["prepared_draft"])
    preserved = {(row.target_key, row.field_name): row.canonical_sha256 for row in request.preserved_records}
    if (preserved.get((loaded.page_id, "retained_author_payload")) != digest(raw.model_dump(mode="json"))
            or request.parent_page_sha256 != prepared.page_sha256
            or values["page"] != prepared.page.model_dump(mode="json")):
        raise ValueError("Original protected manuscript differs from its explicit preservation scope")
    old_entries = TypeAdapter(GuideEntries).validate_json(canonical_bytes(values["entries"]))
    old_proposal = SelectionProposal.model_validate(values["selection_proposal"])
    old_selection = GuideSelection.model_validate(values["selection"])
    assert owner.provenance is not None
    provenance = deepcopy(owner.provenance)
    provenance = provenance.model_copy(update={"parent_manifest": request.parent_manifest,
        "entries": old_entries, "selection_proposal": old_proposal, "selection": old_selection,
        "producers": provenance.producers.model_copy(update={"entries": refs["entries"],
            "selection_proposal": refs["selection_proposal"], "selection": refs["selection"],
            "maps": {key: ref for key, ref in provenance.producers.maps.items() if key in old_entries.map_resolutions}})})
    return provenance, tuple(GuideCorrectionInputRole(role=cast(Any, name), artifacts=(refs[name],), absence=None)
        for name in required)


def _snapshot(basis: GuideBasis, entries: GuideEntries, proposal: Any, selection: Any,
              records: Mapping[str, Any], owners: Mapping[str, Collection[str]],
              producer_bindings: Collection[GuideArtifactBinding], provenance: GuideOwnerInputBundle | GuideOwnerInputBundleV2 | None,
              roots: Mapping[str, Path]) -> str:
    return digest({"basis": owner_state(basis), "entries": owner_state(entries),
        "guide_boundary_frame": basis.boundary.model_dump(mode="json"),
        "proposal": proposal.model_dump(mode="json") if proposal else None,
        "selection": selection.model_dump(mode="json") if selection else None,
        "records": dict(records), "owners": {key: sorted(value) for key, value in owners.items()},
        "producers": [item.model_dump(mode="json") for item in producer_bindings],
        "provenance": provenance.model_dump(mode="json") if provenance else None,
        "artifact_roots": {key: str(archive_identity_path(value)) for key, value in roots.items()}})


def _verified_owner_inputs(*, basis: GuideBasis, entries: GuideEntries, library: Any,
                           records: Mapping[str, dict[str, Any]], by_owner: Mapping[str, Collection[str]],
                           producer_bindings: Collection[GuideArtifactBinding] = (),
                           selection_proposal: SelectionProposal | None = None,
                           selection: GuideSelection | None = None,
                           provenance: GuideOwnerInputBundle | GuideOwnerInputBundleV2 | None = None,
                           artifact_roots: Mapping[str, Path] | None = None, retained_source: Any = None) -> VerifiedGuideOwnerInputs:
    from pipeline.research.guide_delivery import validate_original_records

    records = deepcopy(dict(records))
    validate_original_records(library, records)
    owners = {key: frozenset(value) for key, value in by_owner.items()}
    if frozenset().union(*owners.values()) - records.keys():
        raise ValueError("Owner authority names an absent original")
    retained = deepcopy((basis, entries, selection_proposal, selection))
    bindings, provenance = deepcopy(tuple(producer_bindings)), deepcopy(provenance)
    roots = {key: archive_identity_path(Path(value)) for key, value in (artifact_roots or {}).items()}
    return VerifiedGuideOwnerInputs(*retained, library, records, owners, bindings,
        _snapshot(*retained, records, owners, bindings, provenance, roots), _CAPABILITY, provenance, roots)


_PLANNING_CAPABILITY = object()


_SCOPE_REVISIT_CAPABILITY = object()


@dataclass(frozen=True)
class VerifiedEntryScopeRevisit:
    """Reconsider one declined scope judgment whose originals were not delivered."""
    owner_inputs: VerifiedGuideOwnerInputs
    candidate: Any
    candidate_binding: GuideArtifactBinding
    scope_binding: GuideArtifactBinding
    inputs: Any
    original_ids: frozenset[str]
    native_question_baseline: tuple[Any, ...]
    _capability: object = field(repr=False)
    _digest: str = field(repr=False)

    def _snapshot(self) -> str:
        return digest({"owner": self.owner_inputs.snapshot_sha256, "candidate": self.candidate.model_dump(mode="json"),
            "candidate_binding": self.candidate_binding.model_dump(mode="json"),
            "scope_binding": self.scope_binding.model_dump(mode="json"), "inputs": self.inputs.packet(),
            "original_ids": sorted(self.original_ids),
            "native_questions": [row.model_dump(mode="json") for row in self.native_question_baseline]})

    def validate(self, *, owner_inputs: VerifiedGuideOwnerInputs, request: Any = None) -> None:
        self.owner_inputs.validate()
        owner_inputs.validate()
        if (self._capability is not _SCOPE_REVISIT_CAPABILITY or self._snapshot() != self._digest
                or owner_inputs.snapshot_sha256 != self.owner_inputs.snapshot_sha256):
            raise ValueError("Entry scope revisit changed its qualified current state")
        for reference in (self.candidate_binding, self.scope_binding):
            verify_artifact_binding(reference, self.owner_inputs.artifact_roots)
        if request is not None:
            packet = self.inputs.packet()
            if (request.owner != "entries" or request.page_id != packet["page_id"]
                    or not {packet["route_key"], packet["group"]["key"]} <= set(request.affected_keys)):
                raise ValueError("Entry scope revisit exceeds the exact reviewed owner scope")


def qualified_entry_scope_revisit(loaded: Any) -> VerifiedEntryScopeRevisit | None:
    """A precise old producer defect can require owner reconsideration first."""
    from dataclasses import replace

    from pipeline.research.guide_correction_inputs import _completed_phase, _Root
    from pipeline.research.guide_delivery import phase_original_records
    from pipeline.research.guide_pending_scope import find_pending_scope_story
    from pipeline.research.models import Question

    owner = loaded.owner_inputs
    if not isinstance(owner, VerifiedGuideOwnerInputs) or owner.provenance is None:
        return None
    owner.validate()
    roots: dict[str, Any] = {}
    phases = []
    for reference in owner.provenance.native_phases:
        raw = verify_artifact_binding(reference, owner.artifact_roots).value
        header = raw.get("header", {})
        if (header.get("subject_id") != loaded.page_id
                or header.get("schema_version") not in {"StoryDecision.v1", "EntryClaimScopeReview.v1"}):
            continue
        if reference.root_id not in roots:
            roots[reference.root_id] = _Root(reference.root_id, owner.artifact_roots[reference.root_id])
        root = roots[reference.root_id]
        origin_id = owner.provenance.native_origins.get(root.root_id, root.root_id)
        if origin_id not in roots:
            roots[origin_id] = _Root(origin_id, owner.artifact_roots[origin_id])
        phases.append(_completed_phase(root, reference.path, origin=roots[origin_id] if origin_id != root.root_id else None))
    derivation = find_pending_scope_story(loaded, phases, native_origins=owner.provenance.native_origins)
    if derivation is None:
        return None
    packet = derivation.inputs.packet()
    question = next((row for row in owner.entries.source_questions if row.key == packet["question"]["key"]), None)
    expected_ids = {row["evidence_id"] for row in packet["originals"]}
    delivered = set(phase_original_records(derivation.scope_phase))
    if question is None or not question.material or question.status == "resolved" or expected_ids <= delivered:
        return None
    if expected_ids - owner.authorized_original_ids:
        raise ValueError("Entry scope revisit originals lack qualified current-owner authority")
    baseline = tuple(Question.model_validate(row) for key in ("prior_source_questions", "context_source_questions")
        for row in derivation.candidate_phase.packet.get(key, []))
    candidate_ref = derivation.candidate_phase.root.read(derivation.candidate_phase.path, manifested=True)[1]
    scope_ref = derivation.scope_phase.root.read(derivation.scope_phase.path, manifested=True)[1]
    result = VerifiedEntryScopeRevisit(owner, derivation.candidate.model_copy(deep=True), candidate_ref, scope_ref,
        deepcopy(derivation.inputs), frozenset(phase_original_records(derivation.candidate_phase)), baseline,
        _SCOPE_REVISIT_CAPABILITY, "")
    return replace(result, _digest=result._snapshot())


@dataclass(frozen=True)
class VerifiedGuidePlanningInputs:
    """One actual accepted planner, including its own original delivery."""

    proposal: PlanProposal
    plan: PreparedGuidePlan
    owner_inputs: VerifiedGuideOwnerInputs
    original_records: Mapping[str, dict[str, Any]]
    producer: GuideArtifactBinding
    prepared_plan_binding: GuideArtifactBinding
    basis_sha256: str
    depiction_key: str
    required_account_keys: frozenset[str]
    allowed_account_keys: frozenset[str]
    _capability: object = field(repr=False)
    _digest: str = field(repr=False)
    host_authoring: VerifiedProtectedAuthoringInputs | None = field(default=None, repr=False)
    host_plan_predecessor: VerifiedProtectedAuthoringInputs | None = field(default=None, repr=False)
    public_selection_receipt: Any = field(default=None, repr=False)

    def _snapshot(self) -> str:
        value = {"proposal": self.proposal.model_dump(mode="json"), "plan": self.plan.model_dump(mode="json"),
            "owner": self.owner_inputs.snapshot_sha256, "originals": dict(self.original_records),
            "producer": self.producer.model_dump(mode="json"),
            "prepared": self.prepared_plan_binding.model_dump(mode="json"), "basis": self.basis_sha256,
            "depiction": self.depiction_key, "required": sorted(self.required_account_keys),
            "allowed": sorted(self.allowed_account_keys)}
        if self.host_authoring is not None:
            value["host_authoring"] = self.host_authoring._digest
        if self.host_plan_predecessor is not None:
            value["host_plan_predecessor"] = self.host_plan_predecessor._digest
        if self.public_selection_receipt is not None:
            value["public_selection_receipt"] = self.public_selection_receipt.model_dump(mode="json")
        return digest(value)

    def validate(self, *, basis: GuideBasis, selection: GuideSelection, depiction_key: str, library: Any,
                 required_account_keys: Collection[str], allowed_account_keys: Collection[str], mode: Any) -> None:
        from pipeline.research.guide_authoring import finalize_guide_plan
        from pipeline.research.guide_delivery import validate_original_records
        from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions

        self.owner_inputs.validate()
        if (self._capability is not _PLANNING_CAPABILITY or self._snapshot() != self._digest
                or self.owner_inputs.selection_proposal is None):
            raise ValueError("Verified planning input changed")
        expected_basis = authoring_basis_with_entry_dispositions(self.owner_inputs.basis,
            self.owner_inputs.selection_proposal.questions, library=library,
            offered_evidence_ids=set(self.owner_inputs.authorized_original_ids),
            entries=self.owner_inputs.entries, selection=selection)
        if (selection != self.owner_inputs.selection or authoring_basis_frame(basis) != authoring_basis_frame(expected_basis)
                or digest(authoring_basis_frame(basis)) != self.basis_sha256 or depiction_key != self.depiction_key
                or set(required_account_keys) != self.required_account_keys
                or set(allowed_account_keys) != self.allowed_account_keys or mode != self.plan.mode):
            raise ValueError("Current authoring context differs from its accepted plan")
        validate_original_records(library, self.owner_inputs.source_records)
        validate_original_records(library, self.original_records)
        plan_args: dict[str, Any] = {}
        if self.public_selection_receipt is not None:
            from pipeline.research.guide_authoring import owner_question_maps
            from pipeline.research.guide_correction_inputs import _Root
            from pipeline.research.guide_public_selection_io import qualify_public_selection

            public = qualify_public_selection(self.public_selection_receipt, owner=self.owner_inputs,
                basis=basis, selection=selection, library=library, roots=self.owner_inputs.artifact_roots,
                native_origins=self.owner_inputs.provenance.native_origins if self.owner_inputs.provenance else {})
            origin, current = owner_question_maps(basis, self.owner_inputs)
            from pipeline.research.guide_question_dependencies import (
                accepted_roster_question_assessments,
            )

            plan_args = {"effective_public_obligations": public.effective,
                         "origin_questions": origin, "current_questions": current, "owner_inputs": self.owner_inputs,
                         "accepted_question_assessments": accepted_roster_question_assessments(self.owner_inputs)}
            native_plan = _Root(self.producer.root_id, self.owner_inputs.artifact_roots[self.producer.root_id]).read(
                self.producer.path, manifested=True)[0]
            native_packet = json.loads(native_plan["history"][0]["content"])
            plan_args["rank_drafting_context"] = native_packet.get("provisional_rank_drafting")
            if (set(required_account_keys) != public.effective.history_account_keys
                    or set(allowed_account_keys) != public.effective.allowed_account_keys):
                raise ValueError("Accepted planning changed its checked public History meanings")
        for reference in (self.producer, self.prepared_plan_binding):
            verify_artifact_binding(reference, self.owner_inputs.artifact_roots)
        if self.host_authoring is not None and self.host_plan_predecessor is not None:
            raise ValueError("Planning cannot claim both completed authoring and an unfinished host refinalization")
        if self.host_plan_predecessor is not None:
            from pipeline.research.guide_correction_authoring import refinalize_correction_plan
            from pipeline.research.guide_workflow import guide_planning_packet

            predecessor = self.host_plan_predecessor
            predecessor.validate(library=library)
            if (predecessor.plan_proposal != self.proposal or self.producer != predecessor.recipe.plan_proposal):
                raise ValueError("Host plan refinalization changed its exact original native planner")
            _, required, allowed = guide_planning_packet(basis, library=library, original_sources={},
                extra_packet={}, publication_evidence_ids=set(self.owner_inputs.authorized_original_ids))
            if set(required_account_keys) != required or set(allowed_account_keys) != allowed:
                raise ValueError("Host plan refinalization changed its current chapter accounts")
            finalized = refinalize_correction_plan(self.proposal, parent_plan=predecessor.prepared_plan,
                parent_selection=predecessor.selection,
                parent_plan_proposal_sha256=digest(predecessor.plan_proposal.model_dump(mode="json")),
                selection=selection, depiction_key=depiction_key, library=library,
                offered_evidence_ids=self.owner_inputs.authorized_original_ids,
                required_account_keys=required_account_keys, allowed_account_keys=allowed_account_keys)
        elif self.host_authoring is not None:
            self.host_authoring.validate(library=library)
            if (self.host_authoring.selection != selection or self.host_authoring.plan_proposal != self.proposal):
                raise ValueError("Retained host planning changed its protected authoring inputs")
            finalized = self.host_authoring.prepared_plan
        else:
            finalized = finalize_guide_plan(self.proposal, selection=selection, depiction_key=depiction_key,
                library=library, offered_evidence_ids=set(self.original_records),
                required_account_keys=required_account_keys, allowed_account_keys=allowed_account_keys, mode=mode,
                **plan_args)
        if finalized != self.plan:
            raise ValueError("Accepted planning result does not reproduce")


_REVIEW_CAPABILITY = object()


@dataclass(frozen=True)
class VerifiedGuideReviewInputs:
    """An accepted linked manuscript whose next work is independent review."""
    owner_inputs: VerifiedGuideOwnerInputs
    planning_inputs: VerifiedGuidePlanningInputs
    protected_authoring: VerifiedProtectedAuthoringInputs
    _capability: object = field(repr=False)
    _digest: str = field(repr=False)

    @property
    def raw_author_payload(self) -> Any:
        return self.protected_authoring.raw_draft

    @property
    def bound_prose(self) -> Any:
        return self.protected_authoring.bound_prose

    @property
    def prepared_draft(self) -> Any:
        return self.protected_authoring.prepared_draft

    @property
    def retained_link_repair(self) -> Any:
        return self.protected_authoring.retained_link_repair

    def _snapshot(self) -> str:
        return digest({"owner": self.owner_inputs.snapshot_sha256, "planning": self.planning_inputs._digest,
            "authoring": self.protected_authoring._digest})

    def validate(self, *, basis: GuideBasis, selection: GuideSelection, depiction_key: str, library: Any) -> None:
        self.owner_inputs.validate()
        if (self._capability is not _REVIEW_CAPABILITY or self._snapshot() != self._digest
                or self.owner_inputs.snapshot_sha256 != self.planning_inputs.owner_inputs.snapshot_sha256
                or owner_state(self.owner_inputs.entries) != owner_state(self.protected_authoring.owner_inputs.entries)
                or selection != self.protected_authoring.selection
                or self.planning_inputs.plan != self.protected_authoring.prepared_plan):
            raise ValueError("Review checkpoint differs from its exact current owner and manuscript")
        self.protected_authoring.validate(library=library)
        plan = self.planning_inputs
        plan.validate(basis=basis, selection=selection, depiction_key=depiction_key, library=library,
            required_account_keys=plan.required_account_keys, allowed_account_keys=plan.allowed_account_keys, mode=plan.plan.mode)


def qualified_loaded_review_inputs(inputs: Any) -> VerifiedGuideReviewInputs:
    """Use the common loader's recompiled manuscript, never a declared hash alone."""
    from dataclasses import replace

    from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions

    protected = getattr(inputs, "protected_authoring", None)
    if not isinstance(protected, VerifiedProtectedAuthoringInputs):
        raise ValueError("Loaded owner lacks its qualified linked manuscript")
    if protected.prepared_draft.status == "links_pending":
        raise ValueError("Pending links do not qualify as a linked review checkpoint")
    planning = qualified_loaded_planning_inputs(inputs)
    result = VerifiedGuideReviewInputs(planning.owner_inputs, planning, protected, _REVIEW_CAPABILITY, "")
    result = replace(result, _digest=result._snapshot())
    assert result.owner_inputs.selection is not None and result.owner_inputs.selection_proposal is not None
    basis = authoring_basis_with_entry_dispositions(result.owner_inputs.basis,
        result.owner_inputs.selection_proposal.questions, library=inputs.library,
        offered_evidence_ids=set(result.owner_inputs.authorized_original_ids), entries=result.owner_inputs.entries,
        selection=result.owner_inputs.selection)
    result.validate(basis=basis, selection=result.owner_inputs.selection, depiction_key=inputs.depiction_key, library=inputs.library)
    return result


def _qualified_planning_inputs(owner: VerifiedGuideOwnerInputs, *, root: Any, native_root: Any,
                               phase: Any, prepared: GuideArtifactBinding, basis: GuideBasis,
                               depiction_key: str, library: Any) -> VerifiedGuidePlanningInputs:
    from pipeline.research.guide_delivery import merge_original_records, phase_original_records
    from pipeline.research.guide_workflow import (
        guide_planning_packet,
        validate_authoring_owner_inputs,
    )

    owner.validate()
    basis = _qualified_basis_frame(basis, owner.basis)
    verify_native_producer(native_root, phase)
    if phase.artifact["header"]["subject_id"] != owner.basis.metadata.id or owner.selection is None:
        raise ValueError("Accepted planner belongs to another owner")
    from pipeline.research.guide_authoring_artifacts import read_model

    roots = {**owner.artifact_roots, root.root_id: root.path, native_root.root_id: native_root.path}
    v2 = phase.artifact["payload"].get("schema_version") == "guide_plan_proposal.v2"
    if v2:
        from pipeline.research.guide_authoring import decode_plan_proposal

        proposal = decode_plan_proposal(phase.artifact["payload"])
    else:
        proposal = PlanProposal.model_validate(phase.artifact["payload"])
    plan = read_model(prepared, roots, PreparedGuidePlan)
    originals = phase_original_records(phase)
    public_receipt = None
    effective = None
    if v2:
        from pipeline.research.guide_authoring import owner_question_maps, planning_question_packet
        from pipeline.research.guide_public_selection_io import (
            PublicSelectionProducerReceipt,
            qualify_public_selection,
        )

        public_receipt = PublicSelectionProducerReceipt.model_validate(phase.packet.get("public_selection_producers"))
        effective = qualify_public_selection(public_receipt, owner=owner, basis=basis, selection=owner.selection,
            library=library, roots=roots,
            native_origins=owner.provenance.native_origins if owner.provenance else {}).effective
        if phase.packet.get("effective_public_obligations") != effective.packet():
            raise ValueError("Accepted planner changed its checked effective public meanings")
        origins, current = owner_question_maps(basis, owner)
        if phase.packet.get("owner_question_dependencies") != planning_question_packet(current, origin_questions=origins):
            raise ValueError("Accepted planner changed its exact original/current owner-question references")
    if any(phase.packet.get(key) != value for key, value in {
            "brief": (basis.brief if effective is None else effective.public_brief).model_dump(mode="json"),
            "independent_boundary": (basis.boundary if effective is None else effective.public_boundary).model_dump(mode="json"),
            "guide_selection": owner.selection.model_dump(mode="json"), "depiction_key": depiction_key,
            "authoring_mode": plan.mode}.items()):
        raise ValueError("Accepted planner lacks its exact current authoring context")
    validate_authoring_owner_inputs(owner, basis, owner.selection, library=library, extra_packet=phase.packet)
    _, required_accounts, allowed_accounts = guide_planning_packet(basis, library=library,
        original_sources={}, extra_packet={}, publication_evidence_ids=set(owner.authorized_original_ids),
        **({"effective_public_obligations": effective} if v2 else {}))
    if (set(phase.packet["required_chapter_account_keys"]) != required_accounts
            or set(phase.packet["allowed_chapter_account_keys"]) != allowed_accounts):
        raise ValueError("Accepted planner changed the qualified chapter accounts")
    if referenced_evidence(proposal) - originals.keys():
        raise ValueError("Accepted planner cites an original absent from its own delivery")
    producer = root.read(phase.path, manifested=True)[1]
    owners = {**owner.by_owner, "planning": frozenset(originals)}
    qualified = _verified_owner_inputs(basis=owner.basis, entries=owner.entries, library=library,
        records=merge_original_records(owner.source_records, originals), by_owner=owners,
        producer_bindings=(*owner.producer_bindings, producer, prepared),
        selection_proposal=owner.selection_proposal, selection=owner.selection,
        provenance=owner.provenance, artifact_roots=roots)
    token = VerifiedGuidePlanningInputs(deepcopy(proposal), deepcopy(plan), qualified, deepcopy(originals),
        producer, prepared, digest(authoring_basis_frame(basis)), depiction_key,
        frozenset(phase.packet["required_chapter_account_keys"]),
        frozenset(phase.packet["allowed_chapter_account_keys"]), _PLANNING_CAPABILITY, "",
        public_selection_receipt=public_receipt)
    object.__setattr__(token, "_digest", token._snapshot())
    token.validate(basis=basis, selection=owner.selection, depiction_key=depiction_key, library=library,
        required_account_keys=token.required_account_keys, allowed_account_keys=token.allowed_account_keys, mode=plan.mode)
    return token


def verified_current_planning_inputs(run: Any, owner_inputs: VerifiedGuideOwnerInputs, planned_phase: Any,
                                    prepared_plan: PreparedGuidePlan, *, basis: GuideBasis,
                                    depiction_key: str) -> VerifiedGuidePlanningInputs:
    """Authenticate a fresh real planner before persisting or forwarding its work."""
    from pipeline.research.guide_correction_inputs import _completed_phase

    root = _current_root(run)
    if planned_phase.artifact_path not in root.files:
        root = getattr(run, "owner_producer_root", root)
    phase = _completed_phase(root, planned_phase.artifact_path)
    if phase.artifact["payload"] != planned_phase.payload.model_dump(mode="json"):
        raise ValueError("Current planning input changed its native payload")
    prepared = _current_root(run).read(f"editorial/{basis.metadata.id}/prepared-guide-plan.json", manifested=True)[1]
    if verify_artifact_binding(prepared, {_current_root(run).root_id: _current_root(run).path}).value != prepared_plan.model_dump(mode="json"):
        raise ValueError("Current prepared plan changed")
    return _qualified_planning_inputs(owner_inputs, root=root, native_root=root, phase=phase,
        prepared=prepared, basis=basis, depiction_key=depiction_key, library=run.library)


def qualified_loaded_planning_inputs(inputs: Any) -> VerifiedGuidePlanningInputs:
    """Use the ordinary importer's actual plan and exact native producer."""
    from pipeline.research.guide_correction_inputs import _completed_phase, _Root
    from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions

    owner = inputs.owner_inputs
    if (not isinstance(owner, VerifiedGuideOwnerInputs) or inputs.plan_proposal is None or inputs.prepared_plan is None
            or owner.selection_proposal is None or owner.selection is None):
        raise ValueError("Loaded owner lacks accepted planning inputs")
    owner.validate()
    roles = {row.role: row for row in inputs.artifact_roles}
    if any(name not in roles or len(roles[name].artifacts) != 1 for name in ("plan_proposal", "prepared_plan")):
        raise ValueError("Loaded accepted plan lacks exact producer bindings")
    producer, prepared = roles["plan_proposal"].artifacts[0], roles["prepared_plan"].artifacts[0]
    root = _Root(producer.root_id, inputs.artifact_roots[producer.root_id])
    origin = owner.provenance.native_origins.get(root.root_id, root.root_id) if owner.provenance else root.root_id
    native_root = root if origin == root.root_id else _Root(origin, inputs.artifact_roots[origin])
    phase = _completed_phase(root, producer.path, origin=native_root if native_root is not root else None)
    if (phase.artifact["payload"] != inputs.plan_proposal.model_dump(mode="json")
            or verify_artifact_binding(prepared, inputs.artifact_roots).value != inputs.prepared_plan.model_dump(mode="json")):
        raise ValueError("Loaded accepted plan changed")
    basis = authoring_basis_with_entry_dispositions(owner.basis, owner.selection_proposal.questions,
        library=inputs.library, offered_evidence_ids=set(owner.authorized_original_ids),
        entries=owner.entries, selection=owner.selection)
    protected = getattr(inputs, "protected_authoring", None)
    if (phase.packet.get("guide_selection") != owner.selection.model_dump(mode="json")
            and isinstance(protected, VerifiedProtectedAuthoringInputs)):
        from pipeline.research.guide_delivery import phase_original_records

        protected.validate(library=inputs.library)
        if protected.plan_proposal != inputs.plan_proposal:
            raise ValueError("Loaded host planning differs from its original proposal")
        # A stopped writer can have a new mechanically finalized plan without
        # a completed successor manuscript. Keep its old manuscript separate.
        refinalized = protected.prepared_plan != inputs.prepared_plan
        if refinalized and producer != protected.recipe.plan_proposal:
            raise ValueError("Loaded host refinalization lacks its exact original native planner binding")
        result = VerifiedGuidePlanningInputs(inputs.plan_proposal, inputs.prepared_plan, owner,
            phase_original_records(phase), producer, prepared, digest(authoring_basis_frame(basis)),
            inputs.depiction_key, frozenset(phase.packet["required_chapter_account_keys"]),
            frozenset(phase.packet["allowed_chapter_account_keys"]), _PLANNING_CAPABILITY, "",
            host_authoring=None if refinalized else protected,
            host_plan_predecessor=protected if refinalized else None)
        from dataclasses import replace

        result = replace(result, _digest=result._snapshot())
        result.validate(basis=basis, selection=owner.selection, depiction_key=inputs.depiction_key,
            library=inputs.library, required_account_keys=result.required_account_keys,
            allowed_account_keys=result.allowed_account_keys, mode=result.plan.mode)
        return result
    return _qualified_planning_inputs(owner, root=root, native_root=native_root, phase=phase,
        prepared=prepared, basis=basis, depiction_key=inputs.depiction_key, library=inputs.library)


def handoff_sources(verified: VerifiedGuideOwnerInputs, current_delivery_records: Mapping[str, dict[str, Any]],
                    required_ids: Collection[str], *, max_chars: int, max_records: int = 1024,
                    library: Any = None) -> dict[str, Any]:
    """Resolve exact required originals without crediting inherited proof to the model."""
    from pipeline.research.guide_delivery import merge_original_records, validate_original_records

    verified.validate()
    library = library or verified.library
    validate_original_records(library, verified.source_records)
    validate_original_records(library, current_delivery_records)
    current = set(current_delivery_records)
    allowed = verified.authorized_original_ids | current
    if set(required_ids) - allowed:
        raise ValueError("Owner handoff lacks qualified original authority")
    merged = merge_original_records(verified.source_records, current_delivery_records)
    if set(required_ids) - merged.keys():
        raise ValueError("Owner handoff lost required original bytes")
    packet = select_guide_sources(library, offered_evidence_ids=allowed,
        required_evidence_ids=required_ids, max_chars=max_chars, max_records=max_records)
    packet["owner_input_handoff"] = {"schema_version": "guide_owner_handoff.v1",
        "owner_state_sha256": verified.snapshot_sha256,
        "required_originals_sha256": digest({key: merged[key] for key in sorted(required_ids)}),
        "current_role_required_ids": sorted(set(required_ids) & current),
        "retained_required_ids_by_owner": {key: sorted((set(required_ids) - current) & set(values))
            for key, values in verified.by_owner.items()}}
    return packet


def project_owner_handoff_receipt(packet: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Keep source authority in the existing host audit, not the model's task.

    Every caller must retain the returned full receipt in its immutable phase
    audit and include that audit's existing reference/hash in the model packet.
    No original, contextual qualifier, required proof or semantic decision is
    transformed by this projection. The reference grants no source permission.
    """
    projected = deepcopy(dict(packet))
    receipt = projected.pop("owner_input_handoff", None)
    if receipt is not None and (not isinstance(receipt, dict)
            or receipt.get("schema_version") != "guide_owner_handoff.v1"):
        raise ValueError("Unknown owner handoff receipt policy")
    return projected, receipt


def verify_bundle_bindings(bundle: GuideOwnerInputBundle | GuideOwnerInputBundleV2, roots: Mapping[str, Path]) -> None:
    """Authenticate declarations before the correction loader re-runs finalizers."""
    references = [bundle.parent_manifest, bundle.initial_source_view, bundle.producers.entries,
        *bundle.immutable_inputs, *bundle.native_phases, *(row.artifact for row in bundle.source_prefixes)]
    references.extend(value for value in (bundle.producers.roster_floor, bundle.producers.cast,
        bundle.producers.selection_proposal, bundle.producers.selection) if value is not None)
    references.extend(bundle.producers.maps.values())
    if isinstance(bundle, GuideOwnerInputBundleV2):
        references.extend(reference for reference in (bundle.authoring_output, bundle.reviewed_output)
                          if reference is not None)
    if bundle.rank_dependencies:
        references.extend(getattr(bundle.rank_dependencies, key) for key in OwnerRankDependencies.model_fields)
    if bundle.rank_derivation:
        references.extend(getattr(bundle.rank_derivation, key) for key in OwnerRankDerivation.model_fields)
    if bundle.story_question_augmentation:
        references.extend((bundle.story_question_augmentation.story_producer,
                           bundle.story_question_augmentation.question_packet))
    for reference in references:
        verify_artifact_binding(reference, roots)
    for link in bundle.lineage_links:
        value = verify_artifact_binding(link.source, roots).value
        verify_artifact_binding(link.target, roots)
        expected = link.target.raw_sha256 if link.kind == "raw_sha256" else link.target.model_dump(mode="json")
        if value != expected:
            raise ValueError("Owner-input provenance link changed its exact input")
    for inventory in bundle.inherited_input_manifests:
        value = verify_artifact_binding(inventory.manifest, roots).value
        expected = value[inventory.files_member]
        if (len({row.path for row in inventory.files}) != len(inventory.files)
                or {row.path: row.raw_sha256 for row in inventory.files} != expected
                or any(row.root_id != inventory.manifest.root_id for row in inventory.files)):
            raise ValueError("Owner-input inherited file inventory changed")
        for reference in inventory.files:
            verify_artifact_binding(reference, roots)
    for archive in bundle.provider_archives:
        for path, expected in archive.files.items():
            verify_artifact_binding(GuideArtifactBinding(root_id=archive.root_id,
                path=archive.directory + "/" + path, raw_sha256=expected,
                canonical_payload_sha256=None), roots)


def _current_root(run: Any) -> Any:
    from pipeline.research.guide_correction_inputs import _Root

    root = _Root.__new__(_Root)
    identity = getattr(run, "run_id", None) or run.manifest["frozen"]["run_id"]
    root.root_id, root.path, root.refs = "owner-" + identity, archive_identity_path(Path(run.directory)), {}
    root.manifest, root.files = run.manifest, run.manifest["artifacts"]
    return root


def owner_producer_binding(run: Any, path: str, *, member: str | None = None) -> GuideArtifactBinding:
    """One stable source-root name for actual producer and host derivation refs."""
    root = _current_root(run)
    if path not in root.files:
        root = getattr(run, "owner_producer_root", root)
    return cast(GuideArtifactBinding, root.read(path, manifested=True, member=member)[1])


def _selection_predecessor_producer(predecessor: Any, roots: Mapping[str, Path], *,
        native_origins: Mapping[str, str] | None = None) -> tuple[Any, SelectionProposal]:
    """Authenticate native choice plus the existing, deterministic rank overlay."""
    from pipeline.research.guide_correction_inputs import _completed_phase, _Root

    reference = predecessor.proposal
    bound = verify_artifact_binding(reference, roots).value
    root = _Root(reference.root_id, roots[reference.root_id])
    envelope = root.read(reference.path, manifested=True)[0]
    rank_overlay = envelope.get("schema_version") == "host_rank_selection_proposal.v1"
    origin_id = (native_origins or {}).get(reference.root_id, reference.root_id)
    origin = _Root(origin_id, roots[origin_id]) if origin_id != root.root_id else root
    phase = _completed_phase(root, envelope["producer_phase"] if rank_overlay else reference.path,
        origin=origin if origin is not root else None)
    verify_native_producer(origin, phase)
    baseline = SelectionProposal.model_validate(phase.artifact["payload"])
    if rank_overlay:
        from pipeline.research.guide_selection_corrections import pending_selection_rank_obligations

        if (digest(phase.artifact["payload"]) != envelope["producer_payload_sha256"]
                or digest(envelope["payload"]) != envelope["payload_sha256"]):
            raise ValueError("Selection predecessor changed its native or host rank payload")
        old_entries = TypeAdapter(GuideEntries).validate_json(canonical_bytes(
            verify_artifact_binding(predecessor.entries, roots).value))
        for coverage in baseline.coverage:
            if coverage.section == "characters":
                coverage.provisional_obligations = pending_selection_rank_obligations(old_entries.cast, baseline.questions)
    if isinstance(bound, dict) and "payload" in bound:
        bound = bound["payload"]
    if bound != baseline.model_dump(mode="json"):
        raise ValueError("Selection predecessor differs from its exact native producer and rank derivation")
    return phase, baseline


def selection_continuation_adapter(context: Mapping[str, Any], *, roots: Mapping[str, Path] | None = None,
                                   basis: GuideBasis | None = None, entries: GuideEntries | None = None,
                                   library: Any = None, child_guides: Sequence[Any] = ()) -> Any:
    """Reproduce one known selection derivation from exact bound producers.

    Native reconstruction verifies assembly, not a capability. Callers admitting
    owned state also supply their already qualified current domain objects.
    """
    from pipeline.research.guide_entries import finalize_selection
    from pipeline.research.guide_selection_proposals import (
        SelectionContinuationAdapter,
        SelectionPredecessor,
        selection_choice_inputs,
        selection_reuse_sections,
        selector_question_scope,
    )
    if context.get("schema_version") != "selection_continuation_derivation.v1":
        raise ValueError("Unknown selection continuation derivation")
    declared_roots = {key: archive_identity_path(Path(value)) for key, value in context["artifact_roots"].items()}
    selected_roots = dict(roots or declared_roots)
    predecessor = SelectionPredecessor.model_validate(context["predecessor"])
    current_ref = GuideArtifactBinding.model_validate(context["current_entries"])
    for reference in (predecessor.proposal, predecessor.entries, predecessor.selection, current_ref):
        if reference.root_id not in selected_roots or declared_roots.get(reference.root_id) != archive_identity_path(selected_roots[reference.root_id]):
            raise ValueError("Selection continuation changed its source-root binding")
        verify_artifact_binding(reference, selected_roots)
    phase, baseline = _selection_predecessor_producer(predecessor, selected_roots)
    old_entries = TypeAdapter(GuideEntries).validate_json(canonical_bytes(
        verify_artifact_binding(predecessor.entries, selected_roots).value))
    current_entries = TypeAdapter(GuideEntries).validate_json(canonical_bytes(
        verify_artifact_binding(current_ref, selected_roots).value))
    if entries is not None and owner_state(current_entries) != owner_state(entries):
        raise ValueError("Selection continuation changed its current qualified entries")
    reconciliation_scope = None
    if "selector_question_reconciliation" in context:
        reconciliation_scope = selector_question_scope(baseline, current_entries)
        if reconciliation_scope is None or reconciliation_scope.model_dump(mode="json") != context["selector_question_reconciliation"]:
            raise ValueError("Selection reconciliation changed its exact owned question/coverage scope")
    if basis is not None:
        if library is None or entries is None:
            raise ValueError("Selection continuation qualification requires its whole current domain")
        before = selection_choice_inputs(basis, old_entries, child_guides)
        after = selection_choice_inputs(basis, entries, child_guides)
        sections = selection_reuse_sections(before, after)
        if "story_group_reconciliation" in context:
            from pipeline.research.guide_story_reconciliation import (
                reconciliation_selection_sections,
            )

            sections = reconciliation_selection_sections(context, roots=selected_roots,
                old_entries=old_entries, entries=entries, before=before, after=after)
        if reconciliation_scope is not None and sections is not None:
            sections |= frozenset(reconciliation_scope.coverage_revisions)
        if sections is None or sorted(sections) != context["editable_sections"] or digest(after) != context["choice_inputs_sha256"]:
            raise ValueError("Selection continuation changed a protected choice input")
        for name, expected in (("independent_boundary", before["opening"]),
                               ("candidate_inventory", before["candidate_inventory"]),
                               ("frozen_cast", before["cast"]), ("child_guides", before["children"])):
            if name in {"candidate_inventory", "frozen_cast"} and expected is not None:
                from pipeline.research.guide_role_views import verify_role_decision_slot

                verify_role_decision_slot(phase.packet, (name,), expected)
                continue
            if phase.packet.get(name) != expected:
                raise ValueError("Retained selection lacks its exact qualified choice context: " + name)
        if "pending_rank_bookkeeping" in phase.packet:
            from pipeline.research.guide_selection_corrections import pending_selection_rank_context

            if phase.packet["pending_rank_bookkeeping"] != pending_selection_rank_context(old_entries.cast, old_entries.source_questions):
                raise ValueError("Retained selection changed its host-generated pending rank bindings")
        original_selection = GuideSelection.model_validate(
            verify_artifact_binding(predecessor.selection, selected_roots).value)
        if finalize_selection(baseline, basis=basis, entries=old_entries, library=library,
                child_guides=child_guides) != original_selection:
            raise ValueError("Retained selection does not reproduce its whole original finalization")
    if basis is None and "story_group_reconciliation" in context:
        from pipeline.research.guide_story_reconciliation import reconciliation_selection_sections

        sections = reconciliation_selection_sections(context, roots=selected_roots,
            old_entries=old_entries, entries=current_entries)
        if sorted(sections) != context["editable_sections"]:
            raise ValueError("Story reconciliation selection scope changed")
    return SelectionContinuationAdapter(baseline=baseline, prior_entry_questions=old_entries.source_questions,
        current_entry_questions=current_entries.source_questions,
        editable_sections=context["editable_sections"], authority_context=context, reconciliation_scope=reconciliation_scope)


def prepare_selection_continuation(verified: VerifiedGuideOwnerInputs, *, predecessor: Any,
                                   current_entries: GuideArtifactBinding | None = None,
                                   child_guides: Sequence[Any], selection_reconciliation_scope: Any = None) -> tuple[Any, dict[str, Any]] | None:
    """Authenticate a predecessor before retaining any of its selection fields."""
    from pipeline.research.guide_selection_proposals import (
        selection_choice_inputs,
        selection_reuse_sections,
    )

    verified.validate()
    if current_entries is None:
        candidates = [*(verified.producer_bindings),
            *([verified.provenance.producers.entries] if verified.provenance else [])]
        for candidate in reversed(candidates):
            if not candidate.path.endswith("/guide-entries.json"):
                continue
            value = verify_artifact_binding(candidate, verified.artifact_roots).value
            if owner_state(TypeAdapter(GuideEntries).validate_json(canonical_bytes(value))) == owner_state(verified.entries):
                current_entries = candidate
                break
        if current_entries is None:
            raise ValueError("Selection continuation lacks its exact current entries producer")
    old_entries = TypeAdapter(GuideEntries).validate_json(canonical_bytes(
        verify_artifact_binding(predecessor.entries, verified.artifact_roots).value))
    before = selection_choice_inputs(verified.basis, old_entries, child_guides)
    after = selection_choice_inputs(verified.basis, verified.entries, child_guides)
    sections = selection_reuse_sections(before, after)
    reconciliation = [ref for ref in verified.producer_bindings
        if ref.path == "correction/story-group-reconciliation.json"]
    if sections is None and len(reconciliation) != 1:
        return None
    context = {"schema_version": "selection_continuation_derivation.v1",
        "predecessor": predecessor.model_dump(mode="json"),
        "current_entries": current_entries.model_dump(mode="json"),
        "choice_inputs_sha256": digest(after), "editable_sections": sorted(sections if sections is not None else {"story_invitations"}),
        "artifact_roots": {key: str(archive_identity_path(value)) for key, value in verified.artifact_roots.items()}}
    if selection_reconciliation_scope is not None:
        context["selector_question_reconciliation"] = selection_reconciliation_scope.model_dump(mode="json")
        context["editable_sections"] = sorted(set(context["editable_sections"]) | set(selection_reconciliation_scope.coverage_revisions))
    if reconciliation:
        if len(reconciliation) != 1:
            raise ValueError("Ambiguous story reconciliation selection proof")
        context["story_group_reconciliation"] = reconciliation[0].model_dump(mode="json")
    adapter = selection_continuation_adapter(context, roots=verified.artifact_roots,
        basis=verified.basis, entries=verified.entries, library=verified.library, child_guides=child_guides)
    if referenced_evidence(SelectionProposal.model_validate(adapter._baseline)) - verified.authorized_original_ids:
        raise ValueError("Retained selection cites originals outside current qualified authority")
    return adapter, context


def selection_predecessor_questions(verified: VerifiedGuideOwnerInputs, predecessor: Any) -> tuple[Any, ...]:
    """Even a fresh choice owner must preserve the earlier native assessments."""
    verified.validate()
    _, proposal = _selection_predecessor_producer(predecessor, verified.artifact_roots)
    if referenced_evidence(proposal) - verified.authorized_original_ids:
        raise ValueError("Selection predecessor differs from its qualified native proof")
    return tuple(proposal.questions)


def authenticated_native_action(root: Any, operation: str, history: Sequence[dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Read one exact archived native action, without execution or permission grant."""
    from pipeline.ai.codex_research_client import parse_exec_jsonl, validate_action
    from pipeline.evaluation.importers import _request_delivery

    status, delivered = _request_delivery(root, {"header": {"model_operation_id": operation}, "history": list(history)})
    if status != "verified_request_prefix":
        raise ValueError("Owner producer lacks its exact native request")
    request = root.read(f"model-operations/{operation}/codex-request.json")[0]
    receipt = root.read(f"model-operations/{operation}/codex-response-receipt.json")[0]
    raw, _, _ = parse_exec_jsonl(base64.b64decode(receipt["stdout_base64"], validate=True))
    if json.loads(base64.b64decode(receipt["final_base64"], validate=True)) != raw:
        raise ValueError("Owner producer terminal bytes changed")
    return validate_action(raw, request["host_request"]), delivered


def verify_effective_research_producer(root: Any, effective: Mapping[str, Any]) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Known candidate-only host assembly, backed by its two real native actions."""
    from pipeline.research.guide_correction_inputs import _completed_phase
    from pipeline.research.guide_research import verify_candidate_repair_derivation

    failure = root.read(effective["failed_artifact"], manifested=True)[0]
    repair = _completed_phase(root, effective["repair_artifact"])
    failed_action, failed_history = authenticated_native_action(root,
        failure["last_terminal"]["operation_id"], failure["history"])
    if failed_action["name"] != failure["terminal"] or failed_action["arguments"] != failure["last_terminal"]["arguments"]:
        raise ValueError("Candidate repair changed its rejected native submission")
    verify_native_producer(root, repair)
    assembled, originals = verify_candidate_repair_derivation(effective, failure, repair.artifact,
        failed_delivery_history=failed_history, repair_delivery_history=repair.delivered_history)
    if effective["offered_evidence_ids"] != failure["offered_evidence_ids"]:
        raise ValueError("Effective research changed its historical raw offered set")
    if referenced_evidence(assembled) - originals.keys():
        raise ValueError("Effective research cites originals absent from its actual native inputs")
    return originals, [*failed_history, *repair.delivered_history]


def producer_created_at(phase: Any) -> str:
    """Host research assembly retains the accepted repair's real chronology."""
    if phase.artifact.get("schema_version") == "repaired_guide_research.v2":
        return cast(str, phase.root.read(phase.artifact["repair_artifact"], manifested=True)[0]["header"]["created_at"])
    return cast(str, phase.artifact["header"]["created_at"])


def verify_native_producer(root: Any, phase: Any, *, proposal_adapter: Any = None,
                           complete_model: Any = None, terminal: str | None = None) -> None:
    """Check actual terminal bytes, including host-owned assembled floor output."""
    if phase.artifact.get("schema_version") == "owned_phase_result.v1":
        from pipeline.research.guide_owned_handoff import verify_owned_phase_result

        verify_owned_phase_result(root, phase.artifact)
        return
    if phase.artifact.get("schema_version") == "repaired_guide_research.v2":
        verify_effective_research_producer(root, phase.artifact)
        return

    def native_arguments(operation: str) -> dict[str, Any]:
        action, history = authenticated_native_action(root, operation, phase.artifact["history"])
        if (phase.artifact.get("header", {}).get("schema_version") == "AuthorDraft.v1"
                and action.get("name") != "submit_guide_draft"):
            raise ValueError("Whole-draft producer used a different native operation contract")
        component_terminal = {"CaptionResult.v1": "submit_guide_caption", "GuideBodyDraft.v1": "submit_guide_body"}
        expected_terminal = component_terminal.get(phase.artifact.get("header", {}).get("schema_version"))
        if expected_terminal is not None and action.get("name") != expected_terminal:
            raise ValueError("Component producer used a different native operation contract")
        if (phase.artifact.get("header", {}).get("schema_version") == "CorrectionOutputV1.v1"
                and action.get("name") != "submit_guide_correction"):
            raise ValueError("Partial correction producer used a different native operation contract")
        arguments = cast(dict[str, Any], action["arguments"])
        from pipeline.research.guide_delivery import history_original_records

        if referenced_evidence(arguments) - history_original_records(history).keys():
            raise ValueError("Native owner proposal cites originals absent from its own actual request")
        return arguments

    audit = phase.artifact.get("proposal_audit")
    if audit is None:
        if native_arguments(phase.artifact["header"]["model_operation_id"]) != phase.artifact["payload"]:
            raise ValueError("Owner producer differs from its native submission")
        return
    for command in audit["commands"]:
        if native_arguments(command["operation_id"]) != command["arguments"]:
            raise ValueError("Owned proposal differs from its native command")
    if "owned_result_domain" in phase.packet:
        from pipeline.research.guide_cast import CastResearchPayload
        from pipeline.research.guide_owned_results import OwnedResultAdapter
        from pipeline.research.guide_stories import StoryDecisionPayload
        from pipeline.research.proposals import ProposalSession

        marker = phase.packet["owned_result_domain"]
        if marker not in ({"schema_version": "owned_result.v1", "owner": "story"},
                          {"schema_version": "owned_result.v1", "owner": "cast"}):
            raise ValueError("Unknown owned result domain")
        context = {key: value for key, value in phase.packet.items()
            if key not in {"proposal_protocol", "source_discovery_leads"}}
        adapter = OwnedResultAdapter(owner=marker["owner"], context=context)
        model = StoryDecisionPayload if marker["owner"] == "story" else CastResearchPayload
        ProposalSession(adapter, model).verify_completed(audit, phase.artifact["history"],
            terminal="submit_story_decisions" if marker["owner"] == "story" else "submit_cast_research",
            payload=phase.artifact["payload"])
    elif "selection_continuation" in phase.packet:
        from pipeline.research.guide_selection_proposals import (
            validate_selection_command_references,
        )
        from pipeline.research.proposals import ProposalSession

        marker = phase.packet["selection_continuation"]
        context = root.read(marker["artifact_path"], manifested=True)[0]
        if digest(context) != marker["artifact_sha256"]:
            raise ValueError("Selection continuation context changed")
        adapter = selection_continuation_adapter(context)
        ProposalSession(adapter, SelectionProposal).verify_completed(audit, phase.artifact["history"],
            terminal="submit_guide_selection", payload=phase.artifact["payload"],
            reference_validator=validate_selection_command_references)
        adapter.validate_review_complete(adapter._last_state)
    elif "roster_unit_evidence_ids" in phase.packet:
        from pipeline.research.guide_roster_proposals import RosterFloorAdapter, RosterFloorPayload
        from pipeline.research.models import Question
        from pipeline.research.proposals import ProposalSession

        context = {key: value for key, value in phase.packet.items()
            if key not in {"proposal_protocol", "source_discovery_leads"}}
        adapter = RosterFloorAdapter(context=context,
            prior_questions=[Question.model_validate(row) for row in context["prior_source_questions"]])
        ProposalSession(cast(Any, adapter), RosterFloorPayload).verify_completed(audit, phase.artifact["history"],
            terminal="submit_roster_floor", payload=phase.artifact["payload"])
    elif proposal_adapter is not None and complete_model is not None and terminal is not None:
        from pipeline.research.proposals import ProposalSession

        ProposalSession(proposal_adapter, complete_model).verify_completed(audit, phase.artifact["history"],
            terminal=terminal, payload=phase.artifact["payload"])
    elif "retained_story_decisions" in phase.packet:
        from pipeline.research.guide_correction_contracts import parse_correction_request_json
        from pipeline.research.guide_entry_proposals import entry_correction_adapter
        from pipeline.research.guide_stories import StoryDecisionPayload
        from pipeline.research.proposals import ProposalSession

        request = parse_correction_request_json(canonical_bytes(root.read("correction/request.json", manifested=True)[0]))
        if digest(request.model_dump(mode="json")) != phase.packet["correction_request"]["request_sha256"]:
            raise ValueError("Entry producer changed its exact owner request")
        entry_adapter = entry_correction_adapter(
            baseline=StoryDecisionPayload.model_validate(phase.packet["retained_story_decisions"]), request=request)
        ProposalSession(cast(Any, entry_adapter), StoryDecisionPayload).verify_completed(audit, phase.artifact["history"],
            terminal="submit_story_decisions", payload=phase.artifact["payload"])
        if request.kind == "story_group_reconciliation":
            entry_adapter.validate_completed()
    else:
        # Other owned commands are admitted through their existing owner replay;
        # this generic decoder cannot invent their host assembly semantics.
        raise ValueError("Owner-input producer requires its owning command validator")


def qualify_loaded_owner_inputs(loaded: Any, phases: Sequence[Any], *,
                                provenance: GuideOwnerInputBundle | GuideOwnerInputBundleV2 | None = None,
                                qualified_map_sources: Collection[str] = (),
                                include_imported_provider_closure: bool = True,
                                source_coverage_return: _VerifiedSourceCoverageReturn | None = None,
                                cast_role_return: Any = None) -> VerifiedGuideOwnerInputs:
    """Seal only after the ordinary importer has verified receipts and finalizers."""
    from pipeline.research.guide_delivery import merge_original_records, phase_original_records

    records: dict[str, dict[str, Any]] = {}
    refs: list[GuideArtifactBinding] = []
    document_ids = frozenset(loaded.library.documents)
    for phase in phases:
        original = {key: row for key, row in phase_original_records(phase).items()
            if row["document_id"] in document_ids}
        records = merge_original_records(records, original)
        reference = phase.root.refs.get(phase.path)
        if reference:
            refs.append(reference)
    if loaded.entries.story_decisions is not None and not any(
            phase.artifact.get("payload") == loaded.entries.story_decisions.model_dump(mode="json") for phase in phases):
        from pipeline.research.guide_pending_scope import find_pending_scope_story

        pending = find_pending_scope_story(loaded, phases,
            native_origins=provenance.native_origins if provenance else {})
        if pending is None:
            if provenance is None or provenance.story_question_augmentation is None:
                raise ValueError("Entry decisions lack their exact native owning producer")
            augmented = verify_story_question_augmentation(provenance.story_question_augmentation,
                artifact_roots=loaded.artifact_roots, native_origins=provenance.native_origins,
                library=loaded.library)
            if augmented != loaded.entries.story_decisions:
                raise ValueError("Entry decisions differ from their exact host question derivation")
    if loaded.entries.entry_scope_applications:
        from pipeline.research.guide_pending_scope import verify_entry_scope_applications

        verify_entry_scope_applications(loaded, phases,
            native_origins=provenance.native_origins if provenance else {})
    owners = {"basis": set(loaded.basis.offered_evidence_ids) & records.keys(),
              "entries": set(loaded.entries.offered_evidence_ids) & records.keys()}
    if loaded.selection_proposal:
        owners["selection"] = referenced_evidence(loaded.selection_proposal) & records.keys()
    preserved_authoring: set[str] = set()
    for model, suffix in ((loaded.plan_proposal, "guide-plan-0.json"),
                          (loaded.raw_draft, "guide-draft-")):
        if model is None:
            continue
        authored = getattr(loaded, "authoring_artifacts", None)
        if suffix == "guide-draft-" and authored is not None:
            from pipeline.research.guide_authoring_artifacts import (
                HostCompositionProducerV1,
                HostCompositionProducerWeb,
                HostDerivationProducerV1,
            )

            if isinstance(authored.producer, (HostDerivationProducerV1, HostCompositionProducerV1, HostCompositionProducerWeb)):
                # The assembled whole has no native whole-draft producer. Its
                # retained/fresh authority is sealed only after exact replay.
                if isinstance(authored.producer, (HostCompositionProducerV1, HostCompositionProducerWeb)):
                    from pipeline.research.guide_authoring_artifacts import (
                        validate_authoring_artifacts,
                        validate_composition_frame,
                    )

                    validate_authoring_artifacts(authored, loaded.artifact_roots,
                        native_origins=provenance.native_origins if provenance else {})
                    validate_composition_frame(authored, loaded.artifact_roots, loaded.basis)
                    cited = referenced_evidence(model)
                    from pipeline.research.guide_authoring_artifacts import (
                        HostCompositionProducerV2,
                        read_model,
                    )

                    if isinstance(authored.producer, HostCompositionProducerV2):
                        from pipeline.research.guide_caption import PreparedCaption

                        component = read_model(authored.producer.prepared_caption,
                            loaded.artifact_roots, PreparedCaption)
                        if component.schema_version in {"prepared_aag_caption.v3", "prepared_aag_caption.v4"}:
                            # Composition has authenticated this separate visual
                            # proof. It must not become authority to cite a
                            # nonexistent textual original elsewhere in the guide.
                            visual = {row.id for row in component.brief.visual_observations}
                            cited -= visual & set(component.result.evidence_ids)
                    preserved_authoring.update(cited)
                elif cast_role_return is not None and authored.producer.derivation == "cast_role_projection":
                    from pipeline.research.guide_cast_role_return import cast_role_retained_caption
                    cited = referenced_evidence(model)
                    _, component = cast_role_retained_caption(cast_role_return.prior_loaded)
                    if getattr(component, "schema_version", None) in {"prepared_aag_caption.v3", "prepared_aag_caption.v4"}:
                        cited -= {row.id for row in component.brief.visual_observations} & set(component.result.evidence_ids)
                    preserved_authoring.update(cited)
                continue
        candidates = [phase for phase in phases if (phase.path.endswith(suffix) if suffix.endswith(".json")
            else suffix in phase.path) and phase.artifact.get("payload") == model.model_dump(mode="json")]
        if suffix == "guide-draft-" and authored is not None:
            selected = authored.producer.phase
            candidates = [phase for phase in phases if phase.root.root_id == selected.root_id and phase.path == selected.path
                          and phase.artifact.get("payload") == model.model_dump(mode="json")]
        if suffix == "guide-plan-0.json":
            roles = [row for row in loaded.artifact_roles if row.role == "plan_proposal"]
            if len(roles) != 1 or len(roles[0].artifacts) != 1:
                raise ValueError("Preserved plan lacks its exact owning role")
            selected = roles[0].artifacts[0]
            candidates = [phase for phase in candidates if phase.root.root_id == selected.root_id and phase.path == selected.path]
        if len(candidates) != 1:
            raise ValueError("Preserved authoring lacks its exact qualified producer")
        cited = referenced_evidence(model)
        if cited - phase_original_records(candidates[0]).keys():
            raise ValueError("Preserved authoring cites an original absent from its own producer delivery")
        preserved_authoring.update(cited)
    if preserved_authoring:
        owners["preserved_authoring"] = preserved_authoring
    if qualified_map_sources:
        map_records = {key: loaded.library.record(key) for key in qualified_map_sources if key not in records}
        for row in map_records.values():
            if hasattr(row.get("pointer"), "model_dump"):
                row["pointer"] = row["pointer"].model_dump(mode="json")
        records = merge_original_records(records, map_records)
        owners["protected_map_sources"] = set(qualified_map_sources)
    expected_projections = []
    if provenance is not None and source_coverage_return is None:
        from pipeline.research.guide_correction_inputs import _Root

        entry_root = _Root(provenance.producers.entries.root_id,
            loaded.artifact_roots[provenance.producers.entries.root_id])
        inherited_entry_source = _inherited_prefix_entry_source(entry_root, provenance,
            page_id=loaded.page_id, depiction_key=loaded.depiction_key, basis=loaded.basis,
            artifact_roots=loaded.artifact_roots, phases=phases)
        expected_projections = _entry_projection_bindings(entry_root, loaded.entries, phases,
            inherited_entry_source=inherited_entry_source,
            inherited_predecessors={**_inherited_accepted_prefix_phases(entry_root, provenance,
                page_id=loaded.page_id, depiction_key=loaded.depiction_key, artifact_roots=loaded.artifact_roots),
                **_coverage_resume_predecessors(entry_root, loaded.entries, artifact_roots=loaded.artifact_roots)})
    if source_coverage_return is None:
        refs.extend(_verify_entry_projection_receipts(loaded.entries, phases, library=loaded.library,
        subject_id=loaded.basis.metadata.id, expected_receipts=expected_projections,
        entry_producer_root_id=provenance.producers.entries.root_id if provenance is not None else None))
    coverage_assessments = ()
    if loaded.entries.source_packet.get("roster_question_relevance") is not None:
        from pipeline.research.guide_question_dependencies import qualify_roster_question_relevance

        coverage_entries = cast_role_return.prior.entries if cast_role_return is not None else loaded.entries
        coverage_assessments = (qualify_roster_question_relevance(coverage_entries, roots=loaded.artifact_roots,
            native_origins=provenance.native_origins if provenance else {}, return_assessment=True),)
    if cast_role_return is not None:
        cast_role_return.validate(loaded.entries, loaded.selection_proposal, loaded.selection)
        _verify_entry_source_coverage(loaded.basis, cast_role_return.prior.entries, phases, library=loaded.library,
            accepted_question_assessments=coverage_assessments)
    elif source_coverage_return is not None:
        source_coverage_return.validate(loaded.entries, loaded.selection_proposal, loaded.selection)
    else:
        _verify_entry_source_coverage(loaded.basis, loaded.entries, phases, library=loaded.library,
            accepted_question_assessments=coverage_assessments)
    # The importer can admit the work parent's own provider archive in addition
    # to explicitly inherited archives. Preserve that already-verified closure
    # when exporting the capability; copying only the incoming declaration loses
    # receipts still required by its authenticated source actions.
    roots = dict(loaded.artifact_roots)
    if provenance is not None and include_imported_provider_closure:
        provenance = deepcopy(provenance)
        provider_root_id = "source-seed-" + loaded.parent_run_id
        seed = archive_identity_path(Path(loaded.source_seed_path).parent)
        for archive in loaded.provider_index.archives:
            if any(dict(archive.file_hashes) == declared.files for declared in provenance.provider_archives):
                continue
            if not archive.directory.is_relative_to(seed):
                raise ValueError("Admitted provider archive is outside its verified imported seed")
            # A cold replay imports the same archive into a fresh seed. Keep an
            # inherited root selected; the exact file bindings below must also
            # verify there before this closure can be retained.
            if provider_root_id not in roots:
                roots[provider_root_id] = seed
            declared = OwnerProviderArchive(root_id=provider_root_id,
                directory=archive.directory.relative_to(seed).as_posix(), files=dict(archive.file_hashes))
            for relative, expected in declared.files.items():
                verify_artifact_binding(GuideArtifactBinding(root_id=provider_root_id,
                    path=declared.directory + "/" + relative, raw_sha256=expected,
                    canonical_payload_sha256=None), roots)
            provenance.provider_archives.append(declared)
    return _verified_owner_inputs(basis=loaded.basis, entries=loaded.entries, library=loaded.library,
        records=records, by_owner=owners, producer_bindings=refs,
        selection_proposal=loaded.selection_proposal, selection=loaded.selection,
        provenance=provenance, artifact_roots=roots)


def derive_story_question_baseline(story: Any, questions: Sequence[Any]) -> Any:
    """Repeat only the existing host question-baseline update, preserving facts."""
    from pipeline.research.guide_models import validate_question_continuity

    validate_question_continuity(questions, story.source_gaps)
    return story.model_copy(update={"source_gaps": list(questions)}, deep=True)


def verify_story_question_augmentation(proof: OwnerStoryQuestionAugmentation, *,
        artifact_roots: Mapping[str, Path], native_origins: Mapping[str, str],
        library: Any) -> Any:
    """Recreate the whole exact successor from authenticated original inputs."""
    from pipeline.evaluation.importers import _request_delivery
    from pipeline.research.guide_correction_inputs import _completed_phase, _restore_records, _Root
    from pipeline.research.guide_delivery import history_original_records
    from pipeline.research.guide_stories import StoryDecisionPayload
    from pipeline.research.models import Question

    producer_root = _Root(proof.story_producer.root_id, artifact_roots[proof.story_producer.root_id])
    origin = (_Root(native_origins[producer_root.root_id], artifact_roots[native_origins[producer_root.root_id]])
        if producer_root.root_id in native_origins else None)
    verify_artifact_binding(proof.story_producer, artifact_roots)
    producer = _completed_phase(producer_root, proof.story_producer.path, origin=origin)
    verify_native_producer(origin or producer_root, producer)
    original = StoryDecisionPayload.model_validate(producer.artifact["payload"])
    predecessor_records = history_original_records(producer.delivered_history)
    _restore_records(library, list(predecessor_records.values()))
    question_root = _Root(proof.question_packet.root_id, artifact_roots[proof.question_packet.root_id])
    failed = verify_artifact_binding(proof.question_packet, artifact_roots).value
    packet = failed["phase_packet"]
    if (failed["frozen_digest"] != question_root.manifest["frozen_digest"]
            or failed["input_digest"] != digest({"packet": packet, "prior_history": None,
                                                "authorized_registry_corrections": None})):
        raise ValueError("Retained question assessment changed its exact failed-owner input")
    status, history = _request_delivery(cast(Any, question_root),
        {"header": {"model_operation_id": failed["last_terminal"]["operation_id"]}, "history": failed["history"]})
    if status != "verified_request_prefix":
        raise ValueError("Retained question assessment lacks its actual native request")
    question_records = history_original_records(history)
    _restore_records(library, list(question_records.values()))
    questions = [Question.model_validate(row) for row in packet["prior_source_questions"]]
    actual_proof = set(question_records) | set(predecessor_records)
    if referenced_evidence(questions) - actual_proof:
        raise ValueError("Retained question assessment cites unavailable original proof")
    return derive_story_question_baseline(original, questions)


def qualified_entry_owner_inputs(run: Any, basis: GuideBasis, entries: GuideEntries, *,
                                 retained: VerifiedGuideOwnerInputs, native_phases: Sequence[Any],
                                 proposal_adapter: Any = None) -> VerifiedGuideOwnerInputs:
    """Called only by the real entry owner's final, fully validated return.

    Its native producers are explicit. Host map/source/witness receipts are
    qualification context, never passed off as native editorial phases.
    """
    from pipeline.research.guide_correction_inputs import _completed_phase
    from pipeline.research.guide_delivery import merge_original_records, phase_original_records
    from pipeline.research.guide_stories import StoryDecisionPayload

    retained.validate()
    if basis.research != retained.basis.research or basis.boundary != retained.basis.boundary:
        raise ValueError("Entry owner changed retained basis decisions")
    root = getattr(run, "owner_producer_root", None)
    if root is None:
        root = _current_root(run)
    records = dict(retained.source_records)
    owners = {key: set(value) for key, value in retained.by_owner.items()}
    bindings = list(retained.producer_bindings)
    provenance = deepcopy(retained.provenance)
    for current in native_phases:
        phase = _completed_phase(root, current.artifact_path)
        if phase.artifact["payload"] != current.payload.model_dump(mode="json"):
            raise ValueError("Entry owner output changed its exact producer")
        verify_native_producer(root, phase, proposal_adapter=proposal_adapter,
            complete_model=StoryDecisionPayload, terminal="submit_story_decisions")
        originals = phase_original_records(phase)
        records = merge_original_records(records, originals)
        owners.setdefault("entries", set()).update(originals)
        bindings.append(root.refs[current.artifact_path])
        if provenance is not None and set(phase.artifact["payload"]) == {"entries", "questions"}:
            for proposal in phase.artifact["payload"]["entries"]:
                provenance.producers.maps[proposal["route_key"]] = root.read(current.artifact_path, manifested=True)[1]
    # The caller is the actual final entry-owner return, after qualify_entry_map
    # has revalidated every returned retained/new resolution. These exact
    # protected map dependencies are host proof, not a model delivery claim.
    qualified_maps = referenced_evidence(entries.map_resolutions)
    if qualified_maps:
        map_records = {key: run.library.record(key) for key in qualified_maps if key not in records}
        for row in map_records.values():
            if hasattr(row.get("pointer"), "model_dump"):
                row["pointer"] = row["pointer"].model_dump(mode="json")
        records = merge_original_records(records, map_records)
        owners["protected_map_sources"] = qualified_maps
    if "correction/story-group-reconciliation.json" in root.files:
        bindings.append(root.read("correction/story-group-reconciliation.json", manifested=True)[1])
    if "correction/retained-map-entry-owner.json" in root.files:
        bindings.append(root.read("correction/retained-map-entry-owner.json", manifested=True)[1])
    if provenance is not None and "correction/story-group-reconciliation.json" in root.files:
        provenance.producers.maps = {key: value for key, value in provenance.producers.maps.items()
            if key in entries.map_resolutions}
    artifact_roots = {**retained.artifact_roots, root.root_id: root.path}
    if entries.source_packet.get("roster_question_relevance") is not None:
        from pipeline.research.guide_question_dependencies import qualify_roster_question_relevance

        qualify_roster_question_relevance(entries, roots=artifact_roots,
            native_origins=provenance.native_origins if provenance else {})
    if entries.source_packet.get("cast_public_link_intent") is not None:
        from pipeline.research.guide_cast import qualify_cast_public_link_intent

        qualify_cast_public_link_intent(entries, roots=artifact_roots, library=run.library,
            native_origins=provenance.native_origins if provenance else {})
    return _verified_owner_inputs(basis=basis, entries=entries, library=run.library,
        records=records, by_owner=owners, producer_bindings=bindings,
        provenance=provenance, artifact_roots=artifact_roots)


def qualified_rank_owner_inputs(retained: VerifiedGuideOwnerInputs, discharge: Any,
                                result: Any, *, library: Any = None) -> VerifiedGuideOwnerInputs:
    """Issue metadata-only successor authority after the actual rank finalizer."""
    from pipeline.research.guide_selection_corrections import finalize_host_rank_discharge

    retained.validate()
    library = library or retained.library
    reproduced = finalize_host_rank_discharge(discharge, basis=retained.basis,
        entries=retained.entries, library=library)
    if reproduced != result:
        raise ValueError("Rank owner successor differs from its exact qualified result")
    return _verified_owner_inputs(basis=retained.basis, entries=retained.entries, library=library,
        records=retained.source_records, by_owner=retained.by_owner, producer_bindings=retained.producer_bindings,
        selection_proposal=result.proposal, selection=result.selection,
        provenance=retained.provenance, artifact_roots=retained.artifact_roots)


def validate_admitted_bundle(bundle: GuideOwnerInputBundle | GuideOwnerInputBundleV2, loaded: Any, *,
        source_coverage_return: _VerifiedSourceCoverageReturn | None = None,
        cast_role_return: Any = None, rank_component_handoff: Any = None) -> set[str]:
    """A declaration must reproduce the existing full finalization result."""
    if source_coverage_return is not None:
        source_coverage_return.validate(loaded.entries, loaded.selection_proposal, loaded.selection)
    if cast_role_return is not None:
        cast_role_return.validate(loaded.entries, loaded.selection_proposal, loaded.selection)
    if bundle.rank_derivation is not None and cast_role_return is None:
        requalify_rank_derivation(bundle, loaded, rank_component_handoff=rank_component_handoff)
    if bundle.producers.selection_proposal is not None:
        from pipeline.research.guide_correction_inputs import _completed_phase, _Root

        reference = bundle.producers.selection_proposal
        selection_root = _Root(reference.root_id, loaded.artifact_roots[reference.root_id])
        value = verify_artifact_binding(reference, loaded.artifact_roots).value
        if isinstance(value, dict) and {"header", "history", "payload"} <= value.keys():
            phase = _completed_phase(selection_root, reference.path)
            if "qualified_map_proof" in phase.packet:
                from types import SimpleNamespace

                from pipeline.research.guide_entries import selection_map_proof_context

                sources = SimpleNamespace(
                    coordinate_observation=lambda key: loaded.provider_index.coordinate_observation(key, loaded.library),
                    quest_start_observation=lambda key: loaded.provider_index.quest_start_observation(key, loaded.library))
                if phase.packet["qualified_map_proof"] != selection_map_proof_context(loaded.entries, sources=sources):
                    raise ValueError("Admitted selection changed its exact qualified map proof")
            if "selection_continuation" in phase.packet and source_coverage_return is None and cast_role_return is None:
                marker = phase.packet["selection_continuation"]
                context = selection_root.read(marker["artifact_path"], manifested=True)[0]
                if digest(context) != marker["artifact_sha256"]:
                    raise ValueError("Admitted selection continuation context changed")
                selection_continuation_adapter(context, roots=loaded.artifact_roots, basis=loaded.basis,
                    entries=loaded.entries, library=loaded.library, child_guides=loaded.child_guides)
    for label in ("basis", "entries"):
        declared, reproduced = owner_state(getattr(bundle, label)), owner_state(getattr(loaded, label))
        if declared != reproduced:
            fields = sorted(key for key in declared.keys() | reproduced.keys() if declared.get(key) != reproduced.get(key))
            raise ValueError("Owner-input declared state does not reproduce: " + label + ":" + ",".join(fields))
    if (bundle.depiction_key != loaded.depiction_key or bundle.selection_proposal != loaded.selection_proposal
            or bundle.selection != loaded.selection):
        raise ValueError("Owner-input declared selection or depiction does not reproduce")
    if bundle.rank_dependencies and cast_role_return is None:
        dependency = bundle.rank_dependencies
        expected = {
            "page": loaded.prepared_draft.page.model_dump(mode="json") if loaded.prepared_draft else None,
            "prepared_draft": loaded.prepared_draft.model_dump(mode="json") if loaded.prepared_draft else None,
            "source_review": loaded.source_review.model_dump(mode="json") if loaded.source_review else None,
            "review_result": loaded.raw_review,
            "plan_proposal": loaded.plan_proposal.model_dump(mode="json") if loaded.plan_proposal else None,
            "prepared_plan": loaded.prepared_plan.model_dump(mode="json") if loaded.prepared_plan else None,
            "author_draft": loaded.original_draft_payload,
            "bound_prose": loaded.bound_prose.model_dump(mode="json") if loaded.bound_prose else None,
        }
        for name, value in expected.items():
            actual = verify_artifact_binding(getattr(dependency, name), loaded.artifact_roots).value
            if isinstance(actual, dict) and "payload" in actual:
                actual = actual["payload"]
            if value is None or actual != value:
                raise ValueError("Owner-input immutable rank dependency changed: " + name)
        if loaded.rank_delivery is None or loaded.review_packet is None:
            raise ValueError("Owner-input rank dependency lacks qualified actual delivery")
    if cast_role_return is not None:
        return referenced_evidence(cast_role_return.prior.entries.map_resolutions)
    if source_coverage_return is not None:
        return referenced_evidence(source_coverage_return.prior.entries.map_resolutions)
    return _requalify_entry_state(bundle, loaded)


def _inherited_prefix_entry_source(root: Any, bundle: Any, *, page_id: str, depiction_key: str,
                                   basis: GuideBasis, artifact_roots: Mapping[str, Path],
                                   phases: Sequence[Any] = ()) -> GuideArtifactBinding | None:
    """One declared foreign source owner, bound to the child prefix lineage."""
    from pipeline.research.guide_correction_inputs import _completed_phase, _Root

    lineage = root.manifest.get("frozen", {}).get("guide_entry_prefix_lineage")
    if lineage is None:
        return None
    path = f"editorial/{page_id}/guide-entry-sources.json"
    references = [ref for ref in bundle.native_phases
        if ref.path == path and ref.root_id == bundle.producers.basis_root_id]
    if (lineage.get("schema_version") not in {"guide_entry_prefix_lineage.v1", "guide_entry_prefix_lineage.v2", "guide_entry_prefix_lineage.v3", "guide_entry_prefix_lineage.v4"}
            or lineage.get("page_id") != page_id or len(references) != 1):
        raise ValueError("Inherited entry-source producer differs from prefix lineage")
    if lineage["schema_version"] == "guide_entry_prefix_lineage.v4":
        request = root.read("entry-prefix/request.json", manifested=True)[0]
        claim = root.read("entry-prefix/claim.json", manifested=True)[0]
        if (request.get("schema_version") != "guide_entry_prefix_request.v4"
                or claim.get("schema_version") != "guide_entry_prefix_claim.v4"
                or lineage.get("next_owner") not in {"story_initial", "roster_initial"}
                or request.get("next_owner") != lineage.get("next_owner")
                or claim.get("next_owner") != lineage.get("next_owner")
                or digest(request) != lineage.get("request_sha256") or digest(claim) != lineage.get("claim_sha256")):
            raise ValueError("Inherited accepted-source prefix changed its exact first owner")
    if lineage["schema_version"] == "guide_entry_prefix_lineage.v2":
        # The predecessor contributes failed source history only. The accepted
        # research/entry-source producer checked below remains the original root.
        predecessor = GuideArtifactBinding.model_validate(lineage["predecessor_manifest"])
        failed = OwnerSourcePrefix.model_validate(lineage["predecessor_failed_source"])
        if failed not in bundle.source_prefixes or predecessor.root_id != failed.artifact.root_id:
            raise ValueError("Inherited prefix retry lacks its exact failed source predecessor")
        prior = _Root(predecessor.root_id, artifact_roots[predecessor.root_id])
        prior_lineage = prior.manifest.get("frozen", {}).get("guide_entry_prefix_lineage", {})
        request = root.read("entry-prefix/request.json", manifested=True)[0]
        claim = root.read("entry-prefix/claim.json", manifested=True)[0]
        failure = verify_artifact_binding(failed.artifact, artifact_roots).value
        if (prior.manifest_binding != predecessor
                or prior_lineage.get("schema_version") not in {"guide_entry_prefix_lineage.v1", "guide_entry_prefix_lineage.v2"}
                or prior_lineage.get("parent_manifest_raw_sha256") != lineage.get("parent_manifest_raw_sha256")
                or prior_lineage.get("parent_run_id") != lineage.get("parent_run_id")
                or prior_lineage.get("page_id") != page_id
                or prior_lineage.get("absolute_deadline_unix") != lineage.get("absolute_deadline_unix")
                or request.get("schema_version") != "guide_entry_prefix_request.v2"
                or request.get("predecessor_manifest") != lineage["predecessor_manifest"]
                or request.get("predecessor_failed_source") != lineage["predecessor_failed_source"]
                or digest(request) != lineage.get("request_sha256") or digest(claim) != lineage.get("claim_sha256")
                or claim.get("schema_version") != "guide_entry_prefix_claim.v2"
                or claim.get("predecessor_manifest") != lineage["predecessor_manifest"]
                or claim.get("predecessor_failed_source") != lineage["predecessor_failed_source"]
                or failure.get("last_terminal", {}).get("operation_id") != failed.operation_id
                or prior.read("runtime-state.json")[0].get("state") != "incomplete"):
            raise ValueError("Inherited prefix retry predecessor changed")
    reference = references[0]
    candidates = [phase for phase in phases if phase.path == path and phase.root.root_id == reference.root_id]
    if len(candidates) > 1:
        raise ValueError("Inherited entry source has ambiguous native producers")
    parent = candidates[0].root if candidates else _Root(reference.root_id, artifact_roots[reference.root_id])
    if (parent.manifest_binding.raw_sha256 != lineage.get("parent_manifest_raw_sha256")
            or parent.manifest["frozen"]["run_id"] != lineage.get("parent_run_id")
            or parent.read(path, manifested=True)[1] != reference):
        raise ValueError("Inherited entry source differs from its exact parent manifest")
    phase = candidates[0] if candidates else _completed_phase(parent, path)
    verify_native_producer(parent, phase)
    if lineage["schema_version"] == "guide_entry_prefix_lineage.v4":
        expected_source = OwnerSourcePrefix(artifact=reference,
            operation_id=phase.artifact["header"]["model_operation_id"]).model_dump(mode="json")
        if (request.get("accepted_source_prefix") != expected_source
                or claim.get("accepted_source_prefix") != expected_source
                or lineage.get("accepted_source_prefix") != expected_source):
            raise ValueError("Inherited accepted-source prefix changed its exact native producer")
    expected_inventory = basis.inventory.model_dump(mode="json")
    identity = lineage.get("identity_requalification")
    if lineage.get("schema_version") in {"guide_entry_prefix_lineage.v3", "guide_entry_prefix_lineage.v4"} and identity is not None:
        from pipeline.research.guide_entry_prefix import inventory_identity_transition

        transition = root.read(identity["path"], manifested=True)[0]
        historical = parent.read(f"editorial/{page_id}/guide-basis-summary.json", manifested=True)[0]["inventory"]
        if (identity["payload_sha256"] != digest(transition)
                or transition != inventory_identity_transition(historical, expected_inventory)):
            raise ValueError("Accepted prefix identity requalification changed original meaning or proof")
        expected_inventory = historical
    if (phase.packet.get("subject", {}).get("id") != page_id
            or phase.packet.get("depiction_key") != depiction_key
            or phase.packet.get("checked_entry") != basis.boundary.model_dump(mode="json")
            or phase.packet.get("candidate_inventory") != expected_inventory):
        raise ValueError("Inherited entry source differs from its qualified basis")
    return reference


def _inherited_accepted_prefix_phases(root: Any, bundle: Any, *, page_id: str,
        depiction_key: str, artifact_roots: Mapping[str, Path]) -> dict[str, GuideArtifactBinding]:
    """Keep accepted checkpoint producers at their original native roots."""
    lineage = root.manifest.get("frozen", {}).get("guide_entry_prefix_lineage", {})
    if lineage.get("schema_version") != "guide_entry_prefix_lineage.v3":
        return {}
    request = root.read("entry-prefix/request.json", manifested=True)[0]
    claim = root.read("entry-prefix/claim.json", manifested=True)[0]
    next_owner = lineage.get("next_owner")
    if (next_owner not in {"cast", "story_followup"} or request.get("schema_version") != "guide_entry_prefix_request.v3"
            or claim.get("schema_version") != "guide_entry_prefix_claim.v3"
            or request.get("next_owner") != next_owner or claim.get("next_owner") != next_owner
            or digest(request) != lineage.get("request_sha256") or digest(claim) != lineage.get("claim_sha256")):
        raise ValueError("Accepted prefix lineage changed its admitted next owner")
    refs = [GuideArtifactBinding.model_validate(row) for row in lineage.get("accepted_predecessors", [])]
    expected = ({f"editorial/{page_id}/guide-roster-floor.json"} if next_owner == "cast" else {
        f"editorial/{page_id}/guide-major-stories.json", f"editorial/{page_id}/guide-story-sources.json"})
    if (len(refs) != len(expected) or {ref.path for ref in refs} != expected
            or (next_owner == "cast" and refs[0] != bundle.producers.roster_floor)):
        raise ValueError("Accepted prefix lacks its exact independent predecessors")
    from pipeline.research.guide_correction_inputs import _completed_phase, _Root

    for reference in refs:
        parent = _Root(reference.root_id, artifact_roots[reference.root_id])
        if (reference not in bundle.native_phases or parent.read(reference.path, manifested=True)[1] != reference
                or parent.manifest_binding.raw_sha256 != lineage.get("parent_manifest_raw_sha256")):
            raise ValueError("Accepted prefix differs from its original native root")
        phase = _completed_phase(parent, reference.path)
        verify_native_producer(parent, phase)
        if (phase.packet.get("subject", {}).get("id") != page_id
                or phase.packet.get("depiction_key") != depiction_key):
            raise ValueError("Accepted prefix belongs to another local frame")
    return {reference.path: reference for reference in refs}


def _normal_owner_question_bindings(bundle: GuideOwnerInputBundle | GuideOwnerInputBundleV2, loaded: Any
        ) -> tuple[GuideArtifactBinding, ...] | None:
    """Bind the original normal owner's question history during protected replay.

    The outer work parent can contain newer correction phases. Its physical
    archive is not the original entry producer's question-successor authority.
    Corrected owners retain their existing authenticated ancestry handling.
    """
    from pipeline.research.guide_correction_inputs import _Root

    if bundle.story_question_augmentation is not None:
        # Its owning entries intentionally differ from the raw native story.
        # Leave this existing explicit derivation to its unchanged verifier.
        return None
    producer = bundle.producers.entries
    root = _Root(producer.root_id, loaded.artifact_roots[producer.root_id])
    if root.manifest.get("schema_version") != "research_run.v1" or "correction/request.json" in root.files:
        return None
    if root.manifest_binding != bundle.parent_manifest:
        # A derived/inherited producer can lawfully live outside the outer
        # work parent. This narrow normal-parent recipe does not replace its
        # existing corrected-owner ancestry rules.
        return None
    if root.files.get(producer.path) != producer.raw_sha256:
        raise ValueError("Original normal entry producer is not bound by its own manifest")
    raw = verify_artifact_binding(producer, loaded.artifact_roots).value
    owning = TypeAdapter(GuideEntries).validate_json(canonical_bytes(raw))
    if owner_state(owning) != owner_state(bundle.entries) or owner_state(owning) != owner_state(loaded.entries):
        raise ValueError("Original normal entry producer differs from its protected owner")
    inherited_source = _inherited_prefix_entry_source(root, bundle, page_id=loaded.page_id,
        depiction_key=loaded.depiction_key, basis=loaded.basis, artifact_roots=loaded.artifact_roots)
    inherited = _inherited_accepted_prefix_phases(root, bundle, page_id=loaded.page_id,
        depiction_key=loaded.depiction_key, artifact_roots=loaded.artifact_roots)
    inherited.update(_coverage_resume_predecessors(root, owning, artifact_roots=loaded.artifact_roots))
    if inherited_source is not None:
        inherited[inherited_source.path] = inherited_source
    bindings = []
    for path in owning.phase_paths:
        if path not in root.files:
            if path not in inherited:
                raise ValueError("Original normal entry phase is not bound by its own manifest")
            reference = inherited[path]
            value = verify_artifact_binding(reference, loaded.artifact_roots).value
        else:
            value, reference = root.read(path, manifested=True)
        payload = value.get("payload", {})
        if (isinstance(payload, dict) and "questions" in payload
                and (set(payload) == {"entries", "questions"} or "coverage_evidence_ids" in payload)):
            if value.get("header", {}).get("subject_id") != loaded.page_id:
                raise ValueError("Original normal question producer belongs to another page")
            bindings.append(reference)
    return tuple(bindings)


def _bound_question_phases(phases: Sequence[Any], bindings: Sequence[GuideArtifactBinding], *,
                           artifact_roots: Mapping[str, Path]) -> list[Any]:
    """Select exact owning producers after all native phases are authenticated."""
    expected = {(archive_identity_path(Path(artifact_roots[ref.root_id])), ref.path, ref.raw_sha256) for ref in bindings}
    selected = []
    found = set()
    for phase in phases:
        key = (archive_identity_path(phase.root.path), phase.path, phase.root.bytes(phase.path)[1])
        if key in expected:
            selected.append(phase)
            found.add(key)
    if found != expected:
        raise ValueError("Original normal questions lack their exact declared native producer")
    return selected


def _final_declared_story_phase(candidates: Sequence[Any], *, phase_paths: Sequence[str], producer_root_id: str) -> Any:
    """Select only the final explicit path among already authenticated matches."""
    for path in reversed(phase_paths):
        matches = [phase for phase in candidates if phase.path == path and phase.root.root_id == producer_root_id]
        if matches:
            if len(matches) != 1:
                raise ValueError("Final declared story producer is not unique")
            return matches[0]
    raise ValueError("Equal story decisions lack an explicitly declared final producer")


def _requalify_entry_state(bundle: GuideOwnerInputBundle | GuideOwnerInputBundleV2, loaded: Any, *,
        question_bindings: Sequence[GuideArtifactBinding] | None = None) -> set[str]:
    """Repeat the existing story/card/map finalizers, never trust saved output alone."""
    from types import SimpleNamespace

    from pipeline.research.guide_correction_entries import _retain_requalified_map
    from pipeline.research.guide_correction_inputs import _completed_phase, _Root
    from pipeline.research.guide_entries import qualify_entry_map
    from pipeline.research.guide_maps import MapCatalog, retained_map_qualification_policy
    from pipeline.research.guide_stories import (
        QuestObservation,
        story_family_id,
        story_invitations,
        validate_story_decisions,
    )
    from pipeline.research.models import Question

    entries = loaded.entries
    if entries.story_decisions is None:
        if entries.story_cards or entries.map_resolutions:
            raise ValueError("Owner-input entries lack their owning story decisions")
        return set()
    phases = []
    roots: dict[str, Any] = {}
    retained_candidates: set[tuple[Path, str, str]] = set()
    receipt_path = "correction/retained-entry-candidate.json"
    if receipt_path in entries.phase_paths:
        # Only the native scope phase's own manifested receipt may identify an
        # older candidate. Its full request/producer derivation is checked below.
        for reference in bundle.native_phases:
            if reference.path not in entries.phase_paths:
                continue
            value = verify_artifact_binding(reference, loaded.artifact_roots).value
            if value.get("header", {}).get("schema_version") != "EntryClaimScopeReview.v1":
                continue
            origin_id = bundle.native_origins.get(reference.root_id, reference.root_id)
            if origin_id not in roots:
                roots[origin_id] = _Root(origin_id, loaded.artifact_roots[origin_id])
            scope_root = roots[origin_id]
            if receipt_path in scope_root.files:
                receipt = scope_root.read(receipt_path, manifested=True)[0]
                candidate = GuideArtifactBinding.model_validate(receipt["candidate"])
                verify_artifact_binding(candidate, loaded.artifact_roots)
                retained_candidates.add((archive_identity_path(Path(loaded.artifact_roots[candidate.root_id])), candidate.path, candidate.raw_sha256))
    for reference in bundle.native_phases:
        value = verify_artifact_binding(reference, loaded.artifact_roots).value
        payload = value.get("payload", {})
        retained_candidate = (archive_identity_path(Path(loaded.artifact_roots[reference.root_id])), reference.path, reference.raw_sha256) in retained_candidates
        pending_phase = (reference.path in entries.phase_paths or retained_candidate) and isinstance(payload, dict) and (
            "groups" in payload or set(payload) == {"decision", "disposition", "reason"})
        if (payload != entries.story_decisions.model_dump(mode="json") and not pending_phase
                and not (isinstance(payload, dict) and "questions" in payload
                         and (set(payload) == {"entries", "questions"} or "coverage_evidence_ids" in payload))):
            continue
        for root_id in (reference.root_id, bundle.native_origins.get(reference.root_id, reference.root_id)):
            if root_id not in roots:
                roots[root_id] = _Root(root_id, loaded.artifact_roots[root_id])
        selected = roots[reference.root_id]
        origin = roots[bundle.native_origins.get(reference.root_id, reference.root_id)]
        phase = _completed_phase(selected, reference.path, origin=origin if origin is not selected else None)
        verify_native_producer(origin, phase)
        subject = phase.packet.get("subject", {}).get("id")
        if "scope_review_inputs" in phase.packet:
            subject = phase.packet["scope_review_inputs"].get("page_id")
        if payload != entries.story_decisions.model_dump(mode="json") and subject != loaded.page_id:
            continue
        phases.append(phase)
    story_phases = [phase for phase in phases
        if phase.artifact["payload"] == entries.story_decisions.model_dump(mode="json")]
    if len(story_phases) > 1:
        # A real followup may retain identical decisions. The manifested entry
        # owner records its consumed native phase order; inherited equal bytes
        # do not independently become the current owner.
        story_phases = [_final_declared_story_phase(story_phases,
            phase_paths=entries.phase_paths, producer_root_id=bundle.producers.entries.root_id)]
    augmented_questions = None
    augmentation_packet = None
    if not story_phases:
        from pipeline.research.guide_pending_scope import find_pending_scope_story

        pending = find_pending_scope_story(loaded, phases, native_origins=bundle.native_origins)
        if pending is not None:
            story_phases = [pending.candidate_phase]
    if not story_phases and bundle.story_question_augmentation is not None:
        proof = bundle.story_question_augmentation
        augmented = verify_story_question_augmentation(proof, artifact_roots=loaded.artifact_roots,
            native_origins=bundle.native_origins, library=loaded.library)
        if augmented != entries.story_decisions:
            raise ValueError("Owner-input story differs from its qualified question augmentation")
        producer_root = _Root(proof.story_producer.root_id, loaded.artifact_roots[proof.story_producer.root_id])
        origin_id = bundle.native_origins.get(producer_root.root_id, producer_root.root_id)
        origin = _Root(origin_id, loaded.artifact_roots[origin_id])
        story_phases = [_completed_phase(producer_root, proof.story_producer.path,
            origin=origin if origin_id != producer_root.root_id else None)]
        augmentation_packet = verify_artifact_binding(proof.question_packet, loaded.artifact_roots).value["phase_packet"]
        augmented_questions = [Question.model_validate(row) for row in augmentation_packet["prior_source_questions"]]
    if len(story_phases) != 1:
        raise ValueError("Owner-input story lacks one exact native owning producer")
    story_phase = story_phases[0]
    owner_quests = {quest.key: quest for quest in (QuestObservation.model_validate_json(canonical_bytes(row))
        for row in story_phase.packet.get("quest_observations", []))}
    if augmentation_packet is not None:
        # Repeat the existing authenticated failed-owner augmentation recipe:
        # original observations followed by that packet's explicit additions.
        owner_quests.update({quest.key: quest for quest in (QuestObservation.model_validate_json(canonical_bytes(row))
            for row in augmentation_packet["quest_observations"])})
    if tuple(owner_quests.values()) != entries.quests:
        raise ValueError("Owner-input quests do not reproduce their native owner baseline")
    question_phases = phases if question_bindings is None else _bound_question_phases(
        phases, question_bindings, artifact_roots=loaded.artifact_roots)
    retained_questions = _entry_question_owner_baseline(entries.story_decisions, entries.source_questions,
        story_phase=story_phase, question_phases=question_phases, augmented_questions=augmented_questions)
    validate_story_decisions(entries.story_decisions, quests=entries.quests, library=loaded.library,
        offered_evidence_ids=entries.offered_evidence_ids, subject_page_id=loaded.page_id,
        retained_questions=retained_questions, depiction_key=loaded.depiction_key,
        entry_scopes=entries.entry_scope_applications)
    if entries.entry_scope_applications:
        from pipeline.research.guide_pending_scope import verify_entry_scope_applications

        verify_entry_scope_applications(loaded, phases, native_origins=bundle.native_origins)
    maps = entries.map_resolutions
    if maps:
        root = Path(__file__).resolve().parents[1] / "data/maps"
        catalog = MapCatalog.load(root / "catalog-12.1.5.70961.json", root / "UiMap-12.1.5.70961.csv")
        sources = SimpleNamespace(
            coordinate_observation=lambda key: loaded.provider_index.coordinate_observation(key, loaded.library),
            quest_start_observation=lambda key: loaded.provider_index.quest_start_observation(key, loaded.library))
        lookup = {quest.key: quest for quest in entries.quests}
        for group in entries.story_decisions.groups:
            for entry in group.entries:
                route = story_family_id(loaded.page_id, lookup[group.identity_anchor_quest_key]) + "-" + entry.route_key
                if route not in maps:
                    continue
                proposal = loaded.map_proposals.get(route)
                if proposal is None:
                    raise ValueError("Owner-input map lacks its exact native map proposal")
                resolved = qualify_entry_map(proposal, entry=entry, group=group, quests=entries.quests,
                    library=loaded.library, sources=sources, map_catalog=catalog, depiction_key=loaded.depiction_key,
                    offered_evidence_ids=entries.offered_evidence_ids, entry_scopes=entries.entry_scope_applications,
                    qualification_policy=retained_map_qualification_policy(maps[route]))
                preserved, _ = _retain_requalified_map(maps[route], resolved, route_key=route)
                if preserved != maps[route]:
                    raise ValueError("Owner-input protected map does not reproduce")
    cards, _ = story_invitations(entries.story_decisions, zone_id=loaded.page_id, quests=entries.quests,
        maps=maps, entry_scopes=entries.entry_scope_applications, library=loaded.library,
        offered_evidence_ids=entries.offered_evidence_ids, include_source_questions=False)
    if tuple(cards) != entries.story_cards:
        raise ValueError("Owner-input cards do not reproduce from their qualified decisions")
    return referenced_evidence(maps)


def _entry_question_owner_baseline(story: Any, current_questions: Sequence[Any], *, story_phase: Any,
        question_phases: Sequence[Any], augmented_questions: Sequence[Any] | None = None) -> list[Any]:
    """Use each authenticated owner's input, then check successors forward.

    Phases are authenticated by the caller. Later map/source proof cannot be
    required of an earlier immutable story, or substitute for its own input.
    """
    from datetime import datetime

    from pipeline.research.guide_models import validate_question_continuity
    from pipeline.research.models import Question

    prior = [Question.model_validate(row) for row in story_phase.packet.get("prior_source_questions", [])]
    context = [Question.model_validate(row) for row in story_phase.packet.get("context_source_questions", [])]
    baseline = [*prior, *context] if augmented_questions is None else list(augmented_questions)
    story_prior = prior if augmented_questions is None else baseline
    if augmented_questions is None and "retained_story_decisions" in story_phase.packet:
        # Correction story preservation owns this subset. Other source-owner
        # assessments remain in the full validation context and forward chain.
        story_prior = [Question.model_validate(row) for row in
            story_phase.packet["retained_story_decisions"]["source_gaps"]]
    validate_question_continuity(story.source_gaps, story_prior)
    # Normal entries retain their full context-source collection, then apply
    # story gaps by key. Correction entries carry that collection as prior.
    # Keep that existing host recipe/order separate from the validator's
    # [prior, context] input, which can repeat a question in both roles.
    source_questions = list(augmented_questions) if augmented_questions is not None else context or prior
    story_questions = list({question.key: question for question in [*source_questions, *story.source_gaps]}.values())
    validate_question_continuity(current_questions, story_questions)
    created = datetime.fromisoformat(producer_created_at(story_phase))
    subject = story_phase.artifact["header"]["subject_id"]
    current = story_questions
    for phase in sorted(question_phases, key=producer_created_at):
        values = phase.artifact["payload"].get("questions")
        if values is None or phase.artifact["header"]["subject_id"] != subject:
            continue
        if datetime.fromisoformat(producer_created_at(phase)) <= created:
            continue
        predecessor = [Question.model_validate(row) for row in phase.packet.get("prior_source_questions", [])]
        if predecessor != current:
            continue
        successor = [Question.model_validate(row) for row in values]
        validate_question_continuity(successor, current)
        current = successor
    if list(current_questions) == current:
        return baseline
    raise ValueError("Current entry questions lack their exact later source/map owning producer")


def requalify_rank_derivation(bundle: GuideOwnerInputBundle | GuideOwnerInputBundleV2, loaded: Any, *,
        rank_component_handoff: Any = None) -> None:
    """Authenticate a metadata-only rank successor against its original review."""
    from pipeline.evaluation.importers import _restore_packet
    from pipeline.research.guide_authoring import _source_snapshot
    from pipeline.research.guide_correction_inputs import _completed_phase, _restore_records, _Root
    from pipeline.research.guide_delivery import phase_original_records
    from pipeline.research.guide_review import GuideSourceReview
    from pipeline.research.guide_selection_corrections import (
        HostRankSelectionDerivation,
        RankApprovalDelivery,
        RankSelectionReconciliation,
        verify_rank_selection_derivation,
    )

    proof = bundle.rank_derivation
    assert proof is not None
    def read(reference: GuideArtifactBinding) -> Any:
        return verify_artifact_binding(reference, loaded.artifact_roots).value
    if rank_component_handoff is not None and not isinstance(rank_component_handoff, _QualifiedLoadedRankComponent):
        raise ValueError("Rank admission needs an actual same-load rank handoff")
    qualified = (rank_component_handoff.for_inputs(bundle, loaded)
        if rank_component_handoff is not None else None)
    if qualified is not None or _qualified_rank_component_from_bundle(bundle, loaded) is not None:
        return
    wrapper = HostRankSelectionDerivation.model_validate(read(proof.derivation))
    raw_proposal = read(proof.original_proposal)
    raw_proposal = raw_proposal.get("payload", raw_proposal)
    original = SelectionProposal.model_validate(raw_proposal)
    original_selection = GuideSelection.model_validate(read(proof.original_selection))
    source_root = _Root(proof.source_review.root_id, loaded.artifact_roots[proof.source_review.root_id])
    reviewed = _completed_phase(source_root, proof.source_review.path)
    verify_native_producer(source_root, reviewed)
    records = phase_original_records(reviewed)
    _restore_records(loaded.library, list(records.values()))
    packet = _restore_packet(reviewed.packet, read(proof.metadata_audit))
    delivery = RankApprovalDelivery(qualified_delivery_raw_sha256=proof.source_review.raw_sha256,
        source_packet_sha256=digest(packet), source_snapshot_sha256=_source_snapshot(loaded.library, records),
        delivered_evidence_ids=sorted(records),
        delivered_document_ids=sorted({row["document_id"] for row in records.values()}))
    producer_root = _Root(wrapper.producer_phase.root_id, loaded.artifact_roots[wrapper.producer_phase.root_id])
    native = _completed_phase(producer_root, wrapper.producer_phase.path)
    verify_native_producer(producer_root, native)
    producer_binding = producer_root.read(native.path, manifested=True)[1]
    result = verify_rank_selection_derivation(wrapper, RankSelectionReconciliation.model_validate(native.artifact["payload"]),
        producer_phase=producer_binding, parent_proposal=original, original_proposal_payload=raw_proposal,
        parent_selection=original_selection,
        page=InstanceGuideV2.model_validate(read(proof.original_page)),
        basis=loaded.basis, entries=loaded.entries,
        source_review=GuideSourceReview.model_validate(reviewed.artifact["payload"]), review_packet=packet,
        delivery=delivery, library=loaded.library)
    if result.proposal != loaded.selection_proposal or result.selection != loaded.selection:
        raise ValueError("Rank-derived saved selection does not reproduce")


def selection_producer_children(producer: Any) -> tuple[Any, ...]:
    """Recover the exact host navigation inputs after native producer verification."""
    from pipeline.research.projection import PageMetadata

    return TypeAdapter(tuple[PageMetadata, ...]).validate_json(
        canonical_bytes(producer.packet.get("child_guides", [])))


def _coverage_resume_predecessors(root: Any, entries: GuideEntries, *,
        artifact_roots: Mapping[str, Path]) -> dict[str, GuideArtifactBinding]:
    """V3 retains exact old entry dependencies, never synthesized current producers."""
    from dataclasses import replace

    from pipeline.research.guide_correction_inputs import _Root
    from pipeline.research.guide_selection_resume import (
        SelectionResumeRequestV3,
        SelectionResumeRequestV4,
        parse_selection_resume_request,
        selection_resume_boundary,
        selection_resume_version,
    )

    lineage = root.manifest.get("frozen", {}).get("guide_selection_resume_lineage", {})
    if lineage.get("schema_version") not in {"guide_selection_resume_lineage.v3", "guide_selection_resume_lineage.v4"}:
        return {}
    raw = root.read("selection-resume/request.json", manifested=True)[0]
    claim = root.read("selection-resume/claim.json", manifested=True)[0]
    request = parse_selection_resume_request(raw)
    version = selection_resume_version(request)
    editorial = isinstance(request, SelectionResumeRequestV4)
    if (not isinstance(request, SelectionResumeRequestV3)
            or request.next_owner != ("source_reconciliation" if editorial else "source_coverage")
            or claim.get("schema_version") != "guide_selection_resume_claim." + version
            or lineage.get("schema_version") != "guide_selection_resume_lineage." + version
            or digest(raw) != lineage.get("request_sha256") or digest(claim) != lineage.get("claim_sha256")
            or any(lineage.get(key) != value or claim.get(key) != value
                for key, value in selection_resume_boundary(request).items())):
        raise ValueError("Source-coverage continuation changed its exact admitted boundary")
    reference = request.accepted_entries
    parent = _Root(reference.root_id, artifact_roots[reference.root_id])
    old_raw, old_ref = parent.read(reference.path, manifested=True)
    if old_ref != reference or parent.manifest_binding != request.parent_manifest:
        raise ValueError("Source-coverage continuation changed its original entry producer")
    prior = TypeAdapter(GuideEntries).validate_json(canonical_bytes(old_raw))
    if (entries.phase_paths[:len(prior.phase_paths)] != prior.phase_paths
            or not entries.phase_paths[len(prior.phase_paths):]
            or owner_state(replace(entries, candidate_inventory=prior.candidate_inventory,
                phase_paths=prior.phase_paths,
                source_questions=prior.source_questions if editorial else entries.source_questions)) != owner_state(prior)):
        raise ValueError("Source-coverage continuation changed a retained entry decision")
    keys = tuple(row.proposal.key for row in prior.candidate_inventory.coverage
        if row.proposal.required and row.proposal.status == "gap")
    if request.coverage_keys != list(keys):
        raise ValueError("Source-coverage continuation changed its required gap scope")
    prior_selection_questions = []
    if editorial:
        from pipeline.research.guide_entries import entry_source_reconciliation_scope

        proposal = verify_artifact_binding(request.accepted_selection_proposal, artifact_roots).value
        prior_selection_questions = proposal.get("payload", proposal)["questions"]
        from pipeline.research.models import Question

        scope = entry_source_reconciliation_scope(prior,
            prior_selection_questions=[Question.model_validate(row) for row in prior_selection_questions])
        if any(getattr(request, name) != scope[name] for name in ("story_requiredness_keys", "question_relevance_keys")):
            raise ValueError("Source reconciliation changed its accepted editorial scope")
    for index, path in enumerate(entries.phase_paths[len(prior.phase_paths):]):
        value = root.read(path, manifested=True)[0]
        # Completed phase packets are stored in the first native history turn.
        packet = json.loads(value["history"][0]["content"])
        marker = packet.get("entry_source_coverage_reconciliation")
        if marker is None:
            raise ValueError("Source-coverage continuation appended another entry owner")
        if index == 0 and (packet.get("prior_candidate_inventory") != prior.candidate_inventory.model_dump(mode="json")
                or marker.get("required_gap_keys") != request.coverage_keys):
            raise ValueError("Source-coverage continuation changed its exact accepted prior inventory")
        if editorial and (packet.get("prior_selection_questions") != prior_selection_questions
                or packet.get("prior_source_questions") != [q.model_dump(mode="json") for q in prior.source_questions]):
            raise ValueError("Source reconciliation changed its exact prior question owners")
    return {path: parent.read(path, manifested=True)[1] for path in prior.phase_paths}


def _verify_entry_source_coverage(basis: GuideBasis, entries: GuideEntries, phases: Sequence[Any], *,
        library: Any, expected_prior: GuideEntries | None = None,
        accepted_question_assessments: Sequence[Any] = ()) -> None:
    """Replay each exact native coverage update against its delivered originals."""
    from dataclasses import replace

    from pipeline.research.guide_delivery import phase_original_records
    from pipeline.research.guide_entries import (
        EntrySourcePayload,
        apply_entry_source_coverage,
        entry_source_coverage_context,
        entry_source_coverage_model_view,
    )
    from pipeline.research.guide_models import GuideCandidateInventory
    from pipeline.research.models import Question

    candidates = [phase for phase in phases if phase.path in entries.phase_paths
        and "entry_source_coverage_reconciliation" in phase.packet]
    candidates.sort(key=producer_created_at)
    prior_result = expected_prior
    obligation_predecessors = []
    for receipt_key, owner_key in (("roster_question_relevance", "owner_assessment"),
                                   ("cast_public_link_intent", "intent_phase")):
        receipt = entries.source_packet.get(receipt_key)
        if receipt is None:
            continue
        reference = GuideArtifactBinding.model_validate(receipt["predecessor_entries"])
        prior_root = next((phase.root for phase in phases if phase.root.root_id == reference.root_id), None)
        owner_ref = GuideArtifactBinding.model_validate(receipt[owner_key])
        owner_phase = next((phase for phase in phases if phase.root.root_id == owner_ref.root_id
            and phase.path == owner_ref.path), None)
        if prior_root is None or owner_phase is None or prior_root.read(reference.path, manifested=True)[1] != reference:
            raise ValueError("Source coverage lacks the exact pre-return owner chronology")
        predecessor = TypeAdapter(GuideEntries).validate_json(canonical_bytes(
            prior_root.read(reference.path, manifested=True)[0]))
        obligation_predecessors.append((predecessor, owner_phase))
    for phase in candidates:
        marker = phase.packet["entry_source_coverage_reconciliation"]
        editorial = marker.get("schema_version") == "entry_source_coverage_reconciliation.v2"
        prior_inventory = GuideCandidateInventory.model_validate(phase.packet["prior_candidate_inventory"])
        prior_questions = tuple(Question.model_validate(row) for row in phase.packet["prior_source_questions"])
        if prior_result is not None and (prior_inventory != prior_result.candidate_inventory
                or prior_questions != prior_result.source_questions):
            raise ValueError("Source coverage changed its exact predecessor inventory or questions")
        prior = replace(entries, candidate_inventory=prior_inventory, source_questions=prior_questions)
        for predecessor, owner_phase in obligation_predecessors:
            if (phase.path in predecessor.phase_paths
                    and producer_created_at(phase) < producer_created_at(owner_phase)):
                prior = replace(prior, cast=predecessor.cast, gaps=predecessor.gaps)
        selection_questions = tuple(Question.model_validate(row) for row in phase.packet.get("prior_selection_questions", []))
        context = entry_source_coverage_context(basis, prior, depiction_key=marker["depiction_key"],
            representation_refs=marker["representation_refs"], reconcile_editorial=editorial,
            prior_selection_questions=selection_questions)
        from pipeline.research.guide_role_views import MARKER

        if MARKER in phase.packet:
            current_assessments = ()
            receipt = entries.source_packet.get("roster_question_relevance")
            if receipt is not None:
                reference = GuideArtifactBinding.model_validate(receipt["independent_assessment"])
                independent = [native for native in phases if native.root.root_id == reference.root_id
                    and native.path == reference.path]
                if len(independent) != 1:
                    raise ValueError("Coverage lacks its exact independent relevance producer chronology")
                if producer_created_at(independent[0]) < producer_created_at(phase):
                    if not accepted_question_assessments:
                        raise ValueError("Coverage lacks its qualified prior question assessment")
                    current_assessments = accepted_question_assessments
            context = entry_source_coverage_model_view(context,
                accepted_question_assessments=current_assessments)
            if MARKER not in context:
                raise ValueError("Coverage decision-view marker has no qualified cast")
        elif "qualified_question_assessments" in phase.packet:
            raise ValueError("Coverage question context lacks its current decision-view binding")
        for name in ("qualified_question_assessments", "qualified_question_assessment_note"):
            if (name in phase.packet) != (name in context) or phase.packet.get(name) != context.get(name):
                raise ValueError("Source coverage changed its qualified question context or chronology")
        if any(phase.packet.get(name) != value for name, value in context.items()):
            raise ValueError("Source coverage changed its qualified decisions or original context")
        representation_frames = [native.packet["representation_refs"] for native in phases
            if native.packet.get("subject", {}).get("id") == basis.metadata.id
            and native.packet.get("depiction_key") == marker["depiction_key"]
            and "representation_refs" in native.packet
            and "entry_source_coverage_reconciliation" not in native.packet]
        if not representation_frames or any(value != marker["representation_refs"] for value in representation_frames):
            raise ValueError("Source coverage changed its authenticated representation frame")
        verify_native_producer(phase.root, phase)
        if editorial:
            from pipeline.research.guide_entries import (
                EntrySourceReconciliationPayloadV2,
                apply_entry_source_reconciliation,
            )

            prior_result = apply_entry_source_reconciliation(basis, prior,
                EntrySourceReconciliationPayloadV2.model_validate(phase.artifact["payload"]), library=library,
                delivered_evidence_ids=phase_original_records(phase), depiction_key=marker["depiction_key"],
                representation_refs=marker["representation_refs"], prior_selection_questions=selection_questions)
        else:
            inventory = apply_entry_source_coverage(basis, prior,
                EntrySourcePayload.model_validate(phase.artifact["payload"]), library=library,
                delivered_evidence_ids=phase_original_records(phase), depiction_key=marker["depiction_key"],
                representation_refs=marker["representation_refs"])
            prior_result = replace(prior, candidate_inventory=inventory)
    if candidates and (prior_result.candidate_inventory != entries.candidate_inventory
            or prior_result.source_questions != entries.source_questions):
        raise ValueError("Final source coverage differs from its exact native derivation")


def _entry_projection_bindings(root: Any, entries: GuideEntries,
                               phases: Sequence[Any], *,
                               inherited_entry_source: GuideArtifactBinding | None = None,
                               inherited_predecessors: Mapping[str, GuideArtifactBinding] | None = None) -> list[GuideArtifactBinding]:
    """Classify every normal entry artifact; correction recipes keep their owners."""
    normal = "correction/request.json" not in root.files
    result = []
    for path in entries.phase_paths:
        if path not in root.files:
            inherited = (inherited_entry_source if inherited_entry_source is not None and path == inherited_entry_source.path
                else (inherited_predecessors or {}).get(path))
            if inherited is not None:
                matches = [phase for phase in phases if phase.path == path
                    and phase.root.root_id == inherited.root_id
                    and phase.root.refs.get(path) == inherited]
                if not matches:
                    source_roots = {phase.root.root_id: phase.root for phase in phases}
                    source = source_roots.get(inherited.root_id)
                    if source is not None:
                        raw, ref = source.read(path, manifested=True)
                        if ref == inherited and raw.get("schema_version") == "guide_quest_field_projection.v1":
                            result.append(ref)
                            continue
                if len(matches) != 1 or not {"header", "history", "payload"} <= matches[0].artifact.keys():
                    raise ValueError("Inherited entry source lacks its exact native producer")
                continue
            if normal:
                raise ValueError("Normal entry artifact is absent from its producing manifest")
            continue
        value, reference = root.read(path, manifested=True)
        if value.get("schema_version") == "guide_quest_field_projection.v1":
            result.append(reference)
        elif normal:
            if not {"header", "history", "payload"}.issubset(value):
                raise ValueError("Unknown nonnative normal entry artifact")
            if not any(phase.path == path and phase.root.root_id == root.root_id
                    and phase.root.refs.get(path) == reference for phase in phases):
                raise ValueError("Normal entry phase lacks its exact authenticated native producer")
    return result


def _verify_entry_projection_receipts(entries: GuideEntries, phases: Sequence[Any], *,
        library: Any, subject_id: str, entry_producer_root_id: str | None,
        expected_receipts: Sequence[GuideArtifactBinding] = ()) -> list[GuideArtifactBinding]:
    """Keep host projections distinct from the native packets that use them."""
    from pipeline.research.capture_library import CaptureLibrary, reader_view_digest
    from pipeline.research.guide_correction_inputs import _journal, _restore_records
    from pipeline.research.guide_delivery import merge_original_records, phase_original_records
    from pipeline.research.guide_quest_fields import validate_quest_field_projection

    expected = {reference.model_dump_json() for reference in expected_receipts}
    found: set[str] = set()
    refs: list[GuideArtifactBinding] = []
    readers: dict[str, Any] = {library.view_digest: library}
    for consumer in phases:
        # Full authenticated ancestry supplies source chronology, but only the
        # declared entries producer owns this finalized entry dependency list.
        marker = consumer.packet.get("quest_field_projection")
        if entry_producer_root_id is not None and consumer.root.root_id != entry_producer_root_id:
            if not isinstance(marker, dict) or not any(ref.root_id == consumer.root.root_id
                    and ref.path == marker.get("artifact_path") for ref in expected_receipts):
                continue
        if marker is None:
            continue
        # Source/map packets carry this context onward but may extend their
        # reader. The no-source story grouping owns this projection input.
        if consumer.artifact.get("header", {}).get("schema_version") != "StoryDecision.v1":
            continue
        if not isinstance(marker, dict) or marker.get("artifact_path") not in entries.phase_paths:
            raise ValueError("Native quest projection marker lacks its declared entry artifact")
        path = marker["artifact_path"]
        value, reference = consumer.root.read(path, manifested=True)
        identity = reference.model_dump_json()
        if expected and identity not in expected:
            # An inherited producer with the same relative path cannot satisfy
            # the current root's receipt binding.
            continue
        if (value.get("schema_version") != "guide_quest_field_projection.v1"
                or digest(value) != marker.get("artifact_digest")
                or marker.get("diagnostics") != value.get("diagnostics")
                or consumer.artifact["header"]["subject_id"] != subject_id
                or consumer.artifact["header"]["input_hashes"]["source_view"] != value.get("source_view_digest")):
            raise ValueError("Native quest projection marker differs from its exact host receipt")
        # Only already authenticated same-page native prefixes supply authority.
        originals: dict[str, dict[str, Any]] = {}
        for phase in phases:
            header = phase.artifact.get("header")
            phase_subject = header["subject_id"] if header else phase.packet.get("subject", {}).get("id")
            if phase_subject != subject_id:
                continue
            if header:
                delivered_at = producer_created_at(phase)
            else:
                # Authenticated failed-request prefixes carry source delivery,
                # without an accepted owner result or its completion header.
                operation = phase.artifact["last_terminal"]["operation_id"]
                delivered_at = phase.root.read(f"model-operations/{operation}/codex-response-receipt.json")[0]["received_at"]
            if delivered_at <= producer_created_at(consumer):
                originals = merge_original_records(originals, phase_original_records(phase))
        offered = value.get("offered_evidence_ids", [])
        if not isinstance(offered, list) or any(not isinstance(key, str) for key in offered):
            raise ValueError("Quest field projection has invalid input IDs")
        if set(offered) - originals.keys():
            raise ValueError("Quest field projection inputs lack actual prior native delivery")
        view_key = value.get("source_view_digest")
        if view_key not in readers:
            views = dict(getattr(library, "_retained_reader_views", {}))
            bindings = library.manifest()["bindings"]
            # Fresh runs have not imported a retained-reader map yet. Resolve
            # only views named by authenticated source receipts, never a scan
            # of arbitrary objects or a fallback to today's larger source view.
            candidates: set[str] = set()
            for phase in phases:
                for action in phase.artifact.get("source_reads", []):
                    receipt, _, _ = _journal(phase.root, phase, action)
                    candidates.update((receipt["before_view"], receipt["after_view"]))
            for capture_identity in candidates:
                view = library.store.get_view(capture_identity)
                selected = {key: bindings[key] for key in view.capture_digests}
                key = reader_view_digest(capture_identity, selected)
                views[key] = view
            if view_key not in views:
                raise ValueError("Quest field projection lacks its exact retained source reader")
            view = views[view_key]
            selected = {key: bindings[key] for key in view.capture_digests}
            reader = CaptureLibrary(library.store, view, bindings=selected)
            setattr(reader, "_retained_reader_views", views)
            setattr(reader, "_retained_readers", {})
            _restore_records(reader, [originals[key] for key in offered])
            readers[view_key] = reader
        validate_quest_field_projection(value, library=readers[view_key], subject_id=subject_id)
        if identity not in found:
            refs.append(reference)
            found.add(identity)
    if expected - found:
        raise ValueError("Host quest field projection lacks an authenticated native consumer")
    return refs


def verified_current_owner_inputs(run: Any, basis: GuideBasis, entries: GuideEntries, *,
                                 selection: GuideSelection | None = None,
                                 selection_proposal: SelectionProposal | None = None,
                                 selection_phase_path: str | None = None,
                                 retained: VerifiedGuideOwnerInputs | None = None,
                                 entry_prefix: Any = None) -> VerifiedGuideOwnerInputs:
    """Bind current finalized state to manifested producers and exact deliveries."""
    from pipeline.research.guide_correction_inputs import _completed_phase, _Root
    from pipeline.research.guide_delivery import merge_original_records, phase_original_records

    entry_prefix = entry_prefix or (getattr(run, "entry_prefix", None) if retained is None else None)
    if entry_prefix is not None:
        from pipeline.research.guide_entry_prefix import VerifiedGuideEntryPrefixInputs

        if retained is not None or not isinstance(entry_prefix, VerifiedGuideEntryPrefixInputs):
            raise ValueError("Entry prefix cannot replace a complete retained owner")
        entry_prefix.validate()
        if authoring_basis_frame(basis) != authoring_basis_frame(entry_prefix.basis):
            raise ValueError("Current handoff changed the qualified entry-prefix basis")
    if retained:
        retained.validate()
        if (basis.research != retained.basis.research or basis.boundary != retained.basis.boundary
                or basis.metadata != retained.basis.metadata):
            raise ValueError("Current handoff changed the retained basis owner")
    root = _current_root(run)
    native_root = getattr(run, "owner_producer_root", root)
    coverage_assessments = ()
    if entries.source_packet.get("roster_question_relevance") is not None:
        from pipeline.research.guide_question_dependencies import qualify_roster_question_relevance

        coverage_assessments = (qualify_roster_question_relevance(entries,
            roots={**(retained.artifact_roots if retained else {}), root.root_id: root.path},
            native_origins=retained.provenance.native_origins if retained and retained.provenance else {},
            return_assessment=True),)

    if entries.source_packet.get("cast_public_link_intent") is not None:
        from pipeline.research.guide_cast import qualify_cast_public_link_intent

        qualify_cast_public_link_intent(entries, library=run.library,
            roots={**(retained.artifact_roots if retained else {}), root.root_id: root.path},
            native_origins=retained.provenance.native_origins if retained and retained.provenance else {})

    def phase_at(path: str) -> Any:
        selected = root if path in root.files else native_root
        return selected, _completed_phase(selected, path)
    records = dict(retained.source_records) if retained else dict(entry_prefix.source_records) if entry_prefix else {}
    owners = ({key: set(value) for key, value in retained.by_owner.items()} if retained else
        {"basis": set(entry_prefix.basis_original_ids), "entries": set(entry_prefix.entry_original_ids)}
        if entry_prefix else {})
    refs = list(retained.producer_bindings) if retained else [ref for ref in entry_prefix.native_phases
        if ref.path in entry_prefix.parent_phase_paths] if entry_prefix else []
    native_phases = []
    if retained is not None:
        retained_roots = {}
        references = [*(retained.provenance.native_phases if retained.provenance is not None else []),
            *retained.producer_bindings]
        for reference in references:
            if reference.root_id not in retained_roots:
                retained_roots[reference.root_id] = _Root(reference.root_id, retained.artifact_roots[reference.root_id])
            selected = retained_roots[reference.root_id]
            value, exact_ref = selected.read(reference.path, manifested=True)
            if reference.json_member is not None or not {"header", "history", "payload"} <= value.keys():
                continue
            if exact_ref != reference:
                raise ValueError("Retained native chronology changed its exact producer")
            phase = _completed_phase(selected, reference.path)
            verify_native_producer(selected, phase)
            native_phases.append(phase)
    if entry_prefix is not None:
        # Current quest projections may use originals delivered by the exact
        # accepted parent phases. Keep those native producers in chronology;
        # their records are not new deliveries or current-owned decisions.
        parent_roots = {}
        for reference in refs:
            if reference.root_id not in parent_roots:
                parent_roots[reference.root_id] = _Root(reference.root_id,
                    entry_prefix.artifact_roots[reference.root_id])
            selected = parent_roots[reference.root_id]
            if selected.read(reference.path, manifested=True)[1] != reference:
                raise ValueError("Entry prefix native chronology changed its exact parent binding")
            producer = _completed_phase(selected, reference.path)
            verify_native_producer(selected, producer)
            native_phases.append(producer)
    host_projections = []
    for owner, state in (("basis", basis), ("entries", entries)):
        if entry_prefix is not None and owner == "basis":
            continue
        if retained is not None and owner_state(state) == owner_state(getattr(retained, owner)):
            continue
        delivered: dict[str, dict[str, Any]] = {}
        for path in state.phase_paths:
            if path not in root.files:
                if entry_prefix is not None and path in {
                        entry_prefix.entry_source_phase.path,
                        *(phase.path for phase in entry_prefix.accepted_predecessor_phases)}:
                    continue  # Exact authenticated parent source producer, never copied as current.
                if retained is None:
                    raise ValueError("Current owner producer is not manifested: " + path)
                continue
            value, reference = root.read(path, manifested=True)
            if owner == "entries" and value.get("schema_version") == "guide_quest_field_projection.v1":
                host_projections.append(reference)
                continue
            selected, phase = phase_at(path)
            verify_native_producer(selected, phase)
            native_phases.append(phase)
            delivered = merge_original_records(delivered, phase_original_records(phase))
            refs.append(selected.refs[path])
        records = merge_original_records(records, delivered)
        owners.setdefault(owner, set()).update(delivered)
    if retained is not None:
        for reference in retained.producer_bindings:
            if reference.path in entries.phase_paths:
                value = verify_artifact_binding(reference, retained.artifact_roots).value
                if value.get("schema_version") == "guide_quest_field_projection.v1":
                    host_projections.append(reference)
    native_phases = list({(phase.root.root_id, phase.path): phase for phase in native_phases}.values())
    _verify_entry_source_coverage(basis, entries, native_phases, library=run.library,
        expected_prior=retained.entries if retained is not None and entries != retained.entries else None,
        accepted_question_assessments=coverage_assessments)
    refs.extend(_verify_entry_projection_receipts(entries, native_phases, library=run.library,
        subject_id=basis.metadata.id, expected_receipts=host_projections, entry_producer_root_id=root.root_id))
    prefix = f"editorial/{basis.metadata.id}/"
    current_exact = retained is not None and owner_state(entries) == owner_state(retained.entries)
    if prefix + "guide-entries.json" not in root.files and not current_exact:
        raise ValueError("Current finalized entries require their manifested producer")
    if prefix + "guide-entries.json" in root.files:
        raw, reference = root.read(prefix + "guide-entries.json", manifested=True)
        if owner_state(TypeAdapter(GuideEntries).validate_json(canonical_bytes(raw))) != owner_state(entries):
            raise ValueError("Current finalized entries differ from their producer")
        refs.append(reference)
    for owner, required in (("basis", referenced_evidence(basis.research, basis.boundary, basis.inventory)),
                             ("entries", referenced_evidence(entries.cast, entries.story_decisions,
                                 entries.story_cards, entries.map_resolutions, entries.source_questions))):
        applicable = owners.get(owner, set()) | (owners.get("protected_map_sources", set()) if owner == "entries" else set())
        if required - applicable:
            raise ValueError("Current owner lacks original authority: " + owner)
    if selection_proposal is not None:
        if selection is None:
            raise ValueError("Current selection requires its finalized structure")
        from pipeline.research.guide_entries import finalize_selection
        if selection_phase_path is None:
            raise ValueError("Current selection needs its exact producer path")
        selected = root if selection_phase_path in root.files else native_root
        raw, reference = selected.read(selection_phase_path, manifested=True)
        refs.append(reference)
        if raw.get("schema_version") == "host_rank_selection_proposal.v1":
            producer_path = raw["producer_phase"]
            if (raw["payload"] != selection_proposal.model_dump(mode="json")
                    or digest(raw["payload"]) != raw["payload_sha256"]):
                raise ValueError("Current host selection changed its derived payload")
            selected, producer = phase_at(producer_path)
            if digest(producer.artifact["payload"]) != raw["producer_payload_sha256"]:
                raise ValueError("Current host selection changed its native producer")
            from pipeline.research.guide_selection_corrections import (
                pending_selection_rank_obligations,
            )

            assembled = SelectionProposal.model_validate(producer.artifact["payload"])
            for coverage in assembled.coverage:
                if coverage.section == "characters":
                    coverage.provisional_obligations = pending_selection_rank_obligations(entries.cast, assembled.questions)
            if assembled != selection_proposal:
                raise ValueError("Current host selection does not reproduce its derived rank metadata")
        else:
            selected, producer = phase_at(selection_phase_path)
            if producer.artifact["payload"] != selection_proposal.model_dump(mode="json"):
                raise ValueError("Current selection changed its exact native payload")
        verify_native_producer(selected, producer)
        if "qualified_map_proof" in producer.packet:
            from pipeline.research.guide_entries import selection_map_proof_context

            if producer.packet["qualified_map_proof"] != selection_map_proof_context(entries, sources=run.sources):
                raise ValueError("Current selection changed its exact qualified map proof")
        children = selection_producer_children(producer)
        if finalize_selection(selection_proposal, basis=basis, entries=entries,
                library=run.library, child_guides=children) != selection:
            raise ValueError("Current selection does not reproduce")
        originals = phase_original_records(producer)
        retained_selection_sources: set[str] = set()
        if "selection_continuation" in producer.packet:
            from pipeline.research.guide_selection_proposals import (
                validate_selection_command_references,
            )
            from pipeline.research.proposals import ProposalSession
            from pipeline.research.stage import _offered

            marker = producer.packet["selection_continuation"]
            context = selected.read(marker["artifact_path"], manifested=True)[0]
            if digest(context) != marker["artifact_sha256"]:
                raise ValueError("Current selection continuation context changed")
            roots = {**(retained.artifact_roots if retained else {}), root.root_id: root.path,
                     native_root.root_id: native_root.path}
            adapter = selection_continuation_adapter(context, roots=roots, basis=basis,
                entries=entries, library=run.library, child_guides=children)
            ProposalSession(adapter, SelectionProposal).verify_completed(producer.artifact["proposal_audit"],
                producer.artifact["history"], terminal="submit_guide_selection", payload=producer.artifact["payload"],
                reference_validator=validate_selection_command_references)
            adapter.validate_assembled_references(selection_proposal, set(originals), _offered(producer.packet)[2])
            retained_selection_sources = referenced_evidence(SelectionProposal.model_validate(adapter._baseline))
            if retained_selection_sources - records.keys():
                raise ValueError("Selection continuation lost its qualified predecessor originals")
        elif referenced_evidence(SelectionProposal.model_validate(producer.artifact["payload"])) - originals.keys():
            raise ValueError("Current selection cites an original it did not receive")
        records = merge_original_records(records, originals)
        owners["selection"] = set(originals) | retained_selection_sources
        refs.append(reference)
    provenance = retained.provenance if retained else None
    if entry_prefix is not None:
        provenance = GuideOwnerInputBundle(parent_manifest=entry_prefix.parent_manifest,
            page_id=basis.metadata.id, depiction_key=entry_prefix.depiction_key,
            basis=basis, entries=entries, producers=OwnerInputProducers(
                basis_root_id=entry_prefix.parent_manifest.root_id,
                entries=root.read(prefix + "guide-entries.json", manifested=True)[1],
                roster_floor=next((ref for ref in entry_prefix.native_phases
                    if entry_prefix.next_owner == "cast" and ref.path.endswith("/guide-roster-floor.json")
                    and ref.root_id == entry_prefix.parent_manifest.root_id), None)),
            initial_source_view=entry_prefix.initial_source_view,
            source_segments=list(entry_prefix.source_segments),
            source_prefixes=list(entry_prefix.failed_source_prefixes),
            native_phases=list(entry_prefix.native_phases),
            provider_archives=list(entry_prefix.provider_archives))
    return _verified_owner_inputs(basis=basis, entries=entries, library=run.library,
        records=records, by_owner=owners, producer_bindings=refs,
        selection_proposal=selection_proposal, selection=selection,
        provenance=provenance,
        artifact_roots={**(retained.artifact_roots if retained else {}),
            **(entry_prefix.artifact_roots if entry_prefix else {}),
            root.root_id: root.path, native_root.root_id: native_root.path})


def save_owner_input_bundle(run: Any, bundle: GuideOwnerInputBundle | GuideOwnerInputBundleV2, *, path: str | None = None) -> str:
    """Save producer state, excluding the terminal manifest's self-reference."""
    state = parse_owner_input_state({
        **bundle.model_dump(mode="json", exclude={"schema_version", "parent_manifest"}),
        "schema_version": "guide_owner_input_state.v2" if isinstance(bundle, GuideOwnerInputBundleV2) else "guide_owner_input_state.v1",
        "frozen_digest": run.manifest["frozen_digest"], "producer_root_id": _current_root(run).root_id})
    return _save_owner_state(run, state, path=path)


def _save_owner_state(run: Any, state: GuideOwnerInputState | GuideOwnerInputStateV2, *, path: str | None = None) -> str:
    value = state.model_dump(mode="json")
    version = path or f"editorial/{state.page_id}/owner-inputs/{digest(value)}.json"
    run.save(version, value)
    run.manifest.setdefault("guide_owner_input_states", {})[state.page_id] = version
    # save() updates the active manifest atomically while preserving immutable
    # artifact bytes. No fixed state artifact is overwritten on later calls.
    run.save(version, value)
    return version


def _inherited_rank_derivation(verified: VerifiedGuideOwnerInputs, producers: OwnerInputProducers,
                               roots: Mapping[str, Path]) -> OwnerRankDerivation | None:
    """Carry a qualified historical proof only with its exact unchanged owner.

    This is not another rank operation. The ordinary cold owner factory still
    replays the original proof; persistence reuses the current qualified owner.
    """
    from pipeline.research.guide_selection_corrections import (
        HostRankCoverageReturnDerivation,
        HostRankSelectionDerivation,
    )

    verified.validate()
    prior = verified.provenance
    if prior is None or prior.rank_derivation is None:
        return None
    names = ("entries", "selection_proposal", "selection")
    if (any(getattr(producers, name) != getattr(prior.producers, name) for name in names)
            or owner_state(verified.entries) != owner_state(prior.entries)
            or verified.selection_proposal != prior.selection_proposal or verified.selection != prior.selection
            or owner_state(verified.basis) != owner_state(prior.basis)):
        return None
    for name in names:
        reference = getattr(prior.producers, name)
        if reference is None:
            raise ValueError("Inherited rank proof lost its exact selected owner producer")
        value = verify_artifact_binding(reference, roots).value
        value = value.get("payload", value) if isinstance(value, dict) else value
        if name == "entries":
            value = owner_state(TypeAdapter(GuideEntries).validate_json(canonical_bytes(value)))
        expected = (owner_state(verified.entries) if name == "entries"
            else getattr(verified, name).model_dump(mode="json"))
        if value != expected:
            raise ValueError("Inherited rank proof changed its accepted owner values")
    proof = prior.rank_derivation
    for name in OwnerRankDerivation.model_fields:
        verify_artifact_binding(getattr(proof, name), roots)
    raw = verify_artifact_binding(proof.derivation, roots).value
    model = (HostRankCoverageReturnDerivation if raw.get("schema_version") == "host_rank_coverage_return.v1"
        else HostRankSelectionDerivation)
    wrapper = model.model_validate_json(canonical_bytes(raw))
    if (wrapper.payload != verified.selection_proposal.model_dump(mode="json")
            or wrapper.selection != verified.selection.model_dump(mode="json")):
        raise ValueError("Inherited rank proof no longer derives the accepted selected owner")
    return proof


@historical_verification_operation
def persist_current_owner_inputs(run: Any, verified: VerifiedGuideOwnerInputs, *, depiction_key: str,
                                 authoring_artifacts: Any = None,
                                 authoring_reference: GuideArtifactBinding | None = None,
                                 review_artifacts: GuideArtifactBinding | None = None,
                                 current_state_path: str | None = None) -> str:
    """Refresh manifested source/proof closure without changing owned decisions."""
    exclude_current_output(Path(run.directory))
    from pipeline.research.guide_authoring_artifacts import (
        GuideAuthoringArtifactsV1,
        GuideReviewArtifactsV1,
        HostCompositionProducerV1,
        HostCompositionProducerWeb,
        NativeWholeDraftProducerV1,
        SavedGuideOutputV1,
        artifact_roots,
        composition_bindings,
        read_model,
        validate_authoring_artifacts,
        validate_composition_owner,
    )
    from pipeline.research.guide_correction_inputs import _completed_phase

    verified.validate()
    root = _current_root(run)
    prior = verified.provenance
    current_state = None
    if current_state_path is not None:
        current_state = parse_owner_input_state(root.read(current_state_path, manifested=True)[0])
        if (current_state.page_id != verified.basis.metadata.id or current_state.depiction_key != depiction_key
                or current_state.frozen_digest != run.manifest["frozen_digest"]
                or current_state.selection != verified.selection):
            raise ValueError("Current persisted owner state differs from its caller")
    output_ref = authoring_reference
    review_ref = review_artifacts
    if isinstance(current_state, GuideOwnerInputStateV2):
        output_ref = output_ref or current_state.authoring_output
        if output_ref == current_state.authoring_output:
            review_ref = review_ref or current_state.reviewed_output
    explicit_output = isinstance(authoring_artifacts, GuideAuthoringArtifactsV1) or output_ref is not None
    authored = authoring_artifacts if isinstance(authoring_artifacts, GuideAuthoringArtifactsV1) else None
    roots = artifact_roots(run, verified)
    if output_ref is not None:
        recorded = read_model(output_ref, roots, GuideAuthoringArtifactsV1)
        if authored is not None and recorded != authored:
            raise ValueError("Persisted authoring record differs from supplied output")
        authored = recorded
    if authored is not None:
        if output_ref is None:
            raise ValueError("Persisted authoring requires its exact manifested record")
        validate_authoring_artifacts(authored, roots, native_origins=prior.native_origins if prior else {})
        if isinstance(authored.producer, (HostCompositionProducerV1, HostCompositionProducerWeb)):
            from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions

            source_basis = authoring_basis_with_entry_dispositions(verified.basis, verified.selection_proposal.questions,
                library=verified.library, offered_evidence_ids=verified.authorized_original_ids,
                entries=verified.entries, selection=verified.selection)
            validate_composition_owner(authored, roots, owner=verified, basis=source_basis, library=verified.library)
        if (authored.page_id != verified.basis.metadata.id or authored.depiction_key != depiction_key
                or verified.selection is None
                or verify_artifact_binding(authored.selection, roots).value != verified.selection.model_dump(mode="json")):
            raise ValueError("Persisted authoring differs from current owner selection")
    source_root = root if "source-view.json" in root.files else getattr(run, "owner_producer_root", root)
    prefix = f"editorial/{verified.basis.metadata.id}/"
    phases = []
    for path in list(source_root.files):
        if not path.startswith("editorial/") or not path.endswith(".json"):
            continue
        value, _ = source_root.read(path, manifested=True)
        if isinstance(value, dict) and {"header", "history", "payload"} <= value.keys():
            phases.append(_completed_phase(source_root, path))
    phases.sort(key=producer_created_at)
    phase_refs = [source_root.read(phase.path, manifested=True)[1] for phase in phases]
    source_return = verified.entries.source_packet.get("source_coverage_return")
    if source_return is not None:
        source_ref = GuideArtifactBinding.model_validate_json(canonical_bytes(source_return["source_phase"]))
        if source_ref not in verified.producer_bindings:
            raise ValueError("Persisted source successor lacks its qualified actual native producer")
        if source_ref not in phase_refs and source_ref not in (prior.native_phases if prior else []):
            verify_artifact_binding(source_ref, verified.artifact_roots)
            phase_refs.append(source_ref)
    operations = list(dict.fromkeys(action["operation_id"] for phase in phases
        for action in phase.artifact.get("source_reads", [])))
    initial, initial_ref = source_root.read("source-view.json", manifested=True)
    current_segment = OwnerSourceSegment(root_id=source_root.root_id, operations=operations,
        start_view=initial["source_view_ref"], final_view=run.library.source_view_ref)
    segments = list(prior.source_segments) if prior else []
    segments = [segment for segment in segments if segment.root_id != source_root.root_id]
    segments.append(current_segment)
    def current_ref(path: str) -> GuideArtifactBinding:
        return cast(GuideArtifactBinding, root.read(path, manifested=True)[1])

    def immutable_producer(path: str, field_name: str) -> GuideArtifactBinding:
        if path in root.files:
            return current_ref(path)
        if prior is not None and prior.rank_dependencies is not None:
            reference = cast(GuideArtifactBinding, getattr(prior.rank_dependencies, field_name))
        else:
            candidates = {item.model_dump_json(): item for item in (prior.immutable_inputs if prior else []) if item.path == path}
            if not candidates:
                candidates = {item.model_dump_json(): item for item in verified.producer_bindings if item.path == path}
            if len(candidates) != 1:
                raise ValueError("Persisted authoring lacks one exact immutable producer: " + field_name)
            reference = next(iter(candidates.values()))
        verify_artifact_binding(reference, verified.artifact_roots)
        return reference
    entries_path = prefix + "guide-entries.json"
    if entries_path not in root.files:
        raise ValueError("Persisted owner state requires its exact finalized entries artifact")
    entries_value, entries_producer = root.read(entries_path, manifested=True)
    if owner_state(TypeAdapter(GuideEntries).validate_json(canonical_bytes(entries_value))) != owner_state(verified.entries):
        raise ValueError("Persisted owner state changed finalized entries")
    current_entry_work = any(phase.root.root_id == root.root_id and phase.path in verified.entries.phase_paths
                             for phase in phases)
    if prior is not None and not current_entry_work:
        # A saved diagnostic copy is not a new entry producer. Preserve only
        # the explicitly declared, verified predecessor when its entire wire
        # payload is unchanged; never select an origin by searching equal data.
        original_entries = verify_artifact_binding(prior.producers.entries, verified.artifact_roots).value
        if digest(entries_value) == digest(original_entries):
            entries_producer = prior.producers.entries
    own_basis = all(path in root.files for path in verified.basis.phase_paths)
    if not own_basis and prior is None:
        raise ValueError("Persisted inherited basis lacks its verified source closure")
    basis_root_id = root.root_id if own_basis else cast(GuideOwnerInputBundle, prior).producers.basis_root_id
    basis_prefix = "" if own_basis else cast(GuideOwnerInputBundle, prior).producers.basis_prefix
    producers = OwnerInputProducers(basis_root_id=basis_root_id, basis_prefix=basis_prefix,
        entries=entries_producer,
        roster_floor=current_ref(prefix + "guide-roster-floor.json") if prefix + "guide-roster-floor.json" in root.files
            else prior.producers.roster_floor if prior else None,
        cast=current_ref(prefix + "guide-cast-research.json") if prefix + "guide-cast-research.json" in root.files
            else prior.producers.cast if prior else None,
        maps=dict(prior.producers.maps) if prior else {})
    for phase in phases:
        payload = phase.artifact["payload"]
        if set(payload) == {"entries", "questions"}:
            for proposal in payload["entries"]:
                if proposal["route_key"] in verified.entries.map_resolutions:
                    producers.maps[proposal["route_key"]] = source_root.read(phase.path, manifested=True)[1]
    if verified.selection_proposal is not None:
        assert verified.selection is not None
        candidates = []
        for path in root.files:
            if not path.startswith((prefix, "correction/")) or not path.endswith(".json"):
                continue
            value, reference = root.read(path, manifested=True)
            if (isinstance(value, dict) and value.get("payload") == verified.selection_proposal.model_dump(mode="json")
                    and ("header" in value or value.get("schema_version") in {
                        "host_rank_selection_proposal.v1", "host_rank_selection_derivation.v1", "host_rank_coverage_return.v1"})):
                candidates.append(reference)
        if not candidates:
            inherited = prior.producers.selection_proposal if prior else None
            inherited_value = verify_artifact_binding(inherited, verified.artifact_roots).value if inherited else None
            if isinstance(inherited_value, dict) and "payload" in inherited_value:
                inherited_value = inherited_value["payload"]
            if inherited is None or inherited_value != verified.selection_proposal.model_dump(mode="json"):
                raise ValueError("Persisted selection lacks its actual native/host producer")
            producers.selection_proposal = inherited
        else:
            # A host derivation is selected over the native payload to which it
            # adds exact pending metadata. Inherited producers stay in their root.
            candidates.sort(key=lambda item: ("host" in str(root.read(item.path)[0].get("schema_version", "")), item.path))
            producers.selection_proposal = candidates[-1]
        selection_path = prefix + "guide-selection.json"
        if selection_path not in root.files:
            raise ValueError("Persisted selection lacks its exact structure artifact")
        if root.read(selection_path)[0] != verified.selection.model_dump(mode="json"):
            raise ValueError("Persisted selected structure changed")
        if not candidates and prior is not None and prior.producers.selection is not None:
            original = verify_artifact_binding(prior.producers.selection, verified.artifact_roots).value
            if original != verified.selection.model_dump(mode="json"):
                receipt = verified.entries.source_packet.get("source_coverage_return")
                role_receipt = verified.entries.source_packet.get("cast_role_return")
                role_ok = (role_receipt is not None and role_receipt["successor_selection_sha256"]
                    == digest(verified.selection.model_dump(mode="json")))
                if not role_ok and (receipt is None or receipt["selector_derivation"]["prior_selection"] != prior.producers.selection.model_dump(mode="json")
                        or receipt["selector_derivation"]["effective_selection_sha256"] != digest(verified.selection.model_dump(mode="json"))):
                    raise ValueError("Persisted inherited selection changed its exact original structure")
                producers.selection = current_ref(selection_path)
            else:
                producers.selection = prior.producers.selection
        else:
            producers.selection = current_ref(selection_path)
    dependencies = None
    rank_derivation = None
    rank_path = "correction/rank-selection-derivation.json"
    if rank_path in root.files and root.read(rank_path)[0].get("schema_version") == "host_rank_coverage_return.v1":
        from pipeline.research.guide_selection_corrections import HostRankCoverageReturnDerivation

        rank_wrapper = HostRankCoverageReturnDerivation.model_validate_json(canonical_bytes(root.read(rank_path)[0]))
        if (prior is None or prior.rank_derivation is None
                or prior.rank_derivation.derivation != current_ref(rank_path)
                or rank_wrapper.payload != verified.selection_proposal.model_dump(mode="json")
                or rank_wrapper.selection != verified.selection.model_dump(mode="json")):
            raise ValueError("Persisted component rank derivation lacks its qualified exact original proof")
        rank_derivation = prior.rank_derivation
    elif rank_path in root.files:
        from pipeline.research.guide_selection_corrections import HostRankSelectionDerivation

        rank_wrapper = HostRankSelectionDerivation.model_validate(root.read(rank_path)[0])
        if (verified.selection_proposal is None or verified.selection is None
                or rank_wrapper.payload != verified.selection_proposal.model_dump(mode="json")
                or rank_wrapper.selection != verified.selection.model_dump(mode="json")):
            raise ValueError("Persisted rank derivation differs from the qualified selection")
        if (prior is None or prior.rank_dependencies is None or prior.producers.selection_proposal is None
                or prior.producers.selection is None):
            raise ValueError("Persisted rank derivation lacks its qualified original inputs")
        rank_derivation = OwnerRankDerivation(derivation=current_ref(rank_path),
            original_proposal=prior.producers.selection_proposal, original_selection=prior.producers.selection,
            original_page=prior.rank_dependencies.page, source_review=prior.rank_dependencies.source_review,
            metadata_audit=prior.rank_dependencies.metadata_audit)
    else:
        rank_derivation = _inherited_rank_derivation(verified, producers, roots)
    review_paths = [path for path in root.files if path.startswith(prefix + "guide-review-result-") and path.endswith(".json")]
    matching = [(path, root.read(path)[0]) for path in review_paths if verified.selection is not None
        and root.read(path)[0].get("selection_sha256") == digest(verified.selection.model_dump(mode="json"))]
    if matching and not explicit_output:
        matching.sort(key=lambda item: int(item[0].removesuffix(".json").rsplit("-", 1)[1]))
        review_path, review = matching[-1]
        revision = review_path.removesuffix(".json").rsplit("-", 1)[1]
        source_path = review["phase_paths"][0]
        audit = json.loads(root.read(source_path)[0]["history"][0]["content"])["source_review_metadata_audit"]["artifact_path"]
        dependencies = OwnerRankDependencies(page=current_ref(f"guides/{verified.basis.metadata.id}/revision-{revision}/page.json"),
            prepared_draft=current_ref(f"guides/{verified.basis.metadata.id}/revision-{revision}/prepared-draft.json"),
            source_review=current_ref(source_path), review_result=current_ref(review_path),
            plan_proposal=immutable_producer(prefix + "guide-plan-0.json", "plan_proposal"),
            prepared_plan=immutable_producer(prefix + "prepared-guide-plan.json", "prepared_plan"),
            author_draft=immutable_producer(prefix + f"guide-draft-{revision}.json", "author_draft"),
            bound_prose=current_ref(prefix + f"guide-bound-prose-{revision}.json"), metadata_audit=current_ref(audit))
    plan_paths = {prefix + "guide-plan-0.json", prefix + "prepared-guide-plan.json"}
    accepted_plan_refs = [reference for reference in verified.producer_bindings
        if reference.path in plan_paths and reference.json_member is None]
    immutable_inputs = [reference for reference in prior.immutable_inputs if reference.path not in plan_paths] if prior else []
    immutable_inputs.extend({reference.model_dump_json(): reference for reference in accepted_plan_refs}.values())
    for reference in verified.producer_bindings:
        if reference.path not in verified.entries.phase_paths:
            continue
        value = verify_artifact_binding(reference, verified.artifact_roots).value
        if value.get("schema_version") == "guide_quest_field_projection.v1":
            immutable_inputs.append(reference)
    immutable_inputs = list({reference.model_dump_json(): reference for reference in immutable_inputs}.values())
    if authored is not None:
        assert output_ref is not None
        saved = read_model(authored.saved_output, roots, SavedGuideOutputV1)
        immutable_inputs.extend([output_ref, authored.saved_output, authored.draft, authored.bound_prose,
                                 authored.plan_proposal, authored.prepared_plan, saved.prepared_draft, saved.page])
        if isinstance(authored.producer, (HostCompositionProducerV1, HostCompositionProducerWeb)):
            immutable_inputs.extend(composition_bindings(authored.producer))
        if authored.effective_links is not None:
            immutable_inputs.append(authored.effective_links)
        if review_ref is not None:
            reviewed = read_model(review_ref, roots, GuideReviewArtifactsV1)
            if reviewed.authoring != output_ref:
                raise ValueError("Persisted review belongs to another authoring output")
            immutable_inputs.append(review_ref)
            if authored.link_state == "compiled" and isinstance(authored.producer, NativeWholeDraftProducerV1):
                if reviewed.metadata_audit is None:
                    raise ValueError("Reviewed authoring lacks source metadata audit")
                dependencies = OwnerRankDependencies(page=saved.page, prepared_draft=saved.prepared_draft,
                    source_review=reviewed.source_review, review_result=reviewed.review_result,
                    plan_proposal=authored.plan_proposal, prepared_plan=authored.prepared_plan,
                    author_draft=authored.draft, bound_prose=authored.bound_prose, metadata_audit=reviewed.metadata_audit)
        immutable_inputs = list({reference.model_dump_json(): reference for reference in immutable_inputs}.values())
    elif authoring_artifacts is not None:
        from pipeline.research.guide_authoring import BoundAuthorProse, PreparedDraft

        if verified.selection is None:
            raise ValueError("Persisted manuscript lacks its exact current selection")
        prepared_path, page_path = authoring_artifacts.get("prepared_draft"), authoring_artifacts.get("page")
        if not isinstance(prepared_path, str) or not isinstance(page_path, str):
            raise ValueError("Persisted manuscript requires explicit prepared and page artifact paths")
        prepared_ref, page_ref = current_ref(prepared_path), current_ref(page_path)
        prepared = PreparedDraft.model_validate(root.read(prepared_path, manifested=True)[0])
        revision = prepared_path.split("/revision-")[-1].split("/")[0]
        bound_path = prefix + f"guide-bound-prose-{revision}.json"
        bound_ref = current_ref(bound_path)
        bound = BoundAuthorProse.model_validate(root.read(bound_path, manifested=True)[0])
        if (prepared.selection_sha256 != digest(verified.selection.model_dump(mode="json"))
                or prepared.bound_prose_sha256 != bound.bound_prose_sha256
                or prepared.draft_sha256 != bound.original_draft_sha256
                or prepared.page.model_dump(mode="json") != root.read(page_path, manifested=True)[0]
                or prepared.page_sha256 != digest(root.read(page_path, manifested=True)[0])):
            raise ValueError("Persisted manuscript changed its bound selected state")
        writer_refs = [source_root.read(phase.path, manifested=True)[1] for phase in phases
            if phase.artifact.get("payload") == bound.draft.model_dump(mode="json")
            and "/guide-draft-" in phase.path]
        if not writer_refs and prior is not None:
            for reference in prior.immutable_inputs:
                value = verify_artifact_binding(reference, verified.artifact_roots).value
                if isinstance(value, dict) and value.get("schema_version") == "guide_protected_authoring.v1":
                    recipe = ProtectedAuthoringRecipe.model_validate_json(canonical_bytes(value))
                    native = verify_artifact_binding(recipe.author_draft, verified.artifact_roots).value
                    if native.get("payload", native) == bound.draft.model_dump(mode="json"):
                        writer_refs.append(recipe.author_draft)
        if len(writer_refs) != 1:
            raise ValueError("Persisted manuscript lacks one exact native author producer")
        immutable_inputs.extend([*writer_refs, prepared_ref, page_ref, bound_ref])
        linker_path = prefix + f"guide-links-{revision}.json"
        if linker_path in root.files:
            immutable_inputs.append(current_ref(linker_path))
        immutable_inputs = list({reference.model_dump_json(): reference for reference in immutable_inputs}.values())
    state_model: Any = GuideOwnerInputStateV2 if explicit_output or isinstance(current_state, GuideOwnerInputStateV2) else GuideOwnerInputState
    state = state_model(page_id=verified.basis.metadata.id, depiction_key=depiction_key,
        basis=verified.basis, entries=verified.entries, selection_proposal=verified.selection_proposal, selection=verified.selection,
        producers=producers, initial_source_view=prior.initial_source_view if prior else initial_ref,
        source_store_root_id=source_root.root_id,
        source_segments=segments, source_prefixes=list(prior.source_prefixes) if prior else [],
        immutable_inputs=immutable_inputs, lineage_links=list(prior.lineage_links) if prior else [],
        inherited_input_manifests=list(prior.inherited_input_manifests) if prior else [],
        native_origins=dict(prior.native_origins) if prior else {},
        native_phases=[*(prior.native_phases if prior else []), *phase_refs],
        provider_archives=list(prior.provider_archives) if prior else [], rank_dependencies=dependencies,
        rank_derivation=rank_derivation,
        story_question_augmentation=prior.story_question_augmentation if prior else None,
        frozen_digest=run.manifest["frozen_digest"], producer_root_id=root.root_id,
        artifact_roots={key: str(value) for key, value in roots.items()},
        **({"authoring_output": output_ref, "reviewed_output": review_ref} if state_model is GuideOwnerInputStateV2 else {}))
    return _save_owner_state(run, state)


def build_owner_input_bundle(verified: VerifiedGuideOwnerInputs, *, parent_manifest: GuideArtifactBinding,
                            depiction_key: str, producers: OwnerInputProducers,
                            initial_source_view: GuideArtifactBinding,
                            source_segments: list[OwnerSourceSegment],
                            source_prefixes: list[OwnerSourcePrefix] | None = None,
                            immutable_inputs: list[GuideArtifactBinding] | None = None,
                            lineage_links: list[OwnerInputLink] | None = None,
                            inherited_input_manifests: list[OwnerInputManifest] | None = None,
                            rank_dependencies: OwnerRankDependencies | None = None) -> GuideOwnerInputBundle:
    """Declare already-qualified state; cold admission independently verifies it."""
    verified.validate()
    return GuideOwnerInputBundle(parent_manifest=parent_manifest, page_id=verified.basis.metadata.id,
        depiction_key=depiction_key, basis=verified.basis, entries=verified.entries,
        selection_proposal=verified.selection_proposal, selection=verified.selection,
        producers=producers, initial_source_view=initial_source_view, source_segments=source_segments,
        source_prefixes=source_prefixes or [], immutable_inputs=immutable_inputs or [],
        lineage_links=lineage_links or [],
        inherited_input_manifests=inherited_input_manifests or [],
        rank_dependencies=rank_dependencies)


class HistoricalCatalogQualificationV1(EditorialModel):
    """An authenticated old offer and a separately qualified current binding.

    This proves compatibility of retained content. It grants no permission to
    write new prose, acquire sources, transfer a review grade or publish a page.
    """
    schema_version: Literal["historical_catalog_qualification.v1"] = "historical_catalog_qualification.v1"
    protected_recipe_sha256: SHA256
    original_bound_prose: GuideArtifactBinding
    original_prepared_draft: GuideArtifactBinding
    original_page: GuideArtifactBinding
    original_link_repair: GuideArtifactBinding | None
    original_authoring_receipt: GuideArtifactBinding | None
    historical_writer_phase: GuideArtifactBinding | None
    historical_writer_audit: GuideArtifactBinding | None
    historical_host_receipt: GuideArtifactBinding | None
    historical_original_delivery_sha256: SHA256 | None
    original_qualification_code_profile: Text
    original_qualification_code_sha256: SHA256
    original_qualification_reader_view_sha256: SHA256
    source_closure_evidence_ids: list[Text]
    source_closure_records_sha256: SHA256
    source_snapshot_sha256: SHA256
    offered_catalog_sha256: SHA256
    eligible_catalog_sha256: SHA256
    catalog_eligibility: CurrentLoreCatalogEligibility
    raw_proposals_sha256: SHA256
    effective_proposals_sha256: SHA256
    assembled_proposals_sha256: SHA256
    preserved_page_sha256: SHA256
    preserved_field_sources_sha256: SHA256
    preserved_frozen_urls_sha256: SHA256
    working_bound_prose_sha256: SHA256
    working_bound_payload_sha256: SHA256
    working_prepared_draft_sha256: SHA256
    working_effective_derivation: EffectiveLinkDerivationV1
    protected_content_preserved: Literal[True] = True
    fresh_review_required: Literal[True] = True
    publication_approved: Literal[False] = False

    @model_validator(mode="after")
    def exact_provenance_kind(self) -> Self:
        native = self.historical_writer_phase is not None
        if (native != (self.historical_writer_audit is not None)
                or native != (self.historical_original_delivery_sha256 is not None)
                or native == (self.historical_host_receipt is not None)):
            raise ValueError("Qualification requires exact native packet/audit or an authenticated host receipt")
        if (self.source_closure_evidence_ids != sorted(set(self.source_closure_evidence_ids))
                or self.offered_catalog_sha256 != self.catalog_eligibility.offered_catalog_sha256
                or self.eligible_catalog_sha256 != self.catalog_eligibility.eligible_catalog_sha256
                or self.working_effective_derivation.successor_bound_prose_sha256 != self.working_bound_prose_sha256):
            raise ValueError("Qualification changed its explicit source/catalog/working-binding inventory")
        return self


_CURRENT_MANUSCRIPT_CAPABILITY = object()


@dataclass(frozen=True)
class VerifiedCurrentManuscriptQualification:
    """Current link authority alongside, never replacing, the historical cap."""
    historical: VerifiedProtectedAuthoringInputs
    record: HistoricalCatalogQualificationV1
    working_bound: BoundAuthorProse
    working_prepared: PreparedDraft
    current_lore_targets: tuple[ApprovedLoreTarget, ...]
    effective_lore_links: tuple[LoreLinkOccurrence, ...]
    working_effective_derivation: EffectiveLinkDerivationV1
    verifier_code_profile: str
    verifier_code_sha256: str
    _capability: object = field(repr=False)
    _digest: str = field(repr=False)

    @property
    def projection_required(self) -> bool:
        return bool(self.working_bound != self.historical.bound_prose
                    or self.working_prepared != self.historical.prepared_draft)

    @property
    def raw_draft(self) -> Any:
        return self.historical.raw_draft

    @property
    def selection(self) -> Any:
        return self.historical.selection

    @property
    def prepared_plan(self) -> Any:
        return self.historical.prepared_plan

    @property
    def owner_inputs(self) -> VerifiedGuideOwnerInputs:
        return self.historical.owner_inputs

    def _snapshot(self) -> str:
        return digest({"historical": self.historical._digest,
            **{name: getattr(self, name).model_dump(mode="json") for name in (
                "record", "working_bound", "working_prepared", "working_effective_derivation")},
            "targets": [row.model_dump(mode="json") for row in self.current_lore_targets],
            "effective": [row.model_dump(mode="json") for row in self.effective_lore_links],
            "verifier_code_profile": self.verifier_code_profile, "verifier_code_sha256": self.verifier_code_sha256})

    def validate(self, *, library: Any) -> None:
        from pipeline.research.guide_authoring import (
            _source_snapshot,
            _validate_bound,
            finalize_bound_links,
        )
        from pipeline.research.guide_delivery import (
            packet_original_records,
            validate_original_records,
        )

        self.historical.validate(library=library)
        if self._capability is not _CURRENT_MANUSCRIPT_CAPABILITY or self._snapshot() != self._digest:
            raise ValueError("Current manuscript qualification changed after admission")
        _validate_bound(self.working_bound, library)
        if (self.verifier_code_profile, self.verifier_code_sha256) != _current_manuscript_verifier_profile():
            raise ValueError("Current manuscript verifier profile changed after qualification")
        records = packet_original_records(self.historical.bound_prose.source_packet)
        validate_original_records(library, records)
        if (sorted(records) != self.record.source_closure_evidence_ids
                or digest({key: records[key] for key in sorted(records)}) != self.record.source_closure_records_sha256
                or _source_snapshot(library, records) != self.record.source_snapshot_sha256
                or digest(self.historical.recipe.model_dump(mode="json")) != self.record.protected_recipe_sha256
                or self.record.working_bound_payload_sha256 != digest(self.working_bound.model_dump(mode="json"))
                or self.record.working_prepared_draft_sha256 != digest(self.working_prepared.model_dump(mode="json"))):
            raise ValueError("Current manuscript qualification no longer names its exact retained dependencies")
        if finalize_bound_links(self.working_bound, self.effective_lore_links, library=library) != self.working_prepared:
            raise ValueError("Current retained links no longer reproduce their exact qualified manuscript")


@dataclass(frozen=True)
class _CurrentManuscriptParts:
    """Private construction result; deliberately grants no capability itself."""
    record: HistoricalCatalogQualificationV1
    bound: BoundAuthorProse
    prepared: PreparedDraft
    targets: tuple[ApprovedLoreTarget, ...]
    effective: tuple[LoreLinkOccurrence, ...]
    derivation: EffectiveLinkDerivationV1
    verifier_code_profile: str
    verifier_code_sha256: str


def _current_manuscript_verifier_profile() -> tuple[str, str]:
    from pipeline.research.stage import _code_fingerprints, _code_profile

    selected = _code_profile()
    return selected, digest(_code_fingerprints(selected))


def _validate_historical_native_writer_context(*, recipe: ProtectedAuthoringRecipe | ProtectedAuthoringRecipeV2,
        bound: BoundAuthorProse, selection: GuideSelection, plan: PreparedGuidePlan,
        roots: Mapping[str, Path], library: Any, authenticated_writer_phase: Any = None,
        authenticated_writer_audit: GuideArtifactBinding | None = None
        ) -> tuple[GuideArtifactBinding, GuideArtifactBinding, str]:
    """Authenticate native packet/audit/originals for linked AND pending drafts."""
    from pipeline.research.guide_authoring import (
        planned_field_evidence_paths,
        validate_historical_writer_originals,
        validate_historical_writer_packet_encoding,
    )
    from pipeline.research.guide_correction_inputs import _completed_phase, _Root
    from pipeline.research.guide_delivery import original_delivery_receipt, phase_original_records

    host_packet = {**bound.source_packet, "guide_selection": selection.model_dump(mode="json"),
        "prepared_plan": plan.model_dump(mode="json"),
        "planned_field_evidence_paths": planned_field_evidence_paths(selection, plan)}
    phase = authenticated_writer_phase
    root = _Root(recipe.author_draft.root_id, roots[recipe.author_draft.root_id])
    origin_id = recipe.owner.native_origins.get(root.root_id, root.root_id)
    origin = root if origin_id == root.root_id else _Root(origin_id, roots[origin_id])
    if phase is None:
        phase = _completed_phase(root, recipe.author_draft.path, origin=origin if origin is not root else None)
    if phase.root.root_id != root.root_id or phase.path != recipe.author_draft.path:
        raise ValueError("Historical qualification selected another writer producer")
    verify_native_producer(origin, phase)
    if phase.artifact["payload"] != bound.draft.model_dump(mode="json"):
        raise ValueError("Historical writer payload differs from the protected raw manuscript")
    history = getattr(phase, "delivered_history", None) or phase.history
    wire = json.loads(history[0]["content"])
    # Preserve the existing declared host-generated source-discovery-lead
    # normalization; never restore host facts from the wire being checked.
    wire = {key: value for key, value in wire.items() if key != "source_discovery_leads"}
    if "summary_field_assignment" in wire:
        from pipeline.research.guide_authoring import summary_field_assignment

        host_packet["summary_field_assignment"] = summary_field_assignment(selection)
    audit_meta = wire.get("writer_metadata_audit", {})
    audit_path = recipe.author_draft.path.removesuffix(".json") + "-metadata-audit.json"
    audit, actual_audit_ref = root.read(audit_path, manifested=True)
    if (audit_meta.get("artifact_path") != audit_path or audit_meta.get("artifact_digest") != digest(audit)
            or (authenticated_writer_audit is not None and authenticated_writer_audit != actual_audit_ref)):
        raise ValueError("Historical writer audit is not the exact authenticated metadata artifact")
    originals = phase_original_records(phase)
    validate_historical_writer_originals(host_packet, authenticated_prefix_originals=originals, library=library)
    validate_historical_writer_packet_encoding(host_packet, wire, audit, audit_path=audit_path)
    writer_ref, audit_ref = recipe.author_draft, actual_audit_ref
    delivery_hash = digest(original_delivery_receipt(originals))
    return writer_ref, audit_ref, delivery_hash


def _qualify_current_manuscript_parts(*, recipe: ProtectedAuthoringRecipe | ProtectedAuthoringRecipeV2,
        owner: VerifiedGuideOwnerInputs, bound: BoundAuthorProse, prepared: PreparedDraft,
        plan: PreparedGuidePlan, repair: Any, library: Any, code_profile: str, code_sha256: str,
        authenticated_writer_phase: Any = None, authenticated_writer_audit: GuideArtifactBinding | None = None,
        retained_effective_derivation: Any = None,
        recorded_qualification: GuideArtifactBinding | None = None,
        historical_native_context: tuple[GuideArtifactBinding, GuideArtifactBinding, str] | None = None,
        rank_requirement_effects: Any = None
        ) -> _CurrentManuscriptParts:
    """Authenticate historical encoding, then compile strictly with eligible targets.

    The owning loader invokes this before issuing either capability. Native and
    host provenance remain separate; a stored audit never grants current proof.
    """
    from pipeline.research.guide_authoring import (
        _source_snapshot,
        _validate_bound,
        authored_fields,
        bind_author_prose,
        finalize_bound_links,
        frozen_url_fields,
        qualify_current_lore_catalog,
        requalify_recorded_lore_catalog,
    )
    from pipeline.research.guide_correction_authoring import _stable_field
    from pipeline.research.guide_correction_inputs import _completed_phase, _Root
    from pipeline.research.guide_delivery import (
        packet_original_records,
        phase_original_records,
        validate_original_records,
    )

    owner.validate()
    if owner.selection is None:
        raise ValueError("Historical manuscript qualification requires its exact selected structure")
    _validate_bound(bound, library)
    roots = owner.artifact_roots
    if (code_profile, code_sha256) != _current_manuscript_verifier_profile():
        raise ValueError("Qualification must identify the actual current verifier code")
    recorded = (HistoricalCatalogQualificationV1.model_validate_json(canonical_bytes(
        verify_artifact_binding(recorded_qualification, roots).value)) if recorded_qualification is not None else None)
    if recorded is not None and recorded.protected_recipe_sha256 != digest(recipe.model_dump(mode="json")):
        raise ValueError("Recorded original qualification belongs to another protected recipe")
    for name in ("author_draft", "bound_prose", "prepared_draft", "page", "link_repair", "authoring_receipt"):
        reference = getattr(recipe, name)
        if reference is not None:
            verify_artifact_binding(reference, roots)
    if (prepared.bound_prose_sha256 != bound.bound_prose_sha256
            or prepared.draft_sha256 != bound.original_draft_sha256
            or verify_artifact_binding(recipe.page, roots).value != prepared.page.model_dump(mode="json")
            or verify_artifact_binding(recipe.bound_prose, roots).value != bound.model_dump(mode="json")
            or verify_artifact_binding(recipe.prepared_draft, roots).value != prepared.model_dump(mode="json")):
        raise ValueError("Historical qualification changed the exact saved bound/prepared/page")
    writer_ref: GuideArtifactBinding | None = None
    audit_ref: GuideArtifactBinding | None = None
    host_ref: GuideArtifactBinding | None = None
    delivery_hash: str | None = None
    aag_caption = None
    raw_producer = verify_artifact_binding(recipe.author_draft, roots).value
    if isinstance(raw_producer.get("header"), dict):
        writer_ref, audit_ref, delivery_hash = (historical_native_context
            if historical_native_context is not None else _validate_historical_native_writer_context(
                recipe=recipe, bound=bound, selection=owner.selection, plan=plan, roots=roots, library=library,
                authenticated_writer_phase=authenticated_writer_phase, authenticated_writer_audit=authenticated_writer_audit))
    else:
        # The owner has replayed the declared host receipt before this factory.
        host_ref = recipe.authoring_receipt
        from pipeline.research.guide_authoring_artifacts import (
            GuideAuthoringArtifactsV1,
            GuideAuthoringArtifactsV2,
            read_model,
            validate_authoring_artifacts,
        )

        composed = (read_model(recipe.authoring_output, roots, GuideAuthoringArtifactsV1)
                    if isinstance(recipe, ProtectedAuthoringRecipeV2) else None)
        if isinstance(composed, GuideAuthoringArtifactsV2):
            validate_authoring_artifacts(composed, roots, native_origins=recipe.owner.native_origins)
            if composed.producer.composition_receipt != host_ref:
                raise ValueError("Composed historical manuscript changed its exact assembly receipt")
            if (bound.source_packet.get("aag_visual_component") is not None
                    or bound.source_packet.get("aag_web_component") is not None):
                from pipeline.research.guide_caption import PreparedCaption

                # Reuse the component whose real native source/check and writer
                # were just authenticated, rather than treating image pointers
                # as newly supplied original text during protected rebinding.
                aag_caption = read_model(composed.producer.prepared_caption, roots, PreparedCaption)
        elif composed is not None and (getattr(composed.producer, "derivation", None) == "cast_role_projection"
                or (getattr(composed.producer, "derivation", None) == "binding_only" and (
                    bound.source_packet.get("aag_visual_component") or bound.source_packet.get("aag_web_component")))):
            from pipeline.research.guide_authoring_artifacts import authoring_caption_binding
            from pipeline.research.guide_caption import PreparedCaption
            validate_authoring_artifacts(composed, roots, native_origins=recipe.owner.native_origins)
            caption_ref = authoring_caption_binding(composed, roots)
            if bound.source_packet.get("aag_visual_component") or bound.source_packet.get("aag_web_component"):
                if caption_ref is None:
                    raise ValueError("Metadata authoring lost its exact independent caption component")
                aag_caption = read_model(caption_ref, roots, PreparedCaption)
        elif retained_effective_derivation is None:
            raise ValueError("Historical host catalog requires its exact authenticated effective derivation")
    records = packet_original_records(bound.source_packet)
    validate_original_records(library, records)
    if set(records) != set(bound.offered_evidence_ids):
        raise ValueError("Historical qualification must preserve the complete original source closure")
    if prepared.link_assembly is None:
        raise ValueError("Historical catalog projection requires its accepted effective link assembly")
    effective = [row.model_copy(deep=True) for row in prepared.link_assembly.original_proposals]
    if repair is not None and retained_effective_derivation is None:
        if repair.bound_prose_sha256 != bound.bound_prose_sha256 or repair.lore_links != effective:
            raise ValueError("Accepted repair changed its exact original bound/effective proposals")
        if recipe.link_repair is None:
            raise ValueError("Accepted old repair lacks its exact native producer binding")
        repair_root = _Root(recipe.link_repair.root_id, roots[recipe.link_repair.root_id])
        origin_id = recipe.owner.native_origins.get(repair_root.root_id, repair_root.root_id)
        origin = repair_root if origin_id == repair_root.root_id else _Root(origin_id, roots[origin_id])
        linker = _completed_phase(repair_root, recipe.link_repair.path, origin=origin if origin is not repair_root else None)
        verify_native_producer(origin, linker)
        if (linker.artifact["payload"] != repair.model_dump(mode="json")
                or linker.packet.get("bound_prose_sha256") != bound.bound_prose_sha256
                or referenced_evidence(prepared.link_assembly.assembled_proposals) - phase_original_records(linker).keys()):
            raise ValueError("Accepted old repair lost its actual native bound/delivery identity")
    elif retained_effective_derivation is not None:
        derivation = retained_effective_derivation
        if (derivation.successor_bound_prose_sha256 != bound.bound_prose_sha256
                or (isinstance(derivation, EffectiveLinkDerivationV1) and (
                    derivation.successor_raw_proposals_sha256 != digest([r.model_dump(mode="json") for r in bound.draft.lore_links])
                    or derivation.effective_proposals_sha256 != digest([r.model_dump(mode="json") for r in effective])
                    or derivation.retained_repair_sha256 != (digest(repair.model_dump(mode="json")) if repair else None)))):
            raise ValueError("Historical host effective lineage changed")
        if not isinstance(derivation, EffectiveLinkDerivationV1) and (
                derivation.successor_raw_link_intentions_sha256 != digest([r.model_dump(mode="json") for r in bound.draft.lore_links])
                or derivation.compiled_link_proposals_sha256 != prepared.link_proposals_sha256
                or derivation.retained_link_repair_sha256 != (digest(repair.model_dump(mode="json")) if repair else None)
                or (repair is not None and repair.bound_prose_sha256 != derivation.original_bound_prose_sha256)):
            raise ValueError("Historical binding-only effective lineage changed")
    elif effective != bound.draft.lore_links:
        raise ValueError("Historical effective proposals have no exact owning writer/repair")
    urls = set(frozen_url_fields(prepared.page).values())
    urls.update(row.wiki_url for row in prepared.page.references)
    required = {row.target_id for row in effective} | {t.id for t in bound.lore_targets if t.wiki_url in urls}
    if recorded is None:
        eligibility = qualify_current_lore_catalog(bound.lore_targets, library=library,
            offered_evidence_ids=bound.offered_evidence_ids, source_records=records, required_target_ids=required)
    else:
        eligibility = requalify_recorded_lore_catalog(bound.lore_targets,
            recorded=recorded.catalog_eligibility, library=library,
            offered_evidence_ids=bound.offered_evidence_ids, source_records=records, required_target_ids=required)
    packet = deepcopy(bound.source_packet)
    packet["approved_lore_targets"] = [row.model_dump(mode="json") for row in eligibility.eligible_targets]
    from pipeline.research.guide_retained_authoring import RetainedRequirements
    retained_effect = rank_requirement_effects if isinstance(rank_requirement_effects, RetainedRequirements) else None
    working = bind_author_prose(bound.draft, prepared_plan=plan, selection=owner.selection, library=library,
        offered_evidence_ids=bound.offered_evidence_ids, lore_targets=eligibility.eligible_targets, source_packet=packet,
        rank_requirement_effects=rank_requirement_effects if retained_effect is None else None,
        retained_requirements=retained_effect,
        **({"aag_caption": aag_caption} if aag_caption is not None else {}))
    current = finalize_bound_links(working, effective, library=library)
    if (current.page != prepared.page or current.page_sha256 != prepared.page_sha256
            or current.field_sources != prepared.field_sources or current.gaps != prepared.gaps
            or current.status != prepared.status or current.structurally_complete != prepared.structurally_complete
            or current.link_assembly is None
            or current.link_assembly.original_proposals != prepared.link_assembly.original_proposals
            or current.link_assembly.assembled_proposals != prepared.link_assembly.assembled_proposals
            or frozen_url_fields(current.page) != frozen_url_fields(prepared.page)):
        raise ValueError("Current qualification changed protected content, effective links, proof or readiness")
    preserved = [_stable_field(bound.draft.page, path) for path in authored_fields(bound.draft.page)]
    edge = EffectiveLinkDerivationV1(original_bound_prose_sha256=bound.bound_prose_sha256,
        original_raw_proposals_sha256=digest([r.model_dump(mode="json") for r in bound.draft.lore_links]),
        retained_repair_sha256=digest(repair.model_dump(mode="json")) if repair else None,
        retained_derivation_sha256=digest(retained_effective_derivation.model_dump(mode="json")) if retained_effective_derivation else None,
        original_effective_proposals_sha256=digest([r.model_dump(mode="json") for r in effective]),
        successor_bound_prose_sha256=working.bound_prose_sha256,
        successor_raw_proposals_sha256=digest([r.model_dump(mode="json") for r in working.draft.lore_links]),
        effective_proposals_sha256=digest([r.model_dump(mode="json") for r in effective]),
        path_map={path: path for path in authored_fields(bound.draft.page)}, preserved_fields=preserved)
    record = HistoricalCatalogQualificationV1(protected_recipe_sha256=digest(recipe.model_dump(mode="json")),
        original_bound_prose=recipe.bound_prose, original_prepared_draft=recipe.prepared_draft,
        original_page=recipe.page, original_link_repair=recipe.link_repair, original_authoring_receipt=recipe.authoring_receipt,
        historical_writer_phase=writer_ref, historical_writer_audit=audit_ref, historical_host_receipt=host_ref,
        historical_original_delivery_sha256=delivery_hash,
        original_qualification_code_profile=recorded.original_qualification_code_profile if recorded else code_profile,
        original_qualification_code_sha256=recorded.original_qualification_code_sha256 if recorded else code_sha256,
        original_qualification_reader_view_sha256=(recorded.original_qualification_reader_view_sha256
            if recorded else library.view_digest), source_closure_evidence_ids=sorted(records),
        source_closure_records_sha256=digest({key: records[key] for key in sorted(records)}),
        source_snapshot_sha256=_source_snapshot(library, records), offered_catalog_sha256=eligibility.offered_catalog_sha256,
        eligible_catalog_sha256=eligibility.eligible_catalog_sha256, catalog_eligibility=eligibility,
        raw_proposals_sha256=edge.original_raw_proposals_sha256, effective_proposals_sha256=edge.effective_proposals_sha256,
        assembled_proposals_sha256=digest([r.model_dump(mode="json") for r in current.link_assembly.assembled_proposals]),
        preserved_page_sha256=current.page_sha256,
        preserved_field_sources_sha256=digest({path: [r.model_dump(mode="json") for r in rows]
            for path, rows in current.field_sources.items()}), preserved_frozen_urls_sha256=digest(frozen_url_fields(current.page)),
        working_bound_prose_sha256=working.bound_prose_sha256,
        working_bound_payload_sha256=digest(working.model_dump(mode="json")),
        working_prepared_draft_sha256=digest(current.model_dump(mode="json")), working_effective_derivation=edge)
    if recorded is not None and record != recorded:
        raise ValueError("Current semantic/source reproduction differs from the authenticated original qualification")
    return _CurrentManuscriptParts(record, working, current, tuple(eligibility.eligible_targets), tuple(effective), edge,
        code_profile, code_sha256)


def _seal_current_manuscript(protected: VerifiedProtectedAuthoringInputs,
                             parts: _CurrentManuscriptParts) -> VerifiedCurrentManuscriptQualification:
    result = VerifiedCurrentManuscriptQualification(protected, parts.record, parts.bound, parts.prepared,
        parts.targets, parts.effective, parts.derivation, parts.verifier_code_profile, parts.verifier_code_sha256,
        _CURRENT_MANUSCRIPT_CAPABILITY, "")
    from dataclasses import replace

    return replace(result, _digest=result._snapshot())


def qualify_current_manuscript(protected: VerifiedProtectedAuthoringInputs, *, library: Any,
        code_profile: str, code_sha256: str, retained_effective_derivation: Any = None,
        authenticated_writer_phase: Any = None, authenticated_writer_audit: GuideArtifactBinding | None = None,
        recorded_qualification: GuideArtifactBinding | None = None
        ) -> VerifiedCurrentManuscriptQualification:
    """Cold-replay the exact old-to-working derivation without saving any file."""
    protected.validate(library=library)
    parts = _qualify_current_manuscript_parts(recipe=protected.recipe, owner=protected.owner_inputs,
        bound=protected.bound_prose, prepared=protected.prepared_draft, plan=protected.prepared_plan,
        repair=protected.retained_link_repair, library=library, code_profile=code_profile, code_sha256=code_sha256,
        retained_effective_derivation=retained_effective_derivation,
        authenticated_writer_phase=authenticated_writer_phase, authenticated_writer_audit=authenticated_writer_audit,
        recorded_qualification=recorded_qualification, rank_requirement_effects=protected.rank_requirement_effects)
    return _seal_current_manuscript(protected, parts)


@dataclass(frozen=True)
class _VerifiedSourceCoverageReturn:
    prior: VerifiedGuideOwnerInputs
    result: Any
    _digest: str
    _capability: object = field(repr=False)

    def validate(self, entries: GuideEntries, proposal: Any, selection: Any) -> None:
        self.prior.validate()
        if (self._capability is not _CAPABILITY or entries != self.result.entries
                or proposal != self.prior.selection_proposal or selection != self.result.selection
                or self._digest != digest({"prior": self.prior.snapshot_sha256,
                    "entries": owner_state(entries), "selection": selection.model_dump(mode="json"),
                    "receipt": self.result.receipt})):
            raise ValueError("Qualified source coverage component changed")


def qualify_loaded_source_coverage_return(loaded: Any) -> _VerifiedSourceCoverageReturn | None:
    """Select only the exact parent's declared owner state, then replay the new source judgment."""
    from types import SimpleNamespace

    from pipeline.research.guide_correction_contracts import (
        GuideCorrectionRequestV8,
        SourceCoverageReturnScope,
        parse_correction_request_json,
    )
    from pipeline.research.guide_correction_inputs import _Root
    from pipeline.research.guide_source_coverage_revision import qualify_source_coverage_return

    receipt = loaded.entries.source_packet.get("source_coverage_return")
    if receipt is None:
        return None
    authority = GuideArtifactBinding.model_validate_json(canonical_bytes(receipt["authority"]))
    request = parse_correction_request_json(canonical_bytes(verify_artifact_binding(authority, loaded.artifact_roots).value))
    if not isinstance(request, GuideCorrectionRequestV8) or not isinstance(request.work_scope, SourceCoverageReturnScope):
        raise ValueError("Source coverage successor lacks its exact V8 owner request")
    from pipeline.research.guide_correction_inputs import load_accepted_component_inputs
    from pipeline.research.results import _verify_correction_result

    current_root = _Root(authority.root_id, loaded.artifact_roots[authority.root_id])
    _verify_correction_result(current_root.path, current_root.manifest,
        current_root.read("guide-report.json", manifested=True)[0])
    parent = _Root(request.parent_manifest.root_id, loaded.artifact_roots[request.parent_manifest.root_id])
    if parent.manifest_binding != request.parent_manifest:
        raise ValueError("Source coverage predecessor manifest changed")
    prior_loaded = load_accepted_component_inputs(parent.path, loaded.page_id,
        seed_root=Path(loaded.source_seed_path).parent.parent / ("component-prior-" + request.parent_manifest.raw_sha256),
        lineage_roots=loaded.artifact_roots, work_scope=request.work_scope)
    prior = prior_loaded.owner_inputs
    sources = SimpleNamespace(coordinate_observation=lambda key: loaded.provider_index.coordinate_observation(key, loaded.library),
        quest_start_observation=lambda key: loaded.provider_index.quest_start_observation(key, loaded.library))
    from pipeline.research.guide_correction_contracts import (
        ComponentFinishAcceptedSource,
        ComponentWorkAuthorization,
    )
    from pipeline.research.guide_source_coverage_revision import qualify_accepted_source_return

    permission = ComponentWorkAuthorization.model_validate_json(canonical_bytes(
        verify_artifact_binding(request.work_authorization, loaded.artifact_roots).value))
    retained_source = None
    if isinstance(permission.transition, ComponentFinishAcceptedSource):
        retained_source = qualify_accepted_source_return(prior, permission.transition.native_authority,
            permission.transition.source_phase, roots=loaded.artifact_roots, library=loaded.library,
            sources=sources, native_origins=prior.provenance.native_origins)
        retained_source.validate(request, request.work_scope)
    result = qualify_source_coverage_return(prior, request.work_scope, current_entries=loaded.entries,
        current_selection=loaded.selection, receipt=receipt, roots=loaded.artifact_roots, library=loaded.library,
        sources=sources, authority_binding=authority, native_origins=prior.provenance.native_origins,
        child_guides=loaded.child_guides, retained_source=retained_source)
    proof = _VerifiedSourceCoverageReturn(prior, result, digest({"prior": prior.snapshot_sha256,
        "entries": owner_state(result.entries), "selection": result.selection.model_dump(mode="json"),
        "receipt": result.receipt}), _CAPABILITY)
    proof.validate(loaded.entries, loaded.selection_proposal, loaded.selection)
    return proof


def qualified_source_coverage_owner_inputs(run: Any, retained: VerifiedGuideOwnerInputs, result: Any, *,
        authority_binding: GuideArtifactBinding, child_guides: Sequence[Any] = (),
        artifact_roots: Mapping[str, Path] | None = None, retained_source: Any = None) -> VerifiedGuideOwnerInputs:
    """Seal the actual new source phase and explicit host selector derivation."""
    from pipeline.research.guide_correction_contracts import parse_correction_request_json
    from pipeline.research.guide_correction_inputs import _completed_phase, _Root
    from pipeline.research.guide_delivery import merge_original_records, phase_original_records
    from pipeline.research.guide_source_coverage_revision import qualify_source_coverage_return

    retained.validate()
    root = _current_root(run)
    roots = {**retained.artifact_roots, **dict(artifact_roots or {}), root.root_id: root.path, "child": root.path}
    request = parse_correction_request_json(canonical_bytes(verify_artifact_binding(authority_binding, roots).value))
    reproduced = qualify_source_coverage_return(retained, request.work_scope, current_entries=result.entries,
        current_selection=result.selection, receipt=result.receipt, roots=roots, library=run.library,
        sources=run.sources, authority_binding=authority_binding,
        native_origins=retained.provenance.native_origins, child_guides=child_guides, retained_source=retained_source)
    if reproduced != result:
        raise ValueError("Current source coverage differs from its actual producer replay")
    reference = GuideArtifactBinding.model_validate_json(canonical_bytes(result.receipt["source_phase"]))
    phase_root = _Root(reference.root_id, roots[reference.root_id])
    phase = _completed_phase(phase_root, reference.path)
    verify_native_producer(phase_root, phase)
    original = phase_original_records(phase)
    records = merge_original_records(dict(retained.source_records), original)
    owners = {key: set(value) for key, value in retained.by_owner.items()}
    owners.setdefault("entries", set()).update(original)
    refs = [*retained.producer_bindings, reference]
    return _verified_owner_inputs(basis=retained.basis, entries=result.entries, library=run.library,
        records=records, by_owner=owners, producer_bindings=refs,
        selection_proposal=retained.selection_proposal, selection=result.selection,
        provenance=retained.provenance, artifact_roots=roots)


def _rank_component_proof(inputs: Any, derivation: GuideArtifactBinding) -> OwnerRankDerivation:
    """Bind the actual composed parent's source review without legacy filename guesses."""
    from pipeline.research.guide_correction_contracts import parse_correction_request_json
    from pipeline.research.guide_correction_inputs import _completed_phase, _Root

    wrapper = verify_artifact_binding(derivation, inputs.artifact_roots).value
    request = parse_correction_request_json(canonical_bytes(verify_artifact_binding(
        GuideArtifactBinding.model_validate(wrapper["authority"]), inputs.artifact_roots).value))
    scope = request.work_scope
    source = scope.rank_decisions[0]
    if source.raw_sha256 != inputs.rank_delivery.qualified_delivery_raw_sha256:
        raise ValueError("Rank component source binding differs from its actual qualified delivery")
    root = _Root(source.root_id, inputs.artifact_roots[source.root_id])
    origin_id = inputs.owner_inputs.provenance.native_origins.get(source.root_id, source.root_id)
    origin = root if origin_id == root.root_id else _Root(origin_id, inputs.artifact_roots[origin_id])
    phase = _completed_phase(root, source.path, origin=origin if origin is not root else None)
    verify_native_producer(origin, phase)
    marker = phase.packet["source_review_metadata_audit"]
    audit, audit_ref = root.read(marker["artifact_path"], manifested=True)
    if digest(audit) != marker["artifact_digest"]:
        raise ValueError("Rank component source metadata audit changed")
    draft_root = _Root(scope.prepared_draft.root_id, inputs.artifact_roots[scope.prepared_draft.root_id])
    page, page_ref = draft_root.read(scope.prepared_draft.path, manifested=True, member="page")
    if page != inputs.prepared_draft.page.model_dump(mode="json"):
        raise ValueError("Rank component proof changed the preserved source-reviewed page")
    return OwnerRankDerivation(derivation=derivation, original_proposal=scope.selection_proposal,
        original_selection=scope.selection, original_page=page_ref, source_review=source, metadata_audit=audit_ref)


def _qualified_rank_component_from_bundle(bundle: Any, loaded: Any) -> Any:
    """Replay only the explicit new host recipe against its exact historical parent."""
    from dataclasses import replace

    from pipeline.research.guide_correction_contracts import (
        GuideCorrectionRequestV8,
        RankCoverageReturnScope,
        parse_correction_request_json,
    )
    from pipeline.research.guide_correction_inputs import _Root, load_accepted_component_inputs
    from pipeline.research.guide_selection_corrections import (
        HostRankCoverageReturnDerivation,
        qualify_rank_coverage_return,
    )

    proof = bundle.rank_derivation
    if proof is None:
        return None
    raw = verify_artifact_binding(proof.derivation, loaded.artifact_roots).value
    if raw.get("schema_version") != "host_rank_coverage_return.v1":
        return None
    wrapper = HostRankCoverageReturnDerivation.model_validate_json(canonical_bytes(raw))
    authority = wrapper.authority
    request = parse_correction_request_json(canonical_bytes(verify_artifact_binding(authority, loaded.artifact_roots).value))
    if not isinstance(request, GuideCorrectionRequestV8) or not isinstance(request.work_scope, RankCoverageReturnScope):
        raise ValueError("Rank component derivation lacks its exact V8 work request")
    parent = _Root(request.parent_manifest.root_id, loaded.artifact_roots[request.parent_manifest.root_id])
    if parent.manifest_binding != request.parent_manifest or request.page_id != loaded.page_id:
        raise ValueError("Rank component historical owner manifest or page changed")
    prior = load_accepted_component_inputs(parent.path, loaded.page_id,
        seed_root=Path(loaded.source_seed_path).parent.parent / ("rank-component-prior-" + request.parent_manifest.raw_sha256),
        lineage_roots=loaded.artifact_roots, work_scope=request.work_scope)
    if proof.derivation.root_id != authority.root_id:
        from pipeline.research.guide_selection_corrections import qualify_rank_host_completion_link
        current = _Root(proof.derivation.root_id, loaded.artifact_roots[proof.derivation.root_id])
        link, link_binding = current.read("correction/rank-host-completion.json", manifested=True)
        result = qualify_rank_host_completion_link(prior, binding=link_binding,
            roots=loaded.artifact_roots, library=prior.library)
        if (link["host_authority"]["root_id"] != proof.derivation.root_id
                or verify_artifact_binding(GuideArtifactBinding.model_validate(link["native_derivation"]), loaded.artifact_roots).value
                    != wrapper.model_dump(mode="json")):
            raise ValueError("Rank host completion changed its preserved original derivation")
    else:
        result = qualify_rank_coverage_return(prior, request.work_scope, receipt=wrapper,
            roots=loaded.artifact_roots, library=prior.library, authority_binding=authority)
    proof_inputs = replace(prior, artifact_roots=loaded.artifact_roots)
    if (_rank_component_proof(proof_inputs, proof.derivation) != proof
            or result.proposal != loaded.selection_proposal or result.selection != loaded.selection
            or owner_state(result.entries) != owner_state(loaded.entries)):
        raise ValueError("Rank component host selection or original proof inventory does not reproduce")
    return result


_LOADED_RANK_COMPONENT_CAPABILITY = object()


def _loaded_rank_component_frame(bundle: Any, loaded: Any) -> str:
    return digest({"proof": bundle.rank_derivation.model_dump(mode="json") if bundle.rank_derivation else None,
        "page": loaded.page_id, "depiction": loaded.depiction_key, "basis": owner_state(loaded.basis),
        "boundary": loaded.basis.boundary.model_dump(mode="json"), "entries": owner_state(loaded.entries),
        "proposal": owner_state(loaded.selection_proposal), "selection": owner_state(loaded.selection),
        "reader_view": loaded.library.view_digest,
        "roots": {key: [str(Path(path)), str(archive_identity_path(path))]
            for key, path in loaded.artifact_roots.items()}})


def _loaded_rank_component_snapshot(result: Any) -> str:
    return digest({"entries": owner_state(result.entries), "proposal": owner_state(result.proposal),
        "selection": owner_state(result.selection), "receipt": result.receipt.model_dump(mode="json"),
        "ready": result.ready, "discharge": owner_state(result.rank_discharge),
        "requirements": result.requirement_effects._snapshot()})


@dataclass(frozen=True)
class _QualifiedLoadedRankComponent:
    """One cold loader's actual rank proof, handed directly to its two receivers."""
    result: Any
    receiver_library: Any
    original_effect_library: Any
    operation_identity: object
    frame_sha256: str
    result_sha256: str
    closure: Any
    _capability: object = field(repr=False)

    def for_inputs(self, bundle: Any, loaded: Any) -> Any:
        from pipeline.research.archive_read_context import require_live_archive_access
        from pipeline.research.historical_verification import historical_verification_identity

        if self._capability is not _LOADED_RANK_COMPONENT_CAPABILITY:
            raise ValueError("Rank component handoff lacks its actual qualified producer")
        if historical_verification_identity() is not self.operation_identity:
            raise ValueError("Rank component handoff is outside its original load operation")
        try:
            require_live_archive_access()
        except ValueError:
            return None  # Archive/inventory mode requires its own ordinary replay.
        if (loaded.library is not self.receiver_library
                or _loaded_rank_component_frame(bundle, loaded) != self.frame_sha256):
            return None  # An older protected recipe needs its own ordinary replay.
        self.closure.validate()
        verify_artifact_binding(bundle.rank_derivation.derivation, loaded.artifact_roots)
        effect = self.result.requirement_effects
        if effect.context.inputs.library is not self.original_effect_library:
            raise ValueError("Rank component handoff changed its original source owner")
        effect.validate()
        if _loaded_rank_component_snapshot(self.result) != self.result_sha256:
            raise ValueError("Rank component handoff changed its qualified result")
        return self.result


def qualify_loaded_rank_component(bundle: Any, loaded: Any) -> _QualifiedLoadedRankComponent | None:
    """Carry the existing modern proof within this load; no memo or new approval."""
    from pipeline.research.archive_read_context import require_live_archive_access
    from pipeline.research.guide_selection_corrections import RankCoverageReturnResult
    from pipeline.research.historical_verification import (
        historical_read_closure,
        historical_verification_identity,
    )

    operation_identity = historical_verification_identity()
    if bundle.rank_derivation is None or operation_identity is None:
        return None
    try:
        require_live_archive_access()
    except ValueError:
        return None  # Confined/archive readers keep their existing replay path.
    with historical_read_closure() as closure:
        result = _qualified_rank_component_from_bundle(bundle, loaded)
        if result is None:
            return None  # Legacy rank recipes still use their existing validator.
        if not isinstance(result, RankCoverageReturnResult):
            raise ValueError("Rank component handoff requires an actual modern result")
        result.requirement_effects.validate()
        return _QualifiedLoadedRankComponent(result, loaded.library,
            result.requirement_effects.context.inputs.library, operation_identity, _loaded_rank_component_frame(bundle, loaded),
            _loaded_rank_component_snapshot(result), closure, _LOADED_RANK_COMPONENT_CAPABILITY)


def qualified_rank_component_owner_inputs(run: Any, inputs: Any, result: Any, *,
        authority_binding: GuideArtifactBinding,
        native_authority_binding: GuideArtifactBinding | None = None) -> VerifiedGuideOwnerInputs:
    """Seal actual source approvals and both new dependency producers, never flags."""
    from dataclasses import replace

    from pipeline.research.guide_correction_inputs import _completed_phase, _Root
    from pipeline.research.guide_delivery import merge_original_records, phase_original_records
    from pipeline.research.guide_selection_corrections import (
        ReconciledRankSelection,
        qualify_rank_coverage_return,
    )

    retained = inputs.owner_inputs
    retained.validate()
    root = _current_root(run)
    roots = {**inputs.artifact_roots, root.root_id: root.path, "child": root.path}
    native_authority = native_authority_binding or authority_binding
    completion_binding = None
    if native_authority != authority_binding:
        from pipeline.research.guide_selection_corrections import qualify_rank_host_completion_link
        completion_binding = root.read("correction/rank-host-completion.json", manifested=True)[1]
        reproduced = qualify_rank_host_completion_link(inputs, binding=completion_binding,
            roots=roots, library=inputs.library)
    else:
        reproduced = qualify_rank_coverage_return(inputs, result.requirement_effects.context.scope,
            receipt=result.receipt, roots=roots, library=inputs.library, authority_binding=authority_binding)
    if reproduced.receipt != result.receipt or reproduced.selection != result.selection:
        raise ValueError("Current rank component result differs from exact producer replay")
    selected = qualified_rank_owner_inputs(retained, result.rank_discharge,
        ReconciledRankSelection(result.proposal, result.selection, result.receipt.rank_receipt), library=run.library)
    reference = owner_producer_binding(run, "correction/rank-selection-derivation.json")
    if verify_artifact_binding(reference, roots).value != result.receipt.model_dump(mode="json"):
        raise ValueError("Rank component retained host derivation changed")
    proof = _rank_component_proof(replace(inputs, artifact_roots=roots), reference)
    extra = []
    records = dict(retained.source_records)
    if result.receipt.warning_dependencies is not None:
        pair = result.receipt.warning_dependencies
        for ref in (pair.owner_producer, pair.independent_producer):
            phase = _completed_phase(_Root(ref.root_id, roots[ref.root_id]), ref.path)
            records = merge_original_records(records, phase_original_records(phase))
            extra.append(ref)
    provenance = retained.provenance.model_copy(deep=True, update={
        "selection_proposal": result.proposal, "selection": result.selection, "rank_derivation": proof,
        "native_phases": list(dict.fromkeys([*retained.provenance.native_phases, *extra])),
        "immutable_inputs": list(dict.fromkeys([*retained.provenance.immutable_inputs, reference, authority_binding, native_authority,
            *([completion_binding] if completion_binding is not None else [])])),
        "producers": retained.provenance.producers.model_copy(update={"selection_proposal": reference,
            "selection": owner_producer_binding(run, f"editorial/{inputs.page_id}/guide-selection.json")})})
    return _verified_owner_inputs(basis=retained.basis, entries=result.entries, library=run.library,
        records=records, by_owner={**retained.by_owner, "rank_warning_dependency": set(records) - set(retained.source_records)},
        producer_bindings=[*selected.producer_bindings, reference, authority_binding, native_authority,
            *([completion_binding] if completion_binding is not None else []), *extra],
        selection_proposal=result.proposal, selection=result.selection, provenance=provenance, artifact_roots=roots)

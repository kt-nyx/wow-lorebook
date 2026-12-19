"""Carry already-qualified authoring authority; never create a new source judgment."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from pipeline.research.guide_correction_contracts import (
    GuideArtifactBinding,
    verify_artifact_binding,
)
from pipeline.research.historical_verification import (
    historical_read_closure,
    historical_verification_operation,
    retain_verified_context,
    retained_verification_build,
    retained_verification_get,
    retained_verification_key,
)
from pipeline.research.runtime import canonical_bytes, digest


def conserve_retained_authoring_originals(receiver: Any, predecessor: Any, *, library: Any) -> Any:
    """Transfer the accepted predecessor's used originals before receiver checks.

    The caller has replayed the typed metadata operation. New draft citations
    are deliberately not an input to this authority-conservation factory.
    """
    from pipeline.research.guide_delivery import merge_original_records, validate_original_records
    from pipeline.research.guide_owner_inputs import (
        VerifiedGuideOwnerInputs,
        VerifiedProtectedAuthoringInputs,
        _verified_owner_inputs,
    )
    from pipeline.research.packets import referenced_evidence

    if not isinstance(receiver, VerifiedGuideOwnerInputs) or not isinstance(predecessor, VerifiedProtectedAuthoringInputs):
        raise ValueError("Retained originals require actual qualified owner and predecessor capabilities")
    receiver.validate()
    predecessor.validate(library=library)
    source = predecessor.owner_inputs
    if (library.view_digest != source.library.view_digest
            or receiver.library.view_digest != library.view_digest
            or receiver.basis.metadata != source.basis.metadata
            or receiver.basis.boundary != source.basis.boundary):
        raise ValueError("Retained original authority changed its page, opening or source view")
    ids = set().union(*(source.by_owner.get(name, ()) for name in (
        "preserved_authoring", "protected_authoring", "retained_authoring")))
    ids |= referenced_evidence(predecessor.plan_proposal, predecessor.retained_link_repair)
    if predecessor.prepared_draft.link_assembly is not None:
        ids |= referenced_evidence(predecessor.prepared_draft.link_assembly.assembled_proposals)
    if ids - source.authorized_original_ids:
        raise ValueError("Retained authoring original was never qualified by its actual producer")
    originals = {key: source.source_records[key] for key in ids}
    validate_original_records(library, originals)
    return _verified_owner_inputs(basis=receiver.basis, entries=receiver.entries, library=library,
        records=merge_original_records(receiver.source_records, originals),
        by_owner={**receiver.by_owner, "retained_authoring": set(receiver.by_owner.get("retained_authoring", ())) | ids},
        producer_bindings=tuple(dict.fromkeys([*receiver.producer_bindings, *source.producer_bindings])),
        selection_proposal=receiver.selection_proposal, selection=receiver.selection,
        provenance=receiver.provenance, artifact_roots={**source.artifact_roots, **receiver.artifact_roots})


@dataclass(frozen=True)
class RetainedRequirements:
    context: Any
    request: Any
    _capability: object

    def validate(self) -> None:
        from pipeline.research.guide_owner_inputs import _AUTHORING_CAPABILITY
        from pipeline.research.guide_owner_prose import owner_prose_scope
        if self._capability is not _AUTHORING_CAPABILITY or owner_prose_scope(self.request) is None:
            raise ValueError("Retained requirement continuation needs an exact owner-prose request")
        self.context.validate()
        scope = self.request.work_scope
        if (scope.authoring != self.context.current.recipe.authoring_output
                or self.request.parent_page_sha256 != self.context.current.prepared_draft.page_sha256):
            raise ValueError("Retained requirements changed their current manuscript baseline")

    def _snapshot(self) -> str:
        return digest({"context": self.context.identity_sha256, "request": self.request.model_dump(mode="json")})

    def validate_plan(self, proposal: Any, selection: Any) -> None:
        self.validate()
        if proposal != self.context.current.plan_proposal or selection != self.context.current.selection:
            raise ValueError("Retained requirements changed the accepted current plan")

    @property
    def plan_dependency_hashes(self) -> Any:
        effect = self.context.current.rank_requirement_effects
        return effect.plan_dependency_hashes if effect is not None else frozenset()

    def permits_dependency(self, dependency: Any, original: Any, current: Any) -> bool:
        self.validate()
        effect = self.context.current.rank_requirement_effects
        return effect is not None and effect.permits_dependency(dependency, original, current)

    def validate_draft(self, draft: Any, selection: Any) -> None:
        from pipeline.research.guide_authoring import validate_prose_revision
        self.validate()
        prior = self.context.current.raw_draft
        if selection != self.context.current.selection:
            raise ValueError("Retained requirements changed the current selected structure")
        validate_prose_revision(SimpleNamespace(draft=draft), prior_draft=prior,
            allowed_fields=self.request.work_scope.body_fields)
        for index, warning in enumerate(prior.writer_gaps):
            if index >= len(draft.writer_gaps) or draft.writer_gaps[index] != warning:
                raise ValueError("A prose edit cannot remove or rewrite retained warning records")

    def permits_warning(self, index: int, warning: Any) -> bool:
        self.validate()
        prior = self.context.current
        if (prior.rank_requirement_effects is None or index >= len(prior.raw_draft.writer_gaps)
                or prior.raw_draft.writer_gaps[index] != warning):
            return False
        # Editing an approval-dependent actor field needs new qualification.
        target = warning.field_path
        if any(target == path or target.startswith(path + "/") or path.startswith(target + "/")
                for path in self.request.work_scope.body_fields):
            return False
        return prior.rank_requirement_effects.permits_warning(index, warning)


@dataclass(frozen=True)
class QualifiedRetainedAuthoringContext:
    current: Any
    origin_planning: Any
    library: Any
    _capability: object
    _digest: str

    def _record(self) -> dict[str, Any]:
        current = self.current
        steps = []
        node = current
        while node.retained_predecessor is not None:
            if node.recipe.authoring_receipt is None:
                raise ValueError("Retained authoring lost its exact metadata operation receipt")
            steps.append(node.recipe.authoring_receipt.model_dump(mode="json"))
            node = node.retained_predecessor
        return {"schema_version": "retained_authoring_context.v1",
            "parent_manifest": current.recipe.owner.parent_manifest.model_dump(mode="json"),
            "current_authoring": current.recipe.authoring_output.model_dump(mode="json"),
            "current_page_sha256": current.prepared_draft.page_sha256,
            "current_selection_sha256": digest(current.selection.model_dump(mode="json")),
            "current_plan_sha256": current.prepared_plan.plan_sha256,
            "origin_plan": self.origin_planning.producer.model_dump(mode="json"),
            "historical_public_producers": self.origin_planning.public_selection_receipt.model_dump(mode="json"),
            "metadata_operations": steps,
            "original_records_sha256": digest(dict(current.owner_inputs.source_records)),
            "effective_requirements_sha256": current.rank_requirement_effects._snapshot()
                if current.rank_requirement_effects is not None else None}

    def validate(self) -> None:
        from pipeline.research.guide_owner_inputs import _AUTHORING_CAPABILITY
        current_library = self.current.owner_inputs.library
        if self.library.view_digest != current_library.view_digest:
            raise ValueError("Retained authoring consumer changed its accepted source frame")
        self.current.validate(library=current_library)
        if (self._capability is not _AUTHORING_CAPABILITY or self._digest != digest(self._record())
                or self.origin_planning.public_selection_receipt is None):
            raise ValueError("Retained authoring lacks its current qualified plan and historical native origin")

    def historical_graph_snapshot(self) -> str:
        """Check nested mutable containers behind already-issued capabilities.

        Ancestors' stored digest strings alone are not their current contents.
        Their source readers remain their original owners throughout this walk.
        """
        seen: set[int] = set()
        pending = [self.current, self.origin_planning]
        snapshots = []
        while pending:
            node = pending.pop()
            if id(node) in seen:
                continue
            seen.add(id(node))
            node.owner_inputs.validate()
            actual = node._snapshot()
            if actual != node._digest:
                raise ValueError("Retained historical graph changed after qualification")
            snapshots.append(actual)
            pending.extend(value for name in ("retained_predecessor", "native_planning_origin",
                "host_authoring", "host_plan_predecessor") if (value := getattr(node, name, None)) is not None)
        return digest(snapshots)

    def record(self) -> dict[str, Any]:
        self.validate()
        return self._record()

    @property
    def identity_sha256(self) -> str:
        return digest(self.record())

    @property
    def effective(self) -> Any:
        from pipeline.research.guide_public_selection_io import (
            _functional_obligations,
            qualify_public_selection,
        )
        from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions
        self.validate()
        origin = self.origin_planning
        owner = origin.owner_inputs
        # Source decisions keep their producer's qualified reader. The body
        # reader need only contain its actual writing delivery, not unused
        # source/metadata proofs from those earlier operations.
        basis = authoring_basis_with_entry_dispositions(owner.basis, owner.selection_proposal.questions,
            library=owner.library, offered_evidence_ids=owner.authorized_original_ids,
            entries=owner.entries, selection=owner.selection)
        public = qualify_public_selection(origin.public_selection_receipt, owner=owner, basis=basis,
            selection=owner.selection, library=owner.library, roots=owner.artifact_roots,
            native_origins=owner.provenance.native_origins if owner.provenance else {})
        remaining = public.effective.remaining_dependencies
        effect = self.current.rank_requirement_effects
        if effect is not None:
            from pipeline.research.guide_authoring import owner_question_maps
            current_owner = self.current.owner_inputs
            frame = authoring_basis_with_entry_dispositions(current_owner.basis, current_owner.selection_proposal.questions,
                library=current_owner.library, offered_evidence_ids=current_owner.authorized_original_ids,
                entries=current_owner.entries, selection=current_owner.selection)
            origin_questions, current_questions = owner_question_maps(frame, current_owner)
            def retained_requirement(row):
                identity = (row.owner, row.question.key)
                for dep in self.current.plan_proposal.question_dependencies:
                    if (dep.question_ref.owner, dep.question_ref.key) == identity:
                        original, current = origin_questions.get(identity), current_questions.get(identity)
                        if original is not None and current is not None and effect.permits_dependency(dep, original, current):
                            return False
                return True
            remaining = tuple(row for row in remaining if retained_requirement(row))
        return replace(public.effective, functional_obligations=tuple(
            _functional_obligations(self.current.owner_inputs, self.current.selection)), remaining_dependencies=remaining)

    def validate_current(self, owner: Any, selection: Any, plan: Any) -> None:
        self.validate()
        owner.validate()
        if (owner.entries != self.current.owner_inputs.entries or selection != self.current.selection
                or plan != self.current.prepared_plan or owner.basis.boundary != self.current.owner_inputs.basis.boundary):
            raise ValueError("Retained authoring context changed its current facts, plan or selected structure")

    def requirements_for(self, draft: Any, request: Any) -> RetainedRequirements:
        from pipeline.research.guide_owner_inputs import _AUTHORING_CAPABILITY
        value = RetainedRequirements(self, request, _AUTHORING_CAPABILITY)
        value.validate_draft(draft, self.current.selection)
        return value


def retained_authoring_context(protected: Any, *, library: Any) -> QualifiedRetainedAuthoringContext:
    from pipeline.research.guide_owner_inputs import (
        _AUTHORING_CAPABILITY,
        VerifiedProtectedAuthoringInputs,
    )
    if (not isinstance(protected, VerifiedProtectedAuthoringInputs)
            or protected.retained_predecessor is None or protected.native_planning_origin is None
            or protected.native_planning_origin.public_selection_receipt is None):
        raise ValueError("Accepted host planning has no authenticated retained public-plan origin")
    result = QualifiedRetainedAuthoringContext(protected, protected.native_planning_origin, library,
        _AUTHORING_CAPABILITY, "")
    return replace(result, _digest=digest(result._record()))


@dataclass(frozen=True)
class QualifiedPlanningContext:
    effective: Any
    native_receipt: Any = None
    retained: QualifiedRetainedAuthoringContext | None = None

    @property
    def kind(self) -> str:
        return "retained" if self.retained is not None else "native"

    def record(self) -> dict[str, Any]:
        return self.retained.record() if self.retained is not None else self.native_receipt.model_dump(mode="json")

    @property
    def identity_sha256(self) -> str:
        return digest(self.record())


def planning_context(planning_inputs: Any, *, library: Any) -> QualifiedPlanningContext:
    from pipeline.research.guide_public_selection_io import qualify_public_selection
    from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions
    owner = planning_inputs.owner_inputs
    owner.validate()
    if planning_inputs.public_selection_receipt is None:
        context = retained_authoring_context(planning_inputs.host_authoring, library=library)
        context.validate_current(owner, owner.selection, planning_inputs.plan)
        return QualifiedPlanningContext(context.effective, retained=context)
    basis = authoring_basis_with_entry_dispositions(owner.basis, owner.selection_proposal.questions,
        library=library, offered_evidence_ids=owner.authorized_original_ids, entries=owner.entries, selection=owner.selection)
    public = qualify_public_selection(planning_inputs.public_selection_receipt, owner=owner, basis=basis,
        selection=owner.selection, library=library, roots=owner.artifact_roots,
        native_origins=owner.provenance.native_origins if owner.provenance else {})
    return QualifiedPlanningContext(public.effective, native_receipt=planning_inputs.public_selection_receipt)


@historical_verification_operation
def load_retained_context(record: Mapping[str, Any], *, roots: Mapping[str, Path], library: Any) -> QualifiedRetainedAuthoringContext:
    """Cold qualification uses the exact declared terminal parent, not a matching page."""
    import tempfile

    from pipeline.research.archive_read_context import verification_scratch_root
    from pipeline.research.guide_correction_inputs import _Root, load_parent_inputs
    if record.get("schema_version") != "retained_authoring_context.v1":
        raise ValueError("Unsupported retained authoring context")
    parent = GuideArtifactBinding.model_validate_json(canonical_bytes(record["parent_manifest"]))
    authoring = GuideArtifactBinding.model_validate_json(canonical_bytes(record["current_authoring"]))
    actual = _Root(parent.root_id, roots[parent.root_id])
    if actual.manifest_binding != parent:
        raise ValueError("Retained authoring parent manifest changed")
    inventory = verify_artifact_binding(authoring, roots).value
    key = retained_verification_key(record, roots=roots, library=library, parent=actual)
    cached = retained_verification_get(key)
    if cached is not None:
        context = retained_authoring_context(cached.current, library=library)
        context.validate()
        if context.record() != dict(record):
            raise ValueError("Retained authoring context changed its actual current/origin proof")
        return context
    with retained_verification_build(key), historical_read_closure(enabled=key is not None) as closure:
        # Include the initial routing, manifest inventory and authoring binding
        # in this entry's closure, not just reads in the recursively loaded graph.
        actual = _Root(parent.root_id, roots[parent.root_id])
        if actual.manifest_binding != parent:
            raise ValueError("Retained authoring parent manifest changed")
        inventory = verify_artifact_binding(authoring, roots).value
        scratch = Path(tempfile.mkdtemp(prefix="lorebook-retained-", dir=verification_scratch_root()))
        # These ordinary imported proof objects remain valid after the private
        # memo is discarded. Their scratch paths are never current run state.
        loaded = load_parent_inputs(actual.path, inventory["page_id"], seed_root=scratch / "inputs", lineage_roots=roots)
        context = retained_authoring_context(loaded.protected_authoring, library=loaded.protected_authoring.owner_inputs.library)
        if context.record() != dict(record):
            raise ValueError("Retained authoring context changed its actual current/origin proof")
        result = retained_authoring_context(context.current, library=library)
        result.validate()
        retain_verified_context(key, context, closure)
        return result


def composition_retained_options(packet: Mapping[str, Any], *, roots: Mapping[str, Path], library: Any) -> dict[str, Any]:
    """The same qualified context reaches both ordinary and Web assembly."""
    from pipeline.research.guide_correction_contracts import parse_correction_request_json
    marker = packet.get("retained_authoring_context")
    if marker is None:
        return {}
    context = load_retained_context(marker, roots=roots, library=library)
    revision = packet.get("prose_revision", {})
    request = parse_correction_request_json(canonical_bytes(verify_artifact_binding(
        GuideArtifactBinding.model_validate_json(canonical_bytes(revision["request"])), roots).value))
    return {"retained_context": context, "prose_request": request}

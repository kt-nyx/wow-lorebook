"""Rejudge explicitly bound source coverage without changing accepted entry facts.

A new source-owner judgment is appended to its old producer. The selector's
choices are retained verbatim; only the existing host finalizer is rerun against
the effective inventory. Native selector output is never attributed to new inputs.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from pipeline.research.guide_correction_contracts import (
    GuideArtifactBinding,
    parse_correction_request_json,
    verify_artifact_binding,
)
from pipeline.research.guide_delivery import phase_original_records, validate_original_records
from pipeline.research.guide_entries import (
    ENTRY_SOURCE_COVERAGE_INSTRUCTION,
    EntrySourcePayload,
    GuideEntries,
    apply_entry_source_coverage,
    entry_source_coverage_context,
    entry_source_coverage_evidence,
    entry_source_coverage_model_view,
    finalize_selection,
    selection_map_proof_context,
)
from pipeline.research.guide_owner_inputs import (
    VerifiedGuideOwnerInputs,
    owner_state,
    producer_created_at,
    verify_native_producer,
)
from pipeline.research.guide_research import select_guide_sources
from pipeline.research.runtime import canonical_bytes, digest

RECEIPT = "source_coverage_return"


@dataclass(frozen=True)
class SourceCoverageReturnResult:
    entries: GuideEntries
    selection: Any
    receipt: dict[str, Any]
    ready: bool


def _phase(reference, roots, native_origins=None, *, terminal=None, subject_id=None):
    from pipeline.research.guide_correction_inputs import _completed_phase, _Root

    root = _Root(reference.root_id, roots[reference.root_id])
    if root.read(reference.path, manifested=True)[1] != reference:
        raise ValueError("Source coverage return producer binding changed")
    origin_id = (native_origins or {}).get(reference.root_id, reference.root_id)
    origin = _Root(origin_id, roots[origin_id]) if origin_id != reference.root_id else root
    phase = _completed_phase(root, reference.path, origin=origin if origin is not root else None)
    verify_native_producer(origin, phase)
    if subject_id is not None:
        operation = phase.artifact["header"]["model_operation_id"]
        native_request = origin.read("model-operations/" + operation + "/codex-request.json")[0]
        if (phase.artifact["header"]["subject_id"] != subject_id
                or phase.packet.get("subject", {}).get("id") != subject_id
                or native_request.get("role") != subject_id + "-research"
                or native_request.get("run_id") != origin.manifest["frozen"]["run_id"]):
            raise ValueError("Source coverage return changed its native role or subject")
    if terminal is not None:
        from pipeline.research.guide_owner_inputs import authenticated_native_action

        action, _ = authenticated_native_action(origin, phase.artifact["header"]["model_operation_id"], phase.artifact["history"])
        if action.get("name") != terminal:
            raise ValueError("Source coverage return used another native terminal")
    return phase


def validate_source_coverage_return_scope(owner, scope, *, sources, map_catalog=None):
    """Reproduce the exact admitted row, old producers, selector and map originals."""
    if not isinstance(owner, VerifiedGuideOwnerInputs):
        raise ValueError("Source coverage return requires qualified owner inputs")
    owner.validate()
    provenance = owner.provenance
    inventory = owner.entries.candidate_inventory
    if (provenance is None or inventory is None or owner.selection is None or owner.selection_proposal is None
            or scope.entries != provenance.producers.entries
            or scope.selection != provenance.producers.selection
            or scope.selection_proposal != provenance.producers.selection_proposal
            or scope.prior_inventory_sha256 != digest(inventory.model_dump(mode="json"))
            or scope.source_questions_sha256 != digest([q.model_dump(mode="json") for q in owner.entries.source_questions])):
        raise ValueError("Source coverage return changed its exact owner, inventory or selector")
    keys = set(scope.coverage_revisions)
    if not keys or set(scope.source_producers) != keys:
        raise ValueError("Source coverage return needs exact row revisions and native producers")
    rows = {row.proposal.key: row.proposal for row in inventory.coverage}
    frames = []
    origins = provenance.native_origins
    for key in keys:
        row = rows.get(key)
        if row is None or not row.required or row.status != "gap" or digest(row.model_dump(mode="json")) != scope.coverage_revisions[key]:
            raise ValueError("Source coverage return row is absent, stale or no longer a required gap: " + key)
        ref = scope.source_producers[key]
        if ref not in owner.producer_bindings or ref.path not in owner.entries.phase_paths:
            raise ValueError("Source coverage return lacks its prior qualified native producer: " + key)
        phase = _phase(ref, owner.artifact_roots, origins, subject_id=owner.basis.metadata.id)
        old_rows = phase.artifact["payload"].get("coverage", [])
        if [value for value in old_rows if value.get("key") == key] != [row.model_dump(mode="json")]:
            raise ValueError("Source coverage return does not bind the actual old native gap: " + key)
        latest = []
        for declared in owner.producer_bindings:
            if declared.path not in owner.entries.phase_paths:
                continue
            value = verify_artifact_binding(declared, owner.artifact_roots).value
            if any(value.get("key") == key for value in value.get("payload", {}).get("coverage", [])):
                candidate = _phase(declared, owner.artifact_roots, origins, subject_id=owner.basis.metadata.id)
                latest.append((producer_created_at(candidate), declared))
        if not latest or max(latest, key=lambda value: value[0])[1] != ref:
            raise ValueError("Source coverage return borrowed a stale native gap producer: " + key)
        frames.append(phase.packet.get("representation_refs"))
    if not frames[0] or any(frame != frames[0] for frame in frames):
        raise ValueError("Source coverage return changed its prior representation frame")
    questions = {q.key: q for q in owner.selection_proposal.questions}
    if any(key not in questions or digest(questions[key].model_dump(mode="json")) != value
            for key, value in scope.selector_question_revisions.items()):
        raise ValueError("Source coverage return changed a bound selector question")
    maps = selection_map_proof_context(owner.entries, sources=sources, map_catalog=map_catalog)
    if digest(maps) != scope.qualified_map_proof_sha256:
        raise ValueError("Source coverage return lacks its exact authenticated map originals")
    context = entry_source_coverage_context(owner.basis, owner.entries,
        depiction_key=inventory.depiction_key, representation_refs=frames[0],
        reconcile_editorial=False, coverage_keys=keys)
    return {**context, "qualified_map_proof": maps,
        "source_coverage_return_scope": scope.model_dump(mode="json"),
        "retained_selector": {"proposal": owner.selection_proposal.model_dump(mode="json"),
            "finalized": owner.selection.model_dump(mode="json"),
            "note": "These exact prior choices and question judgments are retained. This source return cannot edit them."}}


def _authority(owner, scope, reference, roots):
    value = verify_artifact_binding(reference, roots).value
    request = parse_correction_request_json(canonical_bytes(value))
    if (getattr(request, "schema_version", None) != "guide_correction_request.v8"
            or request.kind != "source_coverage_return" or request.owner != "entries"
            or request.work_scope != scope or request.page_id != owner.basis.metadata.id
            or not any(scope.entries == ref for row in request.inputs if row.role == "entries" for ref in row.artifacts)):
        raise ValueError("Source coverage return lacks its exact admitted V8 request")
    from pipeline.research.guide_correction_inputs import _Root

    root = _Root(reference.root_id, roots[reference.root_id])
    if (root.manifest["frozen"].get("run_id") != request.execution.child_run_id
            or root.manifest["frozen"].get("guide_correction_lineage", {}).get("request_sha256") != digest(request.model_dump(mode="json"))):
        raise ValueError("Source coverage return request differs from its actual transaction")
    return request


def _derive(owner, scope, payload, delivered, *, phase_ref, authority_binding, child_guides, representation_refs, native_authority=None):
    inventory = apply_entry_source_coverage(owner.basis, owner.entries, payload,
        library=owner.library, delivered_evidence_ids=delivered,
        depiction_key=owner.entries.candidate_inventory.depiction_key,
        representation_refs=representation_refs, coverage_keys=scope.coverage_revisions)
    after = replace(owner.entries, candidate_inventory=inventory)
    selected = finalize_selection(owner.selection_proposal, basis=owner.basis, entries=after,
        library=owner.library, child_guides=child_guides)
    old_choices, new_choices = owner.selection.model_dump(mode="json"), selected.model_dump(mode="json")
    for value in (old_choices, new_choices):
        value.pop("inventory_complete", None)
        value.pop("inventory_gaps", None)
    if old_choices != new_choices:
        raise ValueError("Source coverage return changed retained selector choices or questions")
    receipt = {"schema_version": "source_coverage_return.v1", "scope": scope.model_dump(mode="json"),
        "authority": authority_binding.model_dump(mode="json"),
        "native_authority": (native_authority or authority_binding).model_dump(mode="json"),
        "source_phase": phase_ref.model_dump(mode="json"),
        "previous": deepcopy(owner.entries.source_packet.get(RECEIPT)),
        "source_successor": {"predecessor_entries": scope.entries.model_dump(mode="json"),
            "prior_inventory_sha256": scope.prior_inventory_sha256,
            "effective_inventory_sha256": digest(inventory.model_dump(mode="json"))},
        "selector_derivation": {"method": "finalize_selection", "selection_proposal": scope.selection_proposal.model_dump(mode="json"),
            "prior_selection": scope.selection.model_dump(mode="json"),
            "prior_selection_sha256": digest(owner.selection.model_dump(mode="json")),
            "effective_selection_sha256": digest(selected.model_dump(mode="json"))}}
    after = replace(after, source_packet={**after.source_packet, RECEIPT: receipt},
        phase_paths=(*after.phase_paths, phase_ref.path))
    return SourceCoverageReturnResult(after, selected, receipt, selected.inventory_complete)


def _project_inventory_view(packet):
    """Keep every inventory decision and proof handle; omit repeated citation wrappers."""
    from pipeline.research.guide_role_views import POLICY, decision_view

    full = packet["prior_candidate_inventory"]
    view = decision_view(full, kind="inventory")
    return {**packet, "prior_candidate_inventory": view,
        "source_coverage_inventory_view": {"policy": POLICY, "kind": "inventory",
            "full_sha256": digest(full), "view_sha256": digest(view)}}


def _model_view(owner, context):
    from pipeline.research.guide_question_dependencies import accepted_roster_question_assessments

    return _project_inventory_view(entry_source_coverage_model_view(context,
        accepted_question_assessments=accepted_roster_question_assessments(owner)))


def run_source_coverage_return(run, owner, scope, *, authority_binding,
        child_guides: Sequence[Any] = (), phase_name="guide-source-coverage-return", map_catalog=None,
        retained_source: VerifiedAcceptedSourceReturn | None = None):
    """Append one bounded source judgment; a genuine retained gap remains accepted but unready."""
    from pipeline.research.guide_owner_inputs import owner_producer_binding

    context = validate_source_coverage_return_scope(owner, scope, sources=run.sources, map_catalog=map_catalog)
    roots = {**owner.artifact_roots, authority_binding.root_id: run.directory}
    request = _authority(owner, scope, authority_binding, roots)
    if retained_source is not None:
        retained_source.validate(request, scope)
        validate_original_records(owner.library, retained_source.originals)
        return _derive(owner, scope, retained_source.payload, retained_source.originals,
            phase_ref=retained_source.source_phase, authority_binding=authority_binding,
            native_authority=retained_source.native_authority, child_guides=child_guides,
            representation_refs=context["representation_refs"])
    view = _model_view(owner, context)
    packet = {**view, "source_coverage_return_authority": authority_binding.model_dump(mode="json"),
        **select_guide_sources(run.library, offered_evidence_ids=owner.authorized_original_ids,
            required_evidence_ids=entry_source_coverage_evidence(context),
            max_chars=run.config.editorial_input_target, max_records=1024)}
    frame = context["representation_refs"]
    phase = run.phase(owner.basis.metadata.id, phase_name, owner.basis.metadata.id + "-research", EntrySourcePayload,
        ENTRY_SOURCE_COVERAGE_INSTRUCTION + "\nOnly the explicitly bound required_coverage rows are reconsidered. The qualified_map_proof contains actual retained provider/catalog originals, not invented wiki evidence handles. Keep a genuine gap when proof is insufficient. Current selector judgments do not themselves settle source coverage.",
        packet, terminal="submit_entry_sources", max_turns=min(2, run.config.targeted_research_turns), source_tools=False,
        semantic_validator=lambda value, ids: apply_entry_source_coverage(owner.basis, owner.entries, value,
            library=run.library, delivered_evidence_ids=ids, depiction_key=owner.entries.candidate_inventory.depiction_key,
            representation_refs=frame, coverage_keys=scope.coverage_revisions))
    ref = owner_producer_binding(run, phase.artifact_path)
    delivered = phase_original_records(phase)
    validate_original_records(run.library, delivered)
    result = _derive(owner, scope, phase.payload, delivered, phase_ref=ref,
        authority_binding=authority_binding, child_guides=child_guides, representation_refs=context["representation_refs"])
    return result



def _qualify_native_source(owner, scope, native_authority, reference, *, roots,
        library, sources, native_origins=None, map_catalog=None):
    request = _authority(owner, scope, native_authority, roots)
    context = validate_source_coverage_return_scope(owner, scope, sources=sources, map_catalog=map_catalog)
    if reference.root_id != native_authority.root_id:
        raise ValueError("Source coverage return borrowed a foreign native phase")
    phase = _phase(reference, roots, native_origins, terminal="submit_entry_sources", subject_id=owner.basis.metadata.id)
    expected = _model_view(owner, context)
    expected["source_coverage_return_authority"] = native_authority.model_dump(mode="json")
    for key in ("qualified_question_assessments", "qualified_question_assessment_note"):
        if (key in phase.packet) != (key in expected) or phase.packet.get(key) != expected.get(key):
            raise ValueError("Source coverage return changed qualified question context")
    if any(phase.packet.get(key) != value for key, value in expected.items()):
        raise ValueError("Source coverage return changed its native current-owner context or map proof")
    for ref in [*scope.source_producers.values(), scope.selection_proposal]:
        if producer_created_at(_phase(ref, owner.artifact_roots, owner.provenance.native_origins)) >= producer_created_at(phase):
            raise ValueError("Source coverage return borrowed later source or selector proof")
    delivered = phase_original_records(phase)
    validate_original_records(library, delivered)
    validate_original_records(owner.library, delivered)
    if set(delivered) - owner.authorized_original_ids or entry_source_coverage_evidence(context) - set(delivered):
        raise ValueError("Source coverage return omitted required originals or borrowed foreign proof")
    payload = EntrySourcePayload.model_validate(phase.artifact["payload"])
    apply_entry_source_coverage(owner.basis, owner.entries, payload, library=owner.library,
        delivered_evidence_ids=delivered, depiction_key=owner.entries.candidate_inventory.depiction_key,
        representation_refs=context["representation_refs"], coverage_keys=scope.coverage_revisions)
    return request, payload, delivered, context


_ACCEPTED_SOURCE = object()


def _scope_content(scope):
    value = scope.model_dump(mode="json")
    for name in ("entries", "selection", "selection_proposal"):
        value[name] = {key: value[name][key] for key in ("raw_sha256", "canonical_payload_sha256")}
    value["source_producers"] = {key: {name: ref[name] for name in ("raw_sha256", "canonical_payload_sha256")}
        for key, ref in value["source_producers"].items()}
    return value


@dataclass(frozen=True)
class VerifiedAcceptedSourceReturn:
    """An actual native judgment; current completion permission is checked separately by the core."""
    owner: VerifiedGuideOwnerInputs
    old_request: Any
    native_authority: GuideArtifactBinding
    source_phase: GuideArtifactBinding
    payload: EntrySourcePayload
    originals: Mapping[str, dict[str, Any]]
    _capability: object
    _digest: str

    def snapshot(self):
        return digest({"owner": self.owner.snapshot_sha256, "request": self.old_request.model_dump(mode="json"),
            "authority": self.native_authority.model_dump(mode="json"), "phase": self.source_phase.model_dump(mode="json"),
            "payload": self.payload.model_dump(mode="json"), "originals": self.originals})

    def validate(self, current_request, scope):
        self.owner.validate()
        if (self._capability is not _ACCEPTED_SOURCE or self.snapshot() != self._digest
                or current_request.kind != "source_coverage_return" or current_request.work_scope != scope
                or _scope_content(current_request.work_scope) != _scope_content(self.old_request.work_scope)):
            raise ValueError("Accepted source return changed its native work or completion scope")


def qualify_accepted_source_return(prior_owner, old_request_binding, source_phase, *,
        roots, library, sources, native_origins=None, map_catalog=None):
    """Authenticate retained native bytes; this alone grants no technical completion attempt."""
    old = parse_correction_request_json(canonical_bytes(verify_artifact_binding(old_request_binding, roots).value))
    if getattr(old, "schema_version", None) != "guide_correction_request.v8" or old.kind != "source_coverage_return":
        raise ValueError("Accepted source return requires its actual old V8 source request")
    request, payload, originals, _ = _qualify_native_source(prior_owner, old.work_scope,
        old_request_binding, source_phase, roots=roots, library=library, sources=sources,
        native_origins=native_origins, map_catalog=map_catalog)
    value = VerifiedAcceptedSourceReturn(prior_owner, request, old_request_binding, source_phase,
        payload.model_copy(deep=True), deepcopy(originals), _ACCEPTED_SOURCE, "")
    return replace(value, _digest=value.snapshot())


def qualify_source_coverage_return(prior_owner, scope, *, current_entries, current_selection,
        receipt, roots: Mapping[str, Path], library, sources, authority_binding,
        native_origins=None, child_guides: Sequence[Any] = (), map_catalog=None,
        retained_source: VerifiedAcceptedSourceReturn | None = None):
    """Cold replay native authority and the current, explicitly authorized host completion."""
    if receipt.get("schema_version") != "source_coverage_return.v1" or receipt.get("scope") != scope.model_dump(mode="json"):
        raise ValueError("Unknown or changed source coverage return receipt")
    if receipt.get("authority") != authority_binding.model_dump(mode="json"):
        raise ValueError("Source coverage return changed its current request binding")
    request = _authority(prior_owner, scope, authority_binding, roots)
    context = validate_source_coverage_return_scope(prior_owner, scope, sources=sources, map_catalog=map_catalog)
    reference = GuideArtifactBinding.model_validate(receipt["source_phase"])
    if retained_source is None:
        if receipt.get("native_authority") != authority_binding.model_dump(mode="json"):
            raise ValueError("Foreign native authority requires the exact accepted-source transition")
        _, payload, delivered, _ = _qualify_native_source(prior_owner, scope, authority_binding, reference,
            roots=roots, library=library, sources=sources, native_origins=native_origins, map_catalog=map_catalog)
        native_authority = authority_binding
    else:
        retained_source.validate(request, scope)
        if reference != retained_source.source_phase or receipt.get("native_authority") != retained_source.native_authority.model_dump(mode="json"):
            raise ValueError("Accepted source completion changed its exact old native authority")
        payload, delivered, native_authority = retained_source.payload, retained_source.originals, retained_source.native_authority
        validate_original_records(prior_owner.library, delivered)
    result = _derive(prior_owner, scope, payload, delivered, phase_ref=reference,
        authority_binding=authority_binding, native_authority=native_authority, child_guides=child_guides,
        representation_refs=context["representation_refs"])
    if (result.receipt != receipt or owner_state(result.entries) != owner_state(current_entries)
            or result.selection != current_selection):
        raise ValueError("Source coverage successor or selector derivation changed outside the exact native return")
    return result

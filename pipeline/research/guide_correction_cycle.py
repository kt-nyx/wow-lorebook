"""One explicitly authorized development cycle, without reopening prior attempts.

The authority binds one new request to a reviewed change and terminal history.
It permits a fresh bounded window; it never grants source or publication proof.
Qualification reads files only. The ordinary correction claim owns all writes.
"""
from __future__ import annotations

import json
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import Field

from pipeline.research.archive_read_context import archive_identity_path
from pipeline.research.guide_correction_contracts import (
    SHA256,
    CorrectionContractProblem,
    CorrectionModel,
    GuideArtifactBinding,
    GuideCorrectionInputRole,
    GuideCorrectionRequest,
    GuideCorrectionRequestV3,
    Text,
    supports_decision_context,
    validate_targeted_authoring_approval,
    verify_artifact_binding,
)
from pipeline.research.runtime import digest

CYCLE_ID = "handoff-repair-20261124"
CYCLE_DIRECTORY = "development-cycle-20261124"

CONTINUATION_DIRECTORY = "authorized-continuation"
STANDING_CONTINUATION_DIRECTORY = "authorized-continuations"


class AuthorizedContinuationReview(CorrectionModel):
    """Independent review of the whole newly authorized request and allocation."""

    schema_version: Literal["authorized_continuation_review.v1"] = "authorized_continuation_review.v1"
    implementer_id: Text
    reviewer_id: Text
    disposition: Literal["accepted"]
    policy_raw_sha256: SHA256
    authorization_raw_sha256: SHA256
    new_request_sha256: SHA256
    owner_input_bundle_raw_sha256: SHA256
    reviewed_code_sha256: SHA256
    reason: Text


class AuthorizedContinuationAuthority(CorrectionModel):
    """One manual spending authorization, never evidence or a repeatable retry."""

    schema_version: Literal["authorized_continuation_authority.v1"] = "authorized_continuation_authority.v1"
    predecessor: Literal["original", "implementation_retest", "development_cycle", "development_cycle_retest"]
    policy: GuideArtifactBinding
    authorization: GuideArtifactBinding
    review: GuideArtifactBinding
    original_claim: GuideArtifactBinding
    original_request: GuideArtifactBinding
    predecessor_claim: GuideArtifactBinding
    predecessor_request: GuideArtifactBinding
    predecessor_execution_authority: GuideArtifactBinding | None = None
    terminal_manifest: GuideArtifactBinding
    terminal_runtime: GuideArtifactBinding
    terminal_report: GuideArtifactBinding
    terminal_successor: GuideArtifactBinding
    owner_input_bundle: GuideArtifactBinding
    native_artifacts: tuple[GuideArtifactBinding, ...]
    source_artifacts: tuple[GuideArtifactBinding, ...]
    accounting_sha256: SHA256
    new_request_sha256: SHA256
    max_calls: int = Field(gt=0)
    max_tokens: int = Field(gt=0)
    duration_seconds: int = Field(gt=0)


class AuthorizedContinuationReviewV2(AuthorizedContinuationReview):
    """Review the exact request and the complete previously charged history."""

    schema_version: Literal["authorized_continuation_review.v2"] = "authorized_continuation_review.v2"  # type: ignore[assignment]
    prior_history_sha256: SHA256
    max_attempts: int = Field(gt=0)


class AuthorizedContinuationAuthorityV2(AuthorizedContinuationAuthority):
    """Standing permission within the original scope and finite pooled limits."""

    schema_version: Literal["authorized_continuation_authority.v2"] = "authorized_continuation_authority.v2"  # type: ignore[assignment]
    prior_continuation_claims: tuple[GuideArtifactBinding, ...] = Field(min_length=1)
    prior_history_sha256: SHA256
    max_attempts: int = Field(gt=0)


class AuthorizedContinuationReviewV3(AuthorizedContinuationReviewV2):
    schema_version: Literal["authorized_continuation_review.v3"] = "authorized_continuation_review.v3"  # type: ignore[assignment]
    accepted_entry_checkpoint_raw_sha256: SHA256
    handoff_authorization_raw_sha256: SHA256


class AuthorizedContinuationAuthorityV3(AuthorizedContinuationAuthorityV2):
    """Advance completed entry work, separately from pooled spending history."""

    schema_version: Literal["authorized_continuation_authority.v3"] = "authorized_continuation_authority.v3"  # type: ignore[assignment]
    prior_continuation_claims: tuple[GuideArtifactBinding, ...] = Field(min_length=0)
    accepted_entry_checkpoint: GuideArtifactBinding
    handoff_authorization: GuideArtifactBinding


def parse_authorized_continuation_authority_json(value: str | bytes) -> AuthorizedContinuationAuthority:
    """Preserve strict historical v1 parsing and hashes."""
    schema = json.loads(value).get("schema_version")
    if schema == "authorized_continuation_authority.v3":
        return AuthorizedContinuationAuthorityV3.model_validate_json(value)
    if schema == "authorized_continuation_authority.v2":
        return AuthorizedContinuationAuthorityV2.model_validate_json(value)
    if schema == "authorized_continuation_authority.v1":
        return AuthorizedContinuationAuthority.model_validate_json(value)
    raise CorrectionContractProblem("authorized_continuation_authority_schema")


_ENTRY_CHECKPOINT_CAPABILITY = object()


@dataclass(frozen=True)
class QualifiedAcceptedEntryCheckpoint:
    """Issued only after common cold admission reproduces the actual owner."""

    state: GuideArtifactBinding
    parent_manifest: GuideArtifactBinding
    parent_request: GuideCorrectionRequest
    successor: GuideArtifactBinding
    owner_check: GuideArtifactBinding
    owner_inputs: Any
    source_bindings: Any
    artifact_roots: Mapping[str, Path]
    checks: Mapping[str, str]
    selection_predecessor_bindings: Mapping[str, GuideArtifactBinding]
    _capability: object = field(repr=False)
    _digest: str = field(repr=False)
    next_stage: Literal["selection", "writing", "review", "entry_scope"] = "selection"
    planning_inputs: Any = None
    review_inputs: Any = None
    scope_revisit: Any = None
    selection_reconciliation: Any = None
    public_selection_history: tuple[GuideArtifactBinding, ...] = ()
    prior_public_assignment_sha256: str | None = None

    def _snapshot(self) -> str:
        from pipeline.research.guide_owner_inputs import owner_state

        value = {"state": self.state.model_dump(mode="json"), "parent": self.parent_manifest.model_dump(mode="json"),
            "request": self.parent_request.model_dump(mode="json"), "successor": self.successor.model_dump(mode="json"),
            "owner_check": self.owner_check.model_dump(mode="json"), "entries": owner_state(self.owner_inputs.entries),
            "sources": self.source_bindings.model_dump(mode="json"), "checks": dict(self.checks),
            "predecessor": {key: binding.model_dump(mode="json") for key, binding in self.selection_predecessor_bindings.items()},
            "roots": {key: str(archive_identity_path(Path(path))) for key, path in self.artifact_roots.items()},
            "owner_snapshot": self.owner_inputs.snapshot_sha256, "next_stage": self.next_stage,
            "planning": self.planning_inputs._digest if self.planning_inputs is not None else None,
            "review": self.review_inputs._digest if self.review_inputs is not None else None,
            "scope_revisit": self.scope_revisit._digest if self.scope_revisit is not None else None}
        if self.selection_reconciliation is not None:
            value["selection_reconciliation"] = self.selection_reconciliation.model_dump(mode="json")
            value["public_selection_history"] = [row.model_dump(mode="json") for row in self.public_selection_history]
            value["prior_public_assignment_sha256"] = self.prior_public_assignment_sha256
        return digest(value)

    def validate(self) -> None:
        self.owner_inputs.validate()
        if self._capability is not _ENTRY_CHECKPOINT_CAPABILITY or self._snapshot() != self._digest:
            raise CorrectionContractProblem("accepted_entry_checkpoint_changed")
        for reference in (self.state, self.parent_manifest, self.successor, self.owner_check):
            verify_artifact_binding(reference, self.artifact_roots)
        if self.selection_reconciliation is not None:
            from pipeline.research.guide_selection_proposals import selector_question_scope

            reproduced = selector_question_scope(self.owner_inputs.selection_proposal, self.owner_inputs.entries)
            if self.next_stage != "selection" or reproduced != self.selection_reconciliation:
                raise CorrectionContractProblem("accepted_selection_question_scope_changed")
            for reference in (*self.selection_predecessor_bindings.values(), *self.public_selection_history):
                verify_artifact_binding(reference, self.artifact_roots)
        if self.next_stage == "entry_scope":
            if self.scope_revisit is None:
                raise CorrectionContractProblem("accepted_entry_scope_checkpoint_missing_recipe")
            self.scope_revisit.validate(owner_inputs=self.owner_inputs, request=self.parent_request)
        if self.next_stage in {"writing", "review"}:
            from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions

            plan = self.planning_inputs
            if plan is None or plan.owner_inputs.snapshot_sha256 != self.owner_inputs.snapshot_sha256:
                raise CorrectionContractProblem("accepted_writing_checkpoint_missing_plan")
            basis = authoring_basis_with_entry_dispositions(self.owner_inputs.basis,
                self.owner_inputs.selection_proposal.questions, library=self.owner_inputs.library,
                offered_evidence_ids=set(self.owner_inputs.authorized_original_ids),
                entries=self.owner_inputs.entries, selection=self.owner_inputs.selection)
            plan.validate(basis=basis, selection=self.owner_inputs.selection, depiction_key=self.parent_request.depiction_key,
                library=self.owner_inputs.library, required_account_keys=plan.required_account_keys,
                allowed_account_keys=plan.allowed_account_keys, mode=plan.plan.mode)
            if self.next_stage == "review":
                if self.review_inputs is None or self.review_inputs.owner_inputs.snapshot_sha256 != self.owner_inputs.snapshot_sha256:
                    raise CorrectionContractProblem("accepted_review_checkpoint_missing_manuscript")
                self.review_inputs.validate(basis=basis, selection=self.owner_inputs.selection,
                    depiction_key=self.parent_request.depiction_key, library=self.owner_inputs.library)


def qualify_accepted_entry_checkpoint(loaded: Any) -> QualifiedAcceptedEntryCheckpoint:
    """Authenticate the completed owner, not whole-guide completion or a JSON claim."""
    from pipeline.research.guide_correction_contracts import (
        GuideDecisionSuccessor,
        parse_correction_request_json,
    )
    from pipeline.research.guide_correction_inputs import _Root
    from pipeline.research.guide_owner_inputs import (
        VerifiedGuideOwnerInputs,
        owner_state,
        parse_owner_input_state,
        qualified_entry_scope_revisit,
    )
    from pipeline.research.runtime import canonical_bytes

    cap = getattr(loaded, "owner_inputs", None)
    if not isinstance(cap, VerifiedGuideOwnerInputs):
        raise CorrectionContractProblem("accepted_entry_checkpoint_requires_qualified_inputs")
    cap.validate()
    root = _Root(loaded.parent_manifest.root_id, loaded.parent_root)
    selected = root.manifest.get("guide_owner_input_states", {}).get(loaded.page_id)
    if not isinstance(selected, str):
        raise CorrectionContractProblem("accepted_entry_checkpoint_missing")
    value, state_ref = root.read(selected, manifested=True)
    state = parse_owner_input_state(value)
    request = parse_correction_request_json(canonical_bytes(root.read("correction/request.json", manifested=True)[0]))
    successor_value, successor_ref = root.read("correction/successor.json", manifested=True)
    successor = GuideDecisionSuccessor.model_validate_json(canonical_bytes(successor_value))
    if cap.selection is not None:
        return _qualify_accepted_writing_checkpoint(loaded, root, state, state_ref, request, successor, successor_ref)
    checks: dict[str, str] = {row.check: row.status for row in successor.checks}
    if (request.owner != "entries" or successor.owner != "entries" or successor.kind != request.kind
            or successor.owner_decision != "accepted" or successor.selected_result != "successor"
            or checks.get("owner_validation") != "passed" or checks.get("source_qualification") != "passed"
            or checks.get("map_qualification") not in {"passed", "failed"}
            or checks.get("selection_finalization") not in {"stopped", "failed", "missing"}
            or cap.selection is not None or state.selection is not None
            or successor.request_sha256 != digest(request.model_dump(mode="json"))
            or successor.child_run_id != loaded.parent_run_id or request.execution.child_run_id != loaded.parent_run_id
            or request.page_id != loaded.page_id or successor.page_id != loaded.page_id
            or request.depiction_key != loaded.depiction_key or cap.basis.metadata.id != loaded.page_id
            or loaded.source_bindings.reader_view_sha256 != cap.library.view_digest
            or state.frozen_digest != root.manifest["frozen_digest"]
            or state.page_id != loaded.page_id or state.depiction_key != loaded.depiction_key
            or owner_state(state.entries) != owner_state(cap.entries) or owner_state(loaded.entries) != owner_state(cap.entries)):
        raise CorrectionContractProblem("accepted_entry_checkpoint_not_completed")
    # The original request may bind both the whole owning entries artifact and
    # a normalized copy inside its input seed. Resolve that old request in its
    # manifested namespace, before the current import replaces seed aliases.
    historical_roots = {**loaded.artifact_roots,
        **{key: Path(path) for key, path in state.artifact_roots.items()}, root.root_id: root.path}
    predecessors = _accepted_selection_predecessors(request, historical_roots, library=cap.library)
    owner_ref = _verify_retained_entry_chain(root, request=request, entries=cap.entries, checks=checks,
        roots=historical_roots, basis=cap.basis, library=cap.library)
    revisit = qualified_entry_scope_revisit(loaded)
    roots = {**loaded.artifact_roots, root.root_id: root.path}
    payload = {"state": state_ref.model_dump(mode="json"), "parent": loaded.parent_manifest.model_dump(mode="json"),
        "request": request.model_dump(mode="json"), "successor": successor_ref.model_dump(mode="json"),
        "owner_check": owner_ref.model_dump(mode="json"), "entries": owner_state(cap.entries),
        "sources": loaded.source_bindings.model_dump(mode="json"), "checks": checks,
        "predecessor": {key: binding.model_dump(mode="json") for key, binding in predecessors.items()},
        "roots": {key: str(archive_identity_path(Path(path))) for key, path in roots.items()}}
    token = QualifiedAcceptedEntryCheckpoint(state_ref, loaded.parent_manifest, request, successor_ref, owner_ref,
        cap, loaded.source_bindings, roots, checks, predecessors, _ENTRY_CHECKPOINT_CAPABILITY, digest(payload),
        next_stage="entry_scope" if revisit is not None else "selection", scope_revisit=revisit)
    object.__setattr__(token, "_digest", token._snapshot())
    token.validate()
    return token


def _original_entry_mutation_input(request: GuideCorrectionRequest, *, roots: Mapping[str, Path],
        basis: Any, library: Any) -> Any:
    """Keep immutable mutation preconditions in their original saved namespace."""
    from pipeline.research.guide_authoring import GuideSelection
    from pipeline.research.guide_correction_entries import validate_entry_mutation_preconditions
    from pipeline.research.guide_owner_inputs import verify_original_entry_role
    from pipeline.research.runtime import canonical_bytes

    _, before = verify_original_entry_role(request, artifact_roots=roots, library=library)
    selection = None
    if request.kind == "roster_question_relevance":
        refs = [ref for role in request.inputs if role.role == "selection" for ref in role.artifacts]
        if len(refs) != 1:
            raise CorrectionContractProblem("accepted_entry_original_selection_ambiguous")
        selection = GuideSelection.model_validate_json(canonical_bytes(verify_artifact_binding(refs[0], roots).value))
    validate_entry_mutation_preconditions(request, basis=basis, entries=before, library=library, selection=selection)
    return before


def _generic_accepted_entry_receipt(root: Any, *, request: GuideCorrectionRequest, entries: Any,
        roots: Mapping[str, Path], basis: Any, library: Any) -> GuideArtifactBinding:
    """Use the service's actual completion record when an owner has no dedicated audit.

    The caller has already qualified the sealed current owner and native source
    recipes. This verifies their accepted transaction and original mutation scope;
    a generic passed flag alone is never an owner capability.
    """
    from pipeline.research.guide_correction_contracts import GuideDecisionSuccessor
    from pipeline.research.guide_correction_entries import entry_owner_records
    from pipeline.research.runtime import canonical_bytes

    successor = GuideDecisionSuccessor.model_validate_json(canonical_bytes(
        root.read("correction/successor.json", manifested=True)[0]))
    if (request.owner != "entries" or successor.owner != "entries" or successor.kind != request.kind
            or successor.owner_decision != "accepted" or successor.selected_result != "successor"
            or successor.request_sha256 != digest(request.model_dump(mode="json"))
            or successor.child_run_id != request.execution.child_run_id
            or successor.parent_run_id != request.parent_run_id
            or successor.correction_root_run_id != request.correction_root_run_id
            or successor.page_id != request.page_id or successor.preserved_records != request.preserved_records):
        raise CorrectionContractProblem("accepted_entry_generic_successor_changed")
    selected = None
    for name in ("owner_validation", "source_qualification", "map_qualification"):
        rows = [row for row in successor.checks if row.check == name]
        if len(rows) != 1 or rows[0].status not in ({"passed", "failed"} if name == "map_qualification" else {"passed"}):
            raise CorrectionContractProblem("accepted_entry_generic_check_missing")
        row = rows[0]
        ref = row.artifact
        if (ref is None or ref.json_member is not None or ref.path != f"correction/checks/{name}.json"
                or ref.root_id not in {"child", root.root_id}):
            raise CorrectionContractProblem("accepted_entry_generic_check_unbound")
        value, actual = root.read(ref.path, manifested=True)
        # Generic service checks are declared in their producing transaction's
        # local "child" namespace, which later imports intentionally rename.
        verify_artifact_binding(ref, {**roots, "child": root.path})
        if (ref.raw_sha256 != actual.raw_sha256 or ref.canonical_payload_sha256 != actual.canonical_payload_sha256
                or value.get("schema_version") != "guide_correction_check.v1"
                or value.get("request_sha256") != successor.request_sha256 or value.get("check") != name
                or value.get("status") != row.status or value.get("owning_result") != "accepted"):
            raise CorrectionContractProblem("accepted_entry_generic_check_changed")
        if name == "owner_validation":
            selected = actual
    before = _original_entry_mutation_input(request, roots=roots, basis=basis, library=library)
    include_coverage = request.kind == "entry_requalification"
    old = entry_owner_records(before, page_id=request.page_id, include_coverage=include_coverage)
    new = entry_owner_records(entries, page_id=request.page_id, include_coverage=include_coverage)
    changed = {key for key in old.keys() | new.keys() if old.get(key) != new.get(key)}
    expected = [{"target_key": key[0], "field_name": key[1], "before_sha256": old.get(key), "after_sha256": new.get(key)}
        for key in sorted(changed)]
    if (changed - {(row.target_key, row.field_name) for row in request.allowed_mutations}
            or expected != [row.model_dump(mode="json") for row in successor.changes]
            or any(key in old and (old[key] != row.canonical_sha256 or new.get(key) != old[key])
                for row in request.preserved_records for key in [(row.target_key, row.field_name)])):
        raise CorrectionContractProblem("accepted_entry_generic_owner_delta_changed")
    assert selected is not None
    return cast(GuideArtifactBinding, selected)


def _verify_retained_entry_chain(root: Any, *, request: GuideCorrectionRequest, entries: Any,
                                 checks: Mapping[str, str], roots: Mapping[str, Path], basis: Any, library: Any,
                                 seen: frozenset[str] = frozenset()) -> GuideArtifactBinding:
    """Follow manifested retained receipts to their actual accepted entry owner."""
    from pipeline.research.guide_correction_contracts import (
        GuideDecisionSuccessor,
        parse_correction_request_json,
    )
    from pipeline.research.guide_correction_inputs import _Root
    from pipeline.research.guide_owner_inputs import owner_state, parse_owner_input_state
    from pipeline.research.runtime import canonical_bytes

    native_path = f"editorial/{request.page_id}/correction-entry-owner-check.json"
    has_native = native_path in root.files or (root.path / native_path).exists()
    retained_path = "correction/retained-entry-owner.json"
    has_retained = retained_path in root.files or (root.path / retained_path).exists()
    if not has_native and not has_retained:
        return _generic_accepted_entry_receipt(root, request=request, entries=entries,
            roots=roots, basis=basis, library=library)
    receipt_path = native_path if has_native else retained_path
    value, reference = root.read(receipt_path, manifested=True)
    if reference.raw_sha256 in seen or len(seen) >= 16:
        raise CorrectionContractProblem("retained_entry_receipt_cycle")
    if value.get("request_sha256") != digest(request.model_dump(mode="json")):
        raise CorrectionContractProblem("retained_entry_request_changed")
    if receipt_path == native_path:
        successor = root.read("correction/successor.json", manifested=True)[0]
        if (value.get("schema_version") != "entry_correction_owner_check.v1"
                or value.get("changes") != successor["changes"]
                or value.get("full_quest_keys") != sorted(quest.key for quest in entries.quests)):
            raise CorrectionContractProblem("retained_entry_original_owner_changed")
        _original_entry_mutation_input(request, roots=roots, basis=basis, library=library)
        return cast(GuideArtifactBinding, reference)
    if (value.get("schema_version") != "retained_entry_owner.v1" or value.get("fresh_native_entry") is not False
            or value.get("entries_sha256") != digest(owner_state(entries))
            or any(value.get("checks", {}).get(key) != checks.get(key)
                for key in ("owner_validation", "source_qualification", "map_qualification"))):
        raise CorrectionContractProblem("retained_entry_receipt_changed")
    parent = _Root(request.parent_manifest.root_id, roots[request.parent_manifest.root_id])
    if parent.manifest_binding != request.parent_manifest:
        raise CorrectionContractProblem("retained_entry_parent_changed")
    selected_path = parent.manifest.get("guide_owner_input_states", {}).get(request.page_id)
    state_value, state_binding = parent.read(selected_path, manifested=True)
    state = parse_owner_input_state(state_value)
    old_request = parse_correction_request_json(canonical_bytes(parent.read("correction/request.json", manifested=True)[0]))
    old_value, old_successor_ref = parent.read("correction/successor.json", manifested=True)
    old_successor = GuideDecisionSuccessor.model_validate_json(canonical_bytes(old_value))
    old_checks: dict[str, str] = {row.check: row.status for row in old_successor.checks}
    if (value.get("accepted_checkpoint") != state_binding.model_dump(mode="json")
            or value.get("accepted_successor") != old_successor_ref.model_dump(mode="json")
            or state.frozen_digest != parent.manifest["frozen_digest"]
            or state.page_id != request.page_id or state.depiction_key != request.depiction_key
            or old_request.page_id != request.page_id or old_request.depiction_key != request.depiction_key
            or owner_state(state.entries) != owner_state(entries)
            or old_request.execution.child_run_id != request.parent_run_id
            or old_successor.request_sha256 != digest(old_request.model_dump(mode="json"))
            or old_successor.child_run_id != request.parent_run_id
            or old_successor.owner != "entries" or old_successor.owner_decision != "accepted"
            or old_successor.selected_result != "successor"
            or old_checks.get("owner_validation") != "passed" or old_checks.get("source_qualification") != "passed"
            or value.get("checks") != old_checks):
        raise CorrectionContractProblem("retained_entry_acceptance_changed")
    prior_reference = _verify_retained_entry_chain(parent, request=old_request, entries=entries,
        checks=old_checks, roots={**roots, **{key: Path(path) for key, path in state.artifact_roots.items()}},
        basis=basis, library=library, seen=seen | {reference.raw_sha256})
    if value.get("original_owner_check") != prior_reference.model_dump(mode="json"):
        raise CorrectionContractProblem("retained_entry_owner_binding_changed")
    return cast(GuideArtifactBinding, reference)


def _qualify_accepted_writing_checkpoint(loaded: Any, root: Any, state: Any, state_ref: GuideArtifactBinding,
                                        request: GuideCorrectionRequest, successor: Any,
                                        successor_ref: GuideArtifactBinding) -> QualifiedAcceptedEntryCheckpoint:
    from pipeline.research.guide_owner_inputs import (
        owner_state,
        qualified_loaded_planning_inputs,
        qualified_loaded_review_inputs,
    )

    cap = loaded.owner_inputs
    checks = {row.check: row.status for row in successor.checks}
    if (request.owner != "entries" or successor.owner != "entries" or successor.kind != request.kind
            or successor.owner_decision != "accepted" or successor.selected_result != "successor"
            or checks.get("owner_validation") != "passed" or checks.get("source_qualification") != "passed"
            or checks.get("selection_finalization") != "passed" or checks.get("map_qualification") not in {"passed", "failed"}
            or state.selection != loaded.selection or state.selection_proposal != loaded.selection_proposal
            or cap.selection != loaded.selection or cap.selection_proposal != loaded.selection_proposal
            or state.frozen_digest != root.manifest["frozen_digest"]
            or state.page_id != loaded.page_id or state.depiction_key != loaded.depiction_key
            or request.page_id != loaded.page_id or request.depiction_key != loaded.depiction_key
            or cap.basis.metadata.id != loaded.page_id or successor.page_id != loaded.page_id
            or successor.request_sha256 != digest(request.model_dump(mode="json"))
            or successor.child_run_id != loaded.parent_run_id or request.execution.child_run_id != loaded.parent_run_id
            or loaded.source_bindings.reader_view_sha256 != cap.library.view_digest
            or owner_state(state.entries) != owner_state(cap.entries) or owner_state(loaded.entries) != owner_state(cap.entries)):
        raise CorrectionContractProblem("accepted_writing_checkpoint_not_completed")
    historical_roots = {**loaded.artifact_roots,
        **{key: Path(path) for key, path in state.artifact_roots.items()}, root.root_id: root.path}
    owner_ref = _verify_retained_entry_chain(root, request=request, entries=cap.entries, checks=checks, roots=historical_roots,
        basis=cap.basis, library=cap.library)
    if cap.selection is not None and loaded.plan_proposal is None and loaded.prepared_plan is None and all(
            value is None for value in (loaded.raw_draft, loaded.bound_prose, loaded.prepared_draft)):
        from pipeline.research.guide_selection_proposals import selector_question_scope

        scope = selector_question_scope(cap.selection_proposal, cap.entries)
        if cap.selection.inventory_complete or scope is None:
            raise CorrectionContractProblem("accepted_selection_checkpoint_requires_owned_question_scope")
        if any(path.endswith(("/guide-public-selection-producers.json", "/guide-public-selection-accepted.json")) for path in root.files):
            raise CorrectionContractProblem("accepted_selection_checkpoint_cannot_discard_public_acceptance")
        public_history = ()
        assignment_hash = None
        relative = f"editorial/{loaded.page_id}/"
        if relative + "guide-public-selection.json" in root.files:
            from pipeline.research.guide_selection_resume import _public_revision_boundary

            final = relative + "guide-public-selection-revision-1-check.json" in root.files
            _public_revision_boundary(loaded, final_amendment=final)
            paths = [relative + "guide-public-selection" + suffix + tail
                for suffix in (("", "-revision-1") if final else ("",)) for tail in (".json", "-check.json")]
            public_history = tuple(root.read(path, manifested=True)[1] for path in paths)
            from pipeline.research.guide_public_selection_io import (
                public_selection_assignment_from_owner,
            )
            from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions

            public_basis = authoring_basis_with_entry_dispositions(cap.basis, cap.selection_proposal.questions,
                library=cap.library, offered_evidence_ids=set(cap.authorized_original_ids), entries=cap.entries, selection=cap.selection)
            assignment_hash = digest(public_selection_assignment_from_owner(cap, basis=public_basis,
                selection=cap.selection, library=cap.library).model_dump(mode="json"))
        producers = cap.provenance.producers
        predecessors = {"entries": producers.entries, "selection_proposal": producers.selection_proposal,
            "selection": producers.selection}
        if any(value is None for value in predecessors.values()):
            raise CorrectionContractProblem("accepted_selection_checkpoint_missing_predecessor")
        roots = {**loaded.artifact_roots, root.root_id: root.path}
        token = QualifiedAcceptedEntryCheckpoint(state_ref, loaded.parent_manifest, request, successor_ref, owner_ref,
            cap, loaded.source_bindings, roots, checks, predecessors, _ENTRY_CHECKPOINT_CAPABILITY, "",
            next_stage="selection", selection_reconciliation=scope, public_selection_history=public_history,
            prior_public_assignment_sha256=assignment_hash)
        object.__setattr__(token, "_digest", token._snapshot())
        token.validate()
        return token
    review = None
    pending_links = loaded.prepared_draft is not None and loaded.prepared_draft.status == "links_pending"
    if any(value is not None for value in (loaded.raw_draft, loaded.bound_prose, loaded.prepared_draft)) and not pending_links:
        if (any(value is None for value in (loaded.raw_draft, loaded.bound_prose, loaded.prepared_draft))
                or checks.get("draft_preservation") != "passed" or checks.get("link_compilation") != "passed"
                or checks.get("source_review") not in {"stopped", "failed", "missing"}
                or checks.get("distinct_view_reader_reviews") not in {"stopped", "failed", "missing"}):
            raise CorrectionContractProblem("accepted_review_checkpoint_not_completed")
        review = qualified_loaded_review_inputs(loaded)
    planning = review.planning_inputs if review is not None else qualified_loaded_planning_inputs(loaded)
    roots = {**loaded.artifact_roots, root.root_id: root.path}
    token = QualifiedAcceptedEntryCheckpoint(state_ref, loaded.parent_manifest, request, successor_ref, owner_ref,
        planning.owner_inputs, loaded.source_bindings, roots, checks, {}, _ENTRY_CHECKPOINT_CAPABILITY, "",
        next_stage="review" if review is not None else "writing", planning_inputs=planning, review_inputs=review)
    object.__setattr__(token, "_digest", token._snapshot())
    token.validate()
    return token


def _accepted_selection_predecessors(request: GuideCorrectionRequest,
        roots: Mapping[str, Path], *, library: Any) -> dict[str, GuideArtifactBinding]:
    """Choose the whole producer only after its normalized companions agree."""
    from pipeline.research.guide_owner_inputs import verify_original_entry_role

    roles: dict[str, GuideCorrectionInputRole] = {row.role: row for row in request.inputs}
    if any(name not in roles or not roles[name].artifacts for name in ("entries", "selection_proposal", "selection")):
        raise CorrectionContractProblem("accepted_entry_checkpoint_selection_predecessor_missing")
    entries = roles["entries"].artifacts
    owning = [reference for reference in entries if reference.json_member is None]
    if (len(owning) != 1 or any(reference.json_member != "entries" for reference in entries if reference != owning[0])
            or any(len(roles[name].artifacts) != 1 for name in ("selection_proposal", "selection"))):
        raise CorrectionContractProblem("accepted_entry_checkpoint_selection_predecessor_ambiguous")
    try:
        entry_reference, _ = verify_original_entry_role(request, artifact_roots=roots, library=library)
    except ValueError as error:
        raise CorrectionContractProblem("accepted_entry_checkpoint_selection_predecessor_conflict") from error
    return {"entries": entry_reference, **{name: roles[name].artifacts[0] for name in ("selection_proposal", "selection")}}


@dataclass(frozen=True)
class QualifiedAuthorizedContinuation:
    authority: AuthorizedContinuationAuthority
    artifact_roots: Mapping[str, Path]
    metadata: dict[str, Any]
    work_checkpoint: QualifiedAcceptedEntryCheckpoint | None = None


def bind_authorized_continuation_snapshot(snapshot: Any, qualified: QualifiedAuthorizedContinuation, *,
        request: GuideCorrectionRequest, now_unix: float) -> Any:
    """Bind the actual current parent to its authenticated occupied root identity."""
    from dataclasses import replace

    if not isinstance(qualified, QualifiedAuthorizedContinuation):
        raise CorrectionContractProblem("authorized_continuation_requires_qualified_authority")
    campaign = Path(qualified.artifact_roots["continuation-original-admission"]).parent.parent / (
        request.execution.campaign_id + ".json")
    checked = qualify_authorized_continuation(qualified.authority, request=request,
        campaign_path=campaign, roots=qualified.artifact_roots, now_unix=now_unix, work_checkpoint=qualified.work_checkpoint)
    if checked.metadata != qualified.metadata:
        raise CorrectionContractProblem("authorized_continuation_qualified_context_changed")
    if (snapshot.parent_run_id, snapshot.parent_manifest, snapshot.page_id, snapshot.sources, snapshot.decision_context) != (
            request.parent_run_id, request.parent_manifest, request.page_id, request.sources, getattr(request, "decision_context", None)):
        raise CorrectionContractProblem("authorized_continuation_current_snapshot_changed")
    return replace(snapshot, correction_root_run_id=request.correction_root_run_id, root_manifest=request.root_manifest)


def authorized_continuation_roots(authority_path: Path, campaign_path: Path,
        request: GuideCorrectionRequest, *, predecessor: str) -> dict[str, Path]:
    """Resolve only the four already supported predecessor slots."""
    from pipeline.research.guide_correction_runtime import _claim_directory

    original = _claim_directory(campaign_path, request)
    slots = {"original": original, "implementation_retest": original / "implementation-retest",
        "development_cycle": original / CYCLE_DIRECTORY,
        "development_cycle_retest": original / CYCLE_DIRECTORY / "implementation-retest"}
    if predecessor not in slots:
        raise CorrectionContractProblem("authorized_continuation_invalid_predecessor")
    selected = slots[predecessor]
    claim = json.loads((selected / "claim.json").read_bytes())
    return {"authorized-continuation": Path(authority_path).resolve().parent,
        "continuation-original-admission": original, "continuation-predecessor-admission": selected,
        "continuation-predecessor-attempt": Path(claim["binding"]["output_path"]).resolve()}


class DevelopmentCycleReview(CorrectionModel):
    """Independent scope/code review, explicitly distinct from release approval."""

    schema_version: Literal["development_cycle_review.v1"] = "development_cycle_review.v1"
    implementer_id: Text
    reviewer_id: Text
    disposition: Literal["accepted"]
    policy_raw_sha256: SHA256
    authorization_raw_sha256: SHA256
    new_request_sha256: SHA256
    previous_code_sha256: SHA256
    reviewed_code_sha256: SHA256
    reason: Text


class DevelopmentCycleAuthority(CorrectionModel):
    """One root/page member of the owner's fixed November 24 development cycle."""

    schema_version: Literal["development_cycle_authority.v1"] = "development_cycle_authority.v1"
    cycle_id: Literal["handoff-repair-20261124"] = "handoff-repair-20261124"
    predecessor: Literal["original", "implementation_retest"]
    policy: GuideArtifactBinding
    authorization: GuideArtifactBinding
    review: GuideArtifactBinding
    original_claim: GuideArtifactBinding
    original_request: GuideArtifactBinding
    predecessor_claim: GuideArtifactBinding
    predecessor_request: GuideArtifactBinding
    terminal_manifest: GuideArtifactBinding
    terminal_runtime: GuideArtifactBinding
    terminal_report: GuideArtifactBinding
    terminal_successor: GuideArtifactBinding
    accounting_sha256: SHA256
    new_request_sha256: SHA256
    retained_source_checkpoint: GuideArtifactBinding | None = None


@dataclass(frozen=True)
class QualifiedDevelopmentCycle:
    authority: DevelopmentCycleAuthority
    artifact_roots: Mapping[str, Path]
    metadata: dict[str, Any]


def development_cycle_roots(authority_path: Path, campaign_path: Path,
        request: GuideCorrectionRequest, *, predecessor: str) -> dict[str, Path]:
    """Select fixed admission/attempt roots, never arbitrary embedded paths."""
    from pipeline.research.guide_correction_runtime import _claim_directory

    original = _claim_directory(campaign_path, request)
    if predecessor not in {"original", "implementation_retest"}:
        raise CorrectionContractProblem("development_cycle_invalid_predecessor")
    selected = original if predecessor == "original" else original / "implementation-retest"
    old_claim = json.loads((original / "claim.json").read_bytes())
    prior_claim = json.loads((selected / "claim.json").read_bytes())
    return {"development-cycle": Path(authority_path).resolve().parent,
        "cycle-original-admission": original, "cycle-predecessor-admission": selected,
        "cycle-original-attempt": Path(old_claim["binding"]["output_path"]).resolve(),
        "cycle-predecessor-attempt": Path(prior_claim["binding"]["output_path"]).resolve()}


def development_cycle_accounting(campaign_path: Path, original_run_id: str,
        predecessor_run_id: str) -> dict[str, Any]:
    """Snapshot both historical charges, retaining even zero-operation attempts."""
    from pipeline.research.guide_correction_runtime import implementation_retest_accounting

    return {run_id: implementation_retest_accounting(campaign_path, run_id)
        for run_id in sorted({original_run_id, predecessor_run_id})}


def _scope(request: GuideCorrectionRequest) -> dict[str, Any]:
    """Only owning question versions/context may be rebased for this repair."""
    value = request.model_dump(mode="json")
    for name in ("schema_version", "execution", "decision_context", "question_revisions"):
        value.pop(name, None)
    value["preserved_records"] = [
        {**row, "canonical_sha256": "owner-question-rebase"}
        if row["field_name"] == "question_semantics" and row["target_key"] in request.question_revisions else row
        for row in value["preserved_records"]]
    return value


def continuation_history_accounting(campaign_path: Path, request: GuideCorrectionRequest, *,
        roots: Mapping[str, Path], claims: tuple[GuideArtifactBinding, ...],
        work_checkpoint: QualifiedAcceptedEntryCheckpoint | None = None) -> list[dict[str, Any]]:
    """Read the complete fixed-slot history; never alter a charge or old claim."""
    from hashlib import sha256

    from pipeline.research.guide_correction_contracts import parse_correction_request_json
    from pipeline.research.guide_correction_runtime import (
        _claim_directory,
        implementation_retest_accounting,
    )
    from pipeline.research.results import read_manifest

    def require(condition: bool, reason: str) -> None:
        if not condition:
            raise CorrectionContractProblem("authorized_continuation_" + reason)

    original = _claim_directory(campaign_path, request)
    current = original / STANDING_CONTINUATION_DIRECTORY / digest(request.model_dump(mode="json")) / "claim.json"
    found = {path.resolve() for path in (original / STANDING_CONTINUATION_DIRECTORY).glob("*/claim.json")}
    first = original / CONTINUATION_DIRECTORY / "claim.json"
    if first.is_file():
        found.add(first.resolve())
    else:
        # Only a real accepted checkpoint may start standing execution without
        # a historical fixed v1 continuation. V1/V2 keep their original rule.
        require(isinstance(work_checkpoint, QualifiedAcceptedEntryCheckpoint), "original_continuation_missing")
        assert work_checkpoint is not None
        work_checkpoint.validate()
        validate_checkpoint_advance_scope(work_checkpoint.parent_request, request, work_checkpoint)
    found.discard(current.resolve())  # Only the identical interrupted child may recover.
    selected = [(Path(roots[b.root_id]) / b.path).resolve() for b in claims]
    require(len(set(selected)) == len(selected) and set(selected) == found, "prior_claim_inventory_changed")
    result = []
    seen = set()
    for reference, claim_path in sorted(zip(claims, selected, strict=True), key=lambda row: str(row[1])):
        require(reference.json_member is None, "whole_artifact_required")
        claim = verify_artifact_binding(reference, roots).value
        prior = parse_correction_request_json((claim_path.parent / "request.json").read_bytes())
        binding = claim.get("binding", {})
        run_id = prior.execution.child_run_id
        require(claim.get("schema_version") == "guide_correction_claim.v1" and run_id not in seen
            and binding.get("request_sha256") == digest(prior.model_dump(mode="json"))
            and binding.get("campaign_path") == str(Path(campaign_path).resolve())
            and binding.get("child_run_id") == run_id
            and binding.get("root_manifest_raw_sha256") == request.root_manifest.raw_sha256
            and binding.get("page_id") == request.page_id
            and _claim_directory(campaign_path, prior) == original, "prior_claim_changed")
        seen.add(run_id)
        # Spending permission does not change the retained work parent, evidence,
        # editable questions, preserved entries/maps or independent scope finding.
        if work_checkpoint is None:
            require({k: v for k, v in prior.model_dump(mode="json").items() if k != "execution"}
                == {k: v for k, v in request.model_dump(mode="json").items() if k != "execution"}, "standing_scope_changed")
        else:
            validate_checkpoint_advance_scope(prior, request, work_checkpoint)
        child = Path(prior.execution.output_path).resolve()
        require(binding.get("output_path") == str(child)
            and binding.get("absolute_deadline_unix") == prior.execution.absolute_deadline_unix, "prior_execution_changed")
        manifest = read_manifest(child)
        frozen = manifest["frozen"]
        metadata = claim.get("authorized_continuation")
        saved_authority = parse_authorized_continuation_authority_json((claim_path.parent / "authority.json").read_bytes())
        require(isinstance(metadata, dict) and frozen.get("guide_authorized_continuation") == metadata
            and metadata.get("authority_sha256") == digest(saved_authority.model_dump(mode="json"))
            and saved_authority.new_request_sha256 == digest(prior.model_dump(mode="json"))
            and frozen.get("run_id") == run_id and frozen.get("configuration") == prior.execution.configuration
            and frozen.get("guide_correction_lineage", {}).get("claim_sha256") == digest(claim), "prior_frozen_changed")
        runtime = json.loads((child / "runtime-state.json").read_bytes())
        require(runtime.get("state") in {"incomplete", "preview_ready", "complete"}
            and runtime.get("configuration_hash") == manifest["frozen_digest"]
            and runtime.get("deadline") == prior.execution.absolute_deadline_unix
            and runtime.get("limits") == metadata.get("remaining_role_limits"), "prior_not_terminal")
        for name in ("guide-report.json", "correction/successor.json"):
            require(manifest["artifacts"].get(name) == sha256((child / name).read_bytes()).hexdigest(), "prior_terminal_changed")
        report = json.loads((child / "guide-report.json").read_bytes())
        successor = json.loads((child / "correction/successor.json").read_bytes())
        require(report.get("run_id") == run_id and report.get("frozen_digest") == manifest["frozen_digest"]
            and report.get("lineage") == frozen["guide_correction_lineage"]
            and successor.get("request_sha256") == digest(prior.model_dump(mode="json")), "prior_terminal_changed")
        accounting = implementation_retest_accounting(campaign_path, run_id)
        require(accounting.get("campaign_id") == request.execution.campaign_id
            and accounting.get("max_calls") == request.execution.campaign_max_calls
            and accounting.get("max_tokens") == request.execution.campaign_max_tokens
            and isinstance(accounting.get("run"), dict)
            and accounting["run"].get("status") in {"incomplete", "complete"}
            and accounting["run"].get("max_calls") == prior.execution.configuration["codex_run_max_calls"]
            and accounting["run"].get("max_tokens") == prior.execution.configuration["codex_run_max_tokens"]
            and not any(row.get("remaining", 0) for row in accounting["run"].get("protected_calls", {}).values()), "prior_accounting_changed")
        roles: dict[str, set[str]] = {}
        for operation in accounting["operations"].values():
            require(operation.get("status") == "completed", "uncertain_prior_operation")
            roles.setdefault(operation["role"], set()).add(operation["id"])
            folder = child / "model-operations" / operation["id"]
            native = json.loads((folder / "codex-request.json").read_bytes())
            receipt = json.loads((folder / "codex-response-receipt.json").read_bytes())
            dispatch = json.loads((folder / "codex-dispatch.json").read_bytes())
            require(digest(native) == operation["fingerprint"] == receipt.get("request_fingerprint") == dispatch.get("request_fingerprint")
                and receipt.get("returncode") == 0 and receipt.get("redacted") is False
                and (native.get("run_id"), native.get("operation_id"), native.get("role"))
                == (run_id, operation["id"], operation["role"]), "prior_native_changed")
        counted = runtime.get("counted_operations", {})
        require({role: set(ids) for role, ids in counted.items() if ids} == roles
            and all(len(ids) == len(set(ids)) and runtime.get("counters", {}).get(role, 0) == len(ids) for role, ids in counted.items())
            and not set(runtime.get("counters", {})) - counted.keys(), "prior_runtime_accounting_changed")

        def attempts(relative: str) -> int:
            path = child / relative
            return json.loads(path.read_bytes())["attempts"] if path.exists() else 0

        journals = list((child / "sources/results").glob("*.json"))
        for path in journals:
            value = json.loads(path.read_bytes())
            require(value.get("status") == "completed" and value.get("fingerprint") == digest(value["request"])
                and value.get("result_hash") == digest(value["result"]), "uncertain_prior_source")
        actions = attempts("sources/action-state.json")
        require(actions >= len(journals), "prior_source_count_regressed")
        files = [child / "run-manifest.json", child / "runtime-state.json", *journals,
            *(child / "sources" / name for name in ("action-state.json", "http-budget/state.json", "acquisitions/state.json")
                if (child / "sources" / name).exists())]
        result.append({"claim_path": str(claim_path), "claim_raw_sha256": reference.raw_sha256, "run_id": run_id,
            "accounting": accounting, "used_role_counts": runtime["counters"], "used_source_actions": actions,
            "used_source_attempts": max(attempts("sources/http-budget/state.json"), attempts("sources/acquisitions/state.json")),
            "remaining_caps": metadata["remaining_caps"], "remaining_role_limits": metadata["remaining_role_limits"],
            "artifacts": {str(path.relative_to(child)): sha256(path.read_bytes()).hexdigest() for path in files}})
    return result


def _standing_pool_anchor(history: list[dict[str, Any]], original: Path) -> dict[str, Any]:
    """Use an actual fixed-v1 claim or exactly one qualified v3 bootstrap."""
    fixed = [row for row in history if Path(row["claim_path"]) == original / CONTINUATION_DIRECTORY / "claim.json"]
    if len(fixed) == 1:
        return fixed[0]
    bootstraps = []
    for row in history:
        authority = parse_authorized_continuation_authority_json((Path(row["claim_path"]).parent / "authority.json").read_bytes())
        if (isinstance(authority, AuthorizedContinuationAuthorityV3) and not authority.prior_continuation_claims
                and authority.prior_history_sha256 == digest([])):
            bootstraps.append(row)
    if len(bootstraps) != 1:
        raise CorrectionContractProblem("authorized_continuation_standing_pool_anchor_missing_or_ambiguous")
    return bootstraps[0]


def validate_checkpoint_advance_scope(prior: GuideCorrectionRequest, request: GuideCorrectionRequest,
        checkpoint: QualifiedAcceptedEntryCheckpoint) -> None:
    """Rebase verified state bindings, never the original editorial authority."""
    from pipeline.research.guide_decision_context import entry_question_state

    checkpoint.validate()
    stable = ("correction_root_run_id", "page_id", "depiction_key", "owner", "kind",
        "affected_keys", "allowed_mutations", "required_checks")
    policy_addition = (supports_decision_context(prior) and not isinstance(prior, GuideCorrectionRequestV3)
                       and isinstance(request, GuideCorrectionRequestV3))
    if ((prior.schema_version != request.schema_version and not policy_addition)
            or any(getattr(prior, name) != getattr(request, name) for name in stable)
            or prior.root_manifest.raw_sha256 != request.root_manifest.raw_sha256):
        raise CorrectionContractProblem("authorized_continuation_standing_scope_changed")
    # Later strict variants add mutation authority (for example the original
    # roster or link-intent scope). Rebinding current inputs must not rebase it.
    authority_fields = (type(prior).model_fields.keys() | type(request).model_fields.keys()) - GuideCorrectionRequestV3.model_fields.keys()
    if any(getattr(prior, name, None) != getattr(request, name, None) for name in authority_fields):
        raise CorrectionContractProblem("authorized_continuation_typed_mutation_scope_changed")
    if isinstance(prior, GuideCorrectionRequestV3) and (
            not isinstance(request, GuideCorrectionRequestV3) or prior.authoring_policy != request.authoring_policy
            or prior.authoring_approval != request.authoring_approval):
        raise CorrectionContractProblem("authorized_continuation_authoring_policy_changed")
    # Only the explicit V3 request gains targeted permissions. Its approval is
    # verified at admission and its complete hash is independently reviewed.
    # A separately reviewed retry can change extraction mode without new rights.
    # Only the finding's input references may be rebound to the qualified current
    # owner. Its claim, intent, supported severity and actual proof stay exact.
    old_finding, new_finding = prior.justification.model_dump(mode="json"), request.justification.model_dump(mode="json")
    old_finding.pop("original_artifacts")
    new_finding.pop("original_artifacts")
    if old_finding != new_finding or any(getattr(prior.adjudication, name) != getattr(request.adjudication, name)
            for name in ("required_owner", "target_keys", "verdict")):
        raise CorrectionContractProblem("authorized_continuation_standing_intent_changed")
    preserved = {(row.target_key, row.field_name): row.canonical_sha256 for row in request.preserved_records}
    if any(preserved.get((row.target_key, row.field_name)) != row.canonical_sha256 for row in prior.preserved_records):
        raise CorrectionContractProblem("authorized_continuation_protected_fact_changed")
    # The checkpoint has already accepted and requalified the previous owner's
    # assessment updates. Every next owner starts from that exact current state;
    # naming a question never permits changing its starting version here.
    current_revisions = {question.key: digest(question.model_dump(mode="json")) for question in
        entry_question_state(checkpoint.owner_inputs.entries).effective_questions}
    if (set(prior.question_revisions) != set(request.question_revisions)
            or request.question_revisions != current_revisions):
        raise CorrectionContractProblem("authorized_continuation_protected_question_changed")
    if (request.parent_manifest != checkpoint.parent_manifest or request.parent_run_id != checkpoint.parent_request.execution.child_run_id
            or request.sources != checkpoint.source_bindings):
        raise CorrectionContractProblem("authorized_continuation_work_parent_changed")


def _targeted_diagnostic_manuscript(request: GuideCorrectionRequest,
        checkpoint: QualifiedAcceptedEntryCheckpoint | None, *, runtime: Mapping[str, Any],
        report: Mapping[str, Any]) -> bool:
    """Retain incomplete saved files without turning presence into a capability."""
    if (not isinstance(request, GuideCorrectionRequestV3)
            or not isinstance(checkpoint, QualifiedAcceptedEntryCheckpoint)
            or checkpoint.next_stage not in {"writing", "review"}
            or runtime.get("state") != "incomplete" or report.get("complete") is not False):
        return False
    checkpoint.validate()
    return (checkpoint.parent_manifest == request.parent_manifest
        and checkpoint.parent_request.execution.child_run_id == request.parent_run_id
        and checkpoint.parent_request.page_id == request.page_id
        and checkpoint.parent_request.depiction_key == request.depiction_key
        and checkpoint.source_bindings == request.sources)


def _historical_retest_owner(prior: GuideCorrectionRequest, frozen: Mapping[str, Any],
        roots: Mapping[str, Path], policy: Mapping[str, Any]) -> Any:
    """Requalify the real original owner in its bound default import namespace."""
    from hashlib import sha256

    from pipeline.research.guide_correction_inputs import load_parent_inputs

    verify_artifact_binding(prior.parent_manifest, roots)
    seed = archive_identity_path(Path(frozen["source_run"]))
    name = frozen["source_snapshots_name"]
    if (not seed.is_dir() or not isinstance(name, str) or Path(name).name != name
            or sha256((seed / name).read_bytes()).hexdigest() != frozen["source_snapshots_sha256"]
            or any(not (seed / item).is_file() for item in ("correction-import.json", "semantic-input-roles.json", "owner-input-bundle.json"))):
        raise CorrectionContractProblem("authorized_continuation_historical_owner_namespace_changed")
    loaded = load_parent_inputs(Path(roots[prior.parent_manifest.root_id]), prior.page_id, seed_root=seed)
    if loaded.owner_inputs.snapshot_sha256 != policy.get("accepted_owner_snapshot_sha256"):
        raise CorrectionContractProblem("authorized_continuation_historical_owner_namespace_changed")
    return loaded.owner_inputs


def qualify_authorized_continuation(authority: AuthorizedContinuationAuthority, *, request: GuideCorrectionRequest,
        campaign_path: Path, roots: Mapping[str, Path], now_unix: float | None = None,
        work_checkpoint: QualifiedAcceptedEntryCheckpoint | None = None) -> QualifiedAuthorizedContinuation:
    """Read-only exact admission; historical validation never renews an old window."""
    from pipeline.research.archive_read_context import require_live_archive_access

    require_live_archive_access()
    from pipeline.research.guide_correction_contracts import (
        parse_correction_request_json,
    )
    from pipeline.research.guide_correction_runtime import (
        ImplementationRetestAuthority,
        _claim_directory,
        implementation_retest_accounting,
        implementation_retest_roots,
        qualify_implementation_retest,
    )
    from pipeline.research.results import read_manifest
    from pipeline.research.runtime import canonical_bytes

    def require(condition: bool, reason: str) -> None:
        if not condition:
            raise CorrectionContractProblem("authorized_continuation_" + reason)

    authority = parse_authorized_continuation_authority_json(authority.model_dump_json())
    now = time.time() if now_unix is None else now_unix
    request_hash = digest(request.model_dump(mode="json"))
    require(supports_decision_context(request) and request.owner == "entries", "requires_v2_entry_owner")
    if isinstance(request, GuideCorrectionRequestV3):
        require(isinstance(authority, AuthorizedContinuationAuthorityV3)
            and isinstance(work_checkpoint, QualifiedAcceptedEntryCheckpoint), "targeted_requires_qualified_checkpoint")
        validate_targeted_authoring_approval(request, roots=roots)
    require(request_hash == authority.new_request_sha256, "request_changed")
    names = ("policy", "authorization", "review", "original_claim", "original_request", "predecessor_claim",
        "predecessor_request", "terminal_manifest", "terminal_runtime", "terminal_report", "terminal_successor", "owner_input_bundle")
    values = {name: verify_artifact_binding(getattr(authority, name), roots).value for name in names}
    for binding in (*authority.native_artifacts, *authority.source_artifacts):
        verify_artifact_binding(binding, roots)

    def path(binding: GuideArtifactBinding) -> Path:
        require(binding.json_member is None, "whole_artifact_required")
        return (Path(roots[binding.root_id]) / binding.path).resolve()

    old = parse_correction_request_json(canonical_bytes(values["original_request"]))
    prior = parse_correction_request_json(canonical_bytes(values["predecessor_request"]))
    original = _claim_directory(campaign_path, old)
    slots = {"original": original, "implementation_retest": original / "implementation-retest",
        "development_cycle": original / CYCLE_DIRECTORY,
        "development_cycle_retest": original / CYCLE_DIRECTORY / "implementation-retest"}
    selected = slots[authority.predecessor]
    require(_claim_directory(campaign_path, request) == original, "root_page_changed")
    # The original request's local alias (often "parent") may now name the
    # current parent. Bind immutable root bytes/identity, not that old alias.
    require((request.correction_root_run_id, request.root_manifest.raw_sha256,
        request.root_manifest.canonical_payload_sha256, request.root_manifest.json_member, request.page_id)
        == (old.correction_root_run_id, old.root_manifest.raw_sha256,
            old.root_manifest.canonical_payload_sha256, old.root_manifest.json_member, old.page_id), "root_page_changed")
    for prefix, directory, historical in (("original", original, old), ("predecessor", selected, prior)):
        require(path(getattr(authority, prefix + "_claim")) == directory / "claim.json"
            and path(getattr(authority, prefix + "_request")) == directory / "request.json", "admission_path_changed")
        claim = values[prefix + "_claim"]
        binding = claim.get("binding", {})
        require(claim.get("schema_version") == "guide_correction_claim.v1"
            and binding.get("request_sha256") == digest(historical.model_dump(mode="json"))
            and binding.get("campaign_path") == str(Path(campaign_path).resolve())
            and binding.get("output_path") == str(Path(historical.execution.output_path).resolve())
            and binding.get("child_run_id") == historical.execution.child_run_id, "claim_changed")
    require(request.execution.child_run_id not in {old.execution.child_run_id, prior.execution.child_run_id}, "same_child")
    child = Path(prior.execution.output_path).resolve()
    for name, relative in (("terminal_manifest", "run-manifest.json"), ("terminal_runtime", "runtime-state.json"),
            ("terminal_report", "guide-report.json"), ("terminal_successor", "correction/successor.json")):
        require(path(getattr(authority, name)) == child / relative, "terminal_path_changed")
    manifest = read_manifest(child)
    require(values["terminal_manifest"] == manifest, "manifest_changed")
    frozen = manifest["frozen"]
    require(frozen.get("run_id") == prior.execution.child_run_id
        and frozen.get("configuration") == prior.execution.configuration
        and frozen.get("guide_correction_lineage", {}).get("claim_sha256") == digest(values["predecessor_claim"]),
        "predecessor_execution_changed")
    if isinstance(authority, AuthorizedContinuationAuthorityV3):
        require(isinstance(work_checkpoint, QualifiedAcceptedEntryCheckpoint), "qualified_work_checkpoint_required")
        assert work_checkpoint is not None
        work_checkpoint.validate()
        require(verify_artifact_binding(authority.accepted_entry_checkpoint, roots).value
            == verify_artifact_binding(work_checkpoint.state, work_checkpoint.artifact_roots).value
            and authority.accepted_entry_checkpoint.raw_sha256 == work_checkpoint.state.raw_sha256,
            "work_checkpoint_changed")
        handoff = verify_artifact_binding(authority.handoff_authorization, roots).value
        if work_checkpoint.selection_reconciliation is not None:
            require(handoff.get("selector_question_reconciliation")
                == work_checkpoint.selection_reconciliation.model_dump(mode="json")
                and handoff.get("selection_predecessor") == {
                    key: value.model_dump(mode="json") for key, value in work_checkpoint.selection_predecessor_bindings.items()}
                and handoff.get("prior_public_history") == [row.model_dump(mode="json") for row in work_checkpoint.public_selection_history]
                and handoff.get("prior_public_assignment_sha256") == work_checkpoint.prior_public_assignment_sha256
                and handoff.get("max_public_pairs") == 1,
                "selection_handoff_scope_changed")
        validate_checkpoint_advance_scope(work_checkpoint.parent_request, request, work_checkpoint)
    else:
        require(work_checkpoint is None, "unexpected_work_checkpoint")
        require((request.parent_run_id, request.parent_manifest.raw_sha256)
            == (prior.execution.child_run_id, authority.terminal_manifest.raw_sha256), "current_parent_changed")
    for name in ("terminal_report", "terminal_successor"):
        require(manifest["artifacts"].get(path(getattr(authority, name)).relative_to(child).as_posix())
            == getattr(authority, name).raw_sha256, "terminal_not_manifested")
    runtime, report, successor = (values[name] for name in ("terminal_runtime", "terminal_report", "terminal_successor"))
    require(runtime.get("state") == "incomplete" and runtime.get("configuration_hash") == manifest["frozen_digest"]
        and runtime.get("deadline") == prior.execution.absolute_deadline_unix, "predecessor_not_terminal")
    require(report.get("complete") is False and report.get("run_id") == prior.execution.child_run_id
        and report.get("frozen_digest") == manifest["frozen_digest"]
        and report.get("lineage") == frozen["guide_correction_lineage"]
        and set(report.get("pages", {})) == {request.page_id}, "report_changed")
    require(successor.get("request_sha256") == digest(prior.model_dump(mode="json")), "successor_changed")
    diagnostic_manuscript = _targeted_diagnostic_manuscript(request, work_checkpoint, runtime=runtime, report=report)
    require(diagnostic_manuscript or (
        not any(report["pages"][request.page_id].get(key) for key in ("page", "prepared_draft"))
        and not any(name.endswith("/page.json") for name in manifest["artifacts"])), "predecessor_manuscript_exists")
    require(values["owner_input_bundle"].get("parent_manifest", {}).get("raw_sha256")
        == request.parent_manifest.raw_sha256, "owner_bundle_parent_changed")
    config = request.execution.configuration
    previous_config = prior.execution.configuration
    require((request.execution.campaign_id, request.execution.campaign_max_calls, request.execution.campaign_max_tokens)
        == (prior.execution.campaign_id, prior.execution.campaign_max_calls, prior.execution.campaign_max_tokens)
        == (old.execution.campaign_id, old.execution.campaign_max_calls, old.execution.campaign_max_tokens), "campaign_changed")
    old_profile, profile = prior.execution.profile.model_dump(mode="json"), request.execution.profile.model_dump(mode="json")
    require(all(profile[key] == value for key, value in old_profile.items()
        if key not in {"code_sha256", "prompts_sha256", "schemas_sha256"}), "execution_profile_changed")
    standing = isinstance(authority, AuthorizedContinuationAuthorityV2)
    review = (AuthorizedContinuationReviewV3.model_validate_json(canonical_bytes(values["review"]))
        if isinstance(authority, AuthorizedContinuationAuthorityV3) else
        AuthorizedContinuationReviewV2.model_validate_json(canonical_bytes(values["review"])) if standing else
        AuthorizedContinuationReview.model_validate_json(canonical_bytes(values["review"])))
    require(review.implementer_id != review.reviewer_id and review.policy_raw_sha256 == authority.policy.raw_sha256
        and review.authorization_raw_sha256 == authority.authorization.raw_sha256
        and review.new_request_sha256 == request_hash and review.owner_input_bundle_raw_sha256 == authority.owner_input_bundle.raw_sha256
        and review.reviewed_code_sha256 == profile["code_sha256"], "review_changed")
    require(0 < authority.duration_seconds <= previous_config["deadline_seconds"]
        and config["deadline_seconds"] == authority.duration_seconds
        and now < request.execution.absolute_deadline_unix <= now + authority.duration_seconds, "invalid_new_window")
    output = Path(request.execution.output_path).resolve()
    require(all(not output.is_relative_to(Path(root).resolve()) and not Path(root).resolve().is_relative_to(output)
        for root in roots.values()), "output_overlaps_retained_inputs")
    campaign = json.loads(Path(campaign_path).read_bytes())
    require(not campaign.get("blocked") and not any(row.get("status") in {"dispatched", "outcome_unknown"}
        for row in campaign["operations"].values()), "campaign_unresolved")
    accounting = implementation_retest_accounting(campaign_path, prior.execution.child_run_id)
    require(digest(accounting) == authority.accounting_sha256, "accounting_changed")
    require(accounting["campaign_id"] == request.execution.campaign_id
        and accounting["max_calls"] == request.execution.campaign_max_calls
        and accounting["max_tokens"] == request.execution.campaign_max_tokens
        and isinstance(accounting["run"], dict) and accounting["run"].get("status") == "incomplete"
        and accounting["run"].get("max_calls") == previous_config["codex_run_max_calls"]
        and accounting["run"].get("max_tokens") == previous_config["codex_run_max_tokens"]
        and not any(row.get("remaining", 0) for row in accounting["run"].get("protected_calls", {}).values()), "historical_accounting_changed")
    operations = accounting["operations"]
    require(all(row.get("status") in {"completed", "schema_rejected"} for row in operations.values()), "uncertain_native_operation")
    reconciliations = {}
    roles: dict[str, set[str]] = {}
    for row in operations.values():
        roles.setdefault(row["role"], set()).add(row["id"])
    counted = runtime.get("counted_operations", {})
    require({role: set(ids) for role, ids in counted.items() if ids} == roles
        and all(len(ids) == len(set(ids)) and runtime.get("counters", {}).get(role, 0) == len(ids) for role, ids in counted.items())
        and not set(runtime.get("counters", {})) - counted.keys(), "runtime_accounting_changed")
    files = {p.resolve() for p in (child / "model-operations").glob("*/*.json")}
    require({path(b) for b in authority.native_artifacts} == files
        and {p.name for p in (child / "model-operations").iterdir() if p.is_dir()}
        == {row["id"] for row in operations.values()}, "native_artifacts_incomplete")
    for row in operations.values():
        if row["status"] == "schema_rejected":
            from pipeline.research.codex_runtime import verify_schema_reconciliation

            reconciliations[row["id"]] = verify_schema_reconciliation(campaign, prior.execution.child_run_id, row["id"], child)
            continue
        folder = child / "model-operations" / row["id"]
        native = json.loads((folder / "codex-request.json").read_bytes())
        receipt = json.loads((folder / "codex-response-receipt.json").read_bytes())
        dispatch = json.loads((folder / "codex-dispatch.json").read_bytes())
        require(digest(native) == row["fingerprint"] == receipt.get("request_fingerprint") == dispatch.get("request_fingerprint")
            and receipt.get("returncode") == 0 and receipt.get("redacted") is False
            and (native.get("run_id"), native.get("operation_id"), native.get("role"))
            == (prior.execution.child_run_id, row["id"], row["role"]), "native_receipt_changed")
    source_files = {p.resolve() for p in (child / "sources/results").glob("*.json")}
    for relative in ("sources/action-state.json", "sources/http-budget/state.json", "sources/acquisitions/state.json"):
        if (child / relative).exists():
            source_files.add((child / relative).resolve())
    require({path(b) for b in authority.source_artifacts} == source_files, "source_artifacts_incomplete")
    journals = [json.loads(p.read_bytes()) for p in (child / "sources/results").glob("*.json")]
    require(all(j.get("status") == "completed" and j.get("fingerprint") == digest(j["request"])
        and j.get("result_hash") == digest(j["result"]) for j in journals), "uncertain_source_operation")

    def attempts(relative: str) -> int:
        return json.loads((child / relative).read_bytes())["attempts"] if (child / relative).exists() else 0

    actions = attempts("sources/action-state.json")
    source_attempts = max(attempts("sources/http-budget/state.json"), attempts("sources/acquisitions/state.json"))
    require(actions >= len(journals), "source_count_regressed")
    expected_roles = {prior.page_id + "-" + role: previous_config[field] for role, field in (
        ("research", "research_turns"), ("boundary", "boundary_turns"), ("writer", "writer_turns"),
        ("review", "review_turns"), ("revisits", "max_revisits"), ("direct-review", "review_turns"))}
    expected_roles[prior.page_id + "-direct-writer"] = 2
    inherited_owner = None
    if authority.predecessor in {"implementation_retest", "development_cycle_retest"}:
        require(authority.predecessor_execution_authority is not None, "predecessor_authority_required")
        bound = authority.predecessor_execution_authority
        assert bound is not None
        require(path(bound) == child / "correction/implementation-retest-authority.json"
            and manifest["artifacts"].get("correction/implementation-retest-authority.json") == bound.raw_sha256,
            "predecessor_authority_changed")
        previous_authority = ImplementationRetestAuthority.model_validate_json(canonical_bytes(verify_artifact_binding(bound, roots).value))
        # Historical validation has its own namespace. In particular, do not
        # pass this current parent's root as a retained input of its own old
        # execution or shadow its historical authorization with the new one.
        from pipeline.research.guide_correction_runtime import ImplementationRetestDiagnosis

        previous_refs = [previous_authority.policy, previous_authority.diagnosis, previous_authority.original_claim,
            previous_authority.original_request, previous_authority.terminal_manifest, previous_authority.terminal_runtime,
            previous_authority.terminal_successor, previous_authority.terminal_report, previous_authority.terminal_failure,
            *previous_authority.source_artifacts, *previous_authority.native_artifacts]
        inherited_roots = {key: Path(value) for key, value in roots.items()
            if key in {reference.root_id for reference in previous_refs}}
        inherited_roots.update(implementation_retest_roots(Path(roots["implementation-retest"]) / "authority.json",
            campaign_path, prior, authority=previous_authority))
        diagnosis = ImplementationRetestDiagnosis.model_validate_json(canonical_bytes(
            verify_artifact_binding(previous_authority.diagnosis, inherited_roots).value))
        for reference in diagnosis.review_artifacts:
            if reference.root_id not in inherited_roots:
                inherited_roots[reference.root_id] = Path(roots[reference.root_id])
        policy = verify_artifact_binding(previous_authority.policy, inherited_roots).value
        if isinstance(policy, dict) and policy.get("schema_version") in {
                "original_owner_map_retest_policy.v1", "original_owner_story_retest_policy.v2", "original_owner_technical_retest_policy.v3"}:
            inherited_owner = _historical_retest_owner(prior, frozen, roots, policy)
        inherited = qualify_implementation_retest(previous_authority, request=prior, campaign_path=campaign_path,
            roots=inherited_roots, now_unix=prior.execution.absolute_deadline_unix - 0.001, original_owner=inherited_owner)
        require(inherited.metadata == frozen.get("guide_implementation_retest")
            == values["predecessor_claim"].get("implementation_retest"), "inherited_accounting_changed")
        expected_roles = inherited.remaining_role_limits
    else:
        require(authority.predecessor_execution_authority is None, "unexpected_predecessor_authority")
    shared_pool = values["predecessor_claim"].get("shared_original_allocation")
    if shared_pool is not None:
        # Ordinary entry returns already inherit a reduced original allocation.
        # Read that exact admitted recipe, rather than renewing config limits.
        require(isinstance(authority, AuthorizedContinuationAuthorityV3)
            and isinstance(work_checkpoint, QualifiedAcceptedEntryCheckpoint)
            and authority.predecessor == "original"
            and shared_pool == frozen.get("guide_shared_original_allocation"), "shared_allocation_changed")
        allocation_path = "correction/shared-original-allocation.json"
        allocation_ref = GuideArtifactBinding(root_id=authority.terminal_manifest.root_id, path=allocation_path,
            raw_sha256=manifest["artifacts"][allocation_path], canonical_payload_sha256=digest(shared_pool))
        require(verify_artifact_binding(allocation_ref, roots).value == shared_pool, "shared_allocation_changed")
        saved_roles = shared_pool.get("remaining_role_limits", {})
        require(set(saved_roles) == set(expected_roles) and all(type(value) is int and 0 <= value <= expected_roles[role]
            for role, value in saved_roles.items()), "role_allocation_changed")
        expected_roles = saved_roles
    require(runtime.get("limits") == expected_roles, "role_allocation_changed")
    remaining_roles = {role: cap - runtime.get("counters", {}).get(role, 0) for role, cap in expected_roles.items()}
    require(all(value >= 0 for value in remaining_roles.values()), "role_count_exceeded")
    caps = {"codex_run_max_calls": previous_config["codex_run_max_calls"] - accounting["used_calls"],
        "codex_run_max_tokens": previous_config["codex_run_max_tokens"] - accounting["used_tokens"],
        "source_max_actions": previous_config["source_max_actions"] - actions,
        "source_max_attempts": previous_config["source_max_attempts"] - source_attempts}
    history = []
    if isinstance(authority, AuthorizedContinuationAuthorityV2):
        require(isinstance(review, AuthorizedContinuationReviewV2)
            and review.prior_history_sha256 == authority.prior_history_sha256
            and review.max_attempts == authority.max_attempts, "standing_review_changed")
        history = continuation_history_accounting(campaign_path, request, roots=roots, claims=authority.prior_continuation_claims,
            work_checkpoint=work_checkpoint)
        require(digest(history) == authority.prior_history_sha256, "prior_history_changed")
        require(len(history) < authority.max_attempts <= caps["codex_run_max_calls"], "standing_attempt_limit")
        if isinstance(authority, AuthorizedContinuationAuthorityV3):
            assert work_checkpoint is not None
            require(isinstance(review, AuthorizedContinuationReviewV3)
                and review.accepted_entry_checkpoint_raw_sha256 == authority.accepted_entry_checkpoint.raw_sha256
                and review.handoff_authorization_raw_sha256 == authority.handoff_authorization.raw_sha256,
                "handoff_review_changed")
            if history:
                require(any(row["run_id"] == request.parent_run_id
                    and row["artifacts"]["run-manifest.json"] == request.parent_manifest.raw_sha256 for row in history),
                    "work_checkpoint_not_accepted_descendant")
            else:
                # This first standing request advances the real terminal cycle
                # itself. Its already verified allocation/charges above are the
                # pool; there is no invented first-continuation accounting row.
                require(work_checkpoint.parent_manifest.raw_sha256 == authority.terminal_manifest.raw_sha256
                    and request.parent_run_id == prior.execution.child_run_id
                    and work_checkpoint.parent_request == prior, "bootstrap_checkpoint_not_exact_predecessor")
        if history:
            first = _standing_pool_anchor(history, original)
            for name in caps:
                caps[name] = min(caps[name], first["remaining_caps"][name])
            for role in remaining_roles:
                remaining_roles[role] = min(remaining_roles[role], first["remaining_role_limits"][role])
        for row in history:
            caps["codex_run_max_calls"] -= row["accounting"]["used_calls"]
            caps["codex_run_max_tokens"] -= row["accounting"]["used_tokens"]
            caps["source_max_actions"] -= row["used_source_actions"]
            caps["source_max_attempts"] -= row["used_source_attempts"]
            require(not set(row["used_role_counts"]) - remaining_roles.keys(), "prior_role_changed")
            for role, count in row["used_role_counts"].items():
                remaining_roles[role] -= count
        require(all(value >= 0 for value in remaining_roles.values()), "role_count_exceeded")
    if shared_pool is not None:
        from pipeline.research.guide_correction_runtime import shared_original_correction_allocation

        current_pool = shared_original_correction_allocation(work_checkpoint.owner_inputs, request, Path(campaign_path))
        caps = {key: min(value, current_pool["remaining"][key]) for key, value in caps.items()}
        remaining_roles = {role: min(value, current_pool["remaining_role_limits"][role])
            for role, value in remaining_roles.items()}
    if inherited_owner is not None:
        from pipeline.research.guide_correction_runtime import shared_original_correction_allocation

        current_pool = shared_original_correction_allocation(inherited_owner, request, Path(campaign_path))
        caps = {key: min(value, current_pool["remaining"][key]) for key, value in caps.items()}
        remaining_roles = {role: min(value, current_pool["remaining_role_limits"][role])
            for role, value in remaining_roles.items()}
    caps["codex_run_max_calls"] = min(authority.max_calls, caps["codex_run_max_calls"])
    caps["codex_run_max_tokens"] = min(authority.max_tokens, caps["codex_run_max_tokens"])
    for key, value in config.items():
        require(type(value) is int and 0 < value <= caps[key] if key in caps else
            value == (authority.duration_seconds if key == "deadline_seconds" else previous_config[key]), "allocation_changed")
    metadata = {"schema_version": "qualified_authorized_continuation.v1", "authority_sha256": digest(authority.model_dump(mode="json")),
        "new_request_sha256": request_hash, "original_root_run_id": old.correction_root_run_id,
        "original_root_manifest_raw_sha256": old.root_manifest.raw_sha256, "page_id": request.page_id,
        "predecessor_child_run_id": prior.execution.child_run_id, "parent_manifest_raw_sha256": request.parent_manifest.raw_sha256,
        "owner_input_bundle_raw_sha256": authority.owner_input_bundle.raw_sha256,
        "accounting_sha256": authority.accounting_sha256, "remaining_caps": caps, "remaining_role_limits": remaining_roles,
        "used_calls": accounting["used_calls"], "used_tokens": accounting["used_tokens"],
        "used_source_actions": actions, "used_source_attempts": source_attempts,
        "absolute_deadline_unix": request.execution.absolute_deadline_unix}
    if reconciliations:
        metadata["schema_reconciliations"] = reconciliations
    if inherited_owner is not None:
        metadata["original_shared_allocation"] = current_pool
    if isinstance(authority, AuthorizedContinuationAuthorityV2):
        metadata.update(schema_version="qualified_authorized_continuation.v2",
            standing_authorization_raw_sha256=authority.authorization.raw_sha256,
            prior_history_sha256=authority.prior_history_sha256, max_attempts=authority.max_attempts,
            prior_continuations=history)
    if isinstance(authority, AuthorizedContinuationAuthorityV3):
        assert work_checkpoint is not None
        metadata.update(schema_version="qualified_authorized_continuation.v3", next_stage=work_checkpoint.next_stage,
            work_parent_run_id=request.parent_run_id,
            accepted_entry_checkpoint=authority.accepted_entry_checkpoint.model_dump(mode="json"),
            accepted_entry_source_checks=dict(work_checkpoint.checks),
            handoff_authorization_raw_sha256=authority.handoff_authorization.raw_sha256)
        if work_checkpoint.selection_reconciliation is not None:
            metadata["selector_question_reconciliation"] = work_checkpoint.selection_reconciliation.model_dump(mode="json")
            metadata["prior_public_history"] = [row.model_dump(mode="json") for row in work_checkpoint.public_selection_history]
            metadata["prior_public_assignment_sha256"] = work_checkpoint.prior_public_assignment_sha256
            metadata["max_public_pairs"] = 1
        if work_checkpoint.next_stage in {"writing", "review"}:
            metadata["accepted_planning_producer"] = work_checkpoint.planning_inputs.producer.model_dump(mode="json")
            metadata["accepted_prepared_plan"] = work_checkpoint.planning_inputs.prepared_plan_binding.model_dump(mode="json")
        if work_checkpoint.next_stage == "review":
            recipe = work_checkpoint.review_inputs.protected_authoring.recipe
            metadata["accepted_authoring_recipe_sha256"] = digest(recipe.model_dump(mode="json"))
            metadata["accepted_author_draft"] = recipe.author_draft.model_dump(mode="json")
            metadata["accepted_prepared_draft"] = recipe.prepared_draft.model_dump(mode="json")
        if work_checkpoint.next_stage == "entry_scope":
            revisit = work_checkpoint.scope_revisit
            metadata["entry_scope_revisit_sha256"] = revisit._digest
            metadata["retained_entry_candidate"] = revisit.candidate_binding.model_dump(mode="json")
            metadata["prior_scope_producer"] = revisit.scope_binding.model_dump(mode="json")
    if isinstance(request, GuideCorrectionRequestV3):
        metadata.update(targeted_authoring_policy_sha256=digest(request.authoring_policy.model_dump(mode="json")),
            authoring_approval_raw_sha256=request.authoring_approval.raw_sha256,
            diagnostic_manuscript_retained=diagnostic_manuscript)
    return QualifiedAuthorizedContinuation(authority, dict(roots), metadata, work_checkpoint)


def qualify_development_cycle(authority: DevelopmentCycleAuthority, *, request: GuideCorrectionRequest,
        campaign_path: Path, roots: Mapping[str, Path], now_unix: float | None = None) -> QualifiedDevelopmentCycle:
    """Authenticate terminal predecessors and one new request without any writes."""
    from pipeline.research.archive_read_context import require_live_archive_access

    require_live_archive_access()
    from pipeline.research.codex_runtime import CodexCampaignLedger
    from pipeline.research.guide_correction_contracts import (
        parse_correction_request_json,
    )
    from pipeline.research.guide_correction_runtime import _claim_directory
    from pipeline.research.results import read_manifest
    from pipeline.research.stage import ResearchConfiguration

    def require(condition: bool, reason: str) -> None:
        if not condition:
            raise CorrectionContractProblem("development_cycle_" + reason)

    now = time.time() if now_unix is None else now_unix
    authority = DevelopmentCycleAuthority.model_validate_json(authority.model_dump_json())
    request_hash = digest(request.model_dump(mode="json"))
    require(supports_decision_context(request), "requires_v2_request")
    require(authority.new_request_sha256 == request_hash, "request_changed")
    fields = ("policy", "authorization", "review", "original_claim", "original_request", "predecessor_claim",
        "predecessor_request", "terminal_manifest", "terminal_runtime", "terminal_report", "terminal_successor")
    values = {name: verify_artifact_binding(getattr(authority, name), roots).value for name in fields}
    if authority.retained_source_checkpoint is not None:
        verify_artifact_binding(authority.retained_source_checkpoint, roots)

    def selected_path(name: str) -> Path:
        binding: GuideArtifactBinding = getattr(authority, name)
        require(binding.json_member is None, "whole_artifact_required")
        return (Path(roots[binding.root_id]) / binding.path).resolve()

    old = parse_correction_request_json(json.dumps(values["original_request"]))
    prior = parse_correction_request_json(json.dumps(values["predecessor_request"]))
    original_directory = _claim_directory(campaign_path, old)
    selected_directory = original_directory if authority.predecessor == "original" else original_directory / "implementation-retest"
    require(selected_directory.resolve().is_relative_to(original_directory), "admission_path_escape")
    for name, expected in (("original_claim", original_directory / "claim.json"),
            ("original_request", original_directory / "request.json"),
            ("predecessor_claim", selected_directory / "claim.json"),
            ("predecessor_request", selected_directory / "request.json")):
        require(selected_path(name) == expected.resolve(), "admission_path_changed")
    require(_claim_directory(campaign_path, request) == original_directory, "root_page_changed")
    for claim_name, historical in (("original_claim", old), ("predecessor_claim", prior)):
        claim = values[claim_name]
        require(isinstance(claim, dict) and claim.get("schema_version") == "guide_correction_claim.v1", "claim_changed")
        binding = claim["binding"]
        require(binding.get("request_sha256") == digest(historical.model_dump(mode="json"))
            and binding.get("child_run_id") == historical.execution.child_run_id
            and binding.get("campaign_path") == str(Path(campaign_path).resolve())
            and binding.get("output_path") == str(Path(historical.execution.output_path).resolve()), "claim_changed")
    require(_scope(old) == _scope(prior) == _scope(request), "substantive_scope_changed")
    require(set(old.question_revisions) == set(prior.question_revisions) == set(request.question_revisions), "question_keys_changed")
    require(request.execution.child_run_id not in {old.execution.child_run_id, prior.execution.child_run_id}, "same_child")

    child = Path(prior.execution.output_path).resolve()
    for name, path in (("terminal_manifest", "run-manifest.json"), ("terminal_runtime", "runtime-state.json"),
            ("terminal_report", "guide-report.json"), ("terminal_successor", "correction/successor.json")):
        require(selected_path(name) == child / path, "terminal_path_changed")
    manifest = read_manifest(child)
    require(values["terminal_manifest"] == manifest, "manifest_changed")
    if authority.retained_source_checkpoint is not None:
        checkpoint = authority.retained_source_checkpoint
        checkpoint_path = (Path(roots[checkpoint.root_id]) / checkpoint.path).resolve()
        require(checkpoint.json_member is None and checkpoint_path == child / "correction/retained-entry-source-reuse.json"
            and manifest["artifacts"].get("correction/retained-entry-source-reuse.json") == checkpoint.raw_sha256,
            "source_checkpoint_not_manifested")
    frozen = manifest["frozen"]
    require(frozen.get("run_id") == prior.execution.child_run_id
        and frozen.get("configuration") == prior.execution.configuration
        and frozen.get("guide_correction_lineage", {}).get("claim_sha256") == digest(values["predecessor_claim"]),
        "predecessor_execution_changed")
    for name in ("terminal_runtime", "terminal_report", "terminal_successor"):
        if name != "terminal_runtime":
            relative = selected_path(name).relative_to(child).as_posix()
            require(manifest["artifacts"].get(relative) == getattr(authority, name).raw_sha256, "terminal_not_manifested")
    runtime, report, successor = (values[name] for name in ("terminal_runtime", "terminal_report", "terminal_successor"))
    require(runtime.get("state") == "incomplete" and runtime.get("configuration_hash") == manifest["frozen_digest"]
        and runtime.get("deadline") == prior.execution.absolute_deadline_unix, "predecessor_not_terminal")
    require(report.get("complete") is False and report.get("status") == "incomplete"
        and report.get("run_id") == prior.execution.child_run_id and report.get("frozen_digest") == manifest["frozen_digest"]
        and report.get("lineage") == frozen["guide_correction_lineage"]
        and set(report.get("pages", {})) == {old.page_id}, "report_changed")
    require(successor.get("request_sha256") == digest(prior.model_dump(mode="json"))
        and successor.get("owner_decision") in {"blocked", "rejected"}
        and successor.get("selected_result") == "parent", "predecessor_accepted")
    require(not any(report["pages"][old.page_id].get(key) for key in ("page", "prepared_draft"))
        and not any(path.endswith("/page.json") for path in manifest["artifacts"]), "predecessor_manuscript_exists")
    output = Path(request.execution.output_path).resolve()
    require(all(not output.is_relative_to(Path(root).resolve()) and not Path(root).resolve().is_relative_to(output)
        for root in roots.values()), "output_overlaps_retained_inputs")
    require(request.execution.campaign_id == old.execution.campaign_id == prior.execution.campaign_id
        and request.execution.campaign_max_calls == old.execution.campaign_max_calls == prior.execution.campaign_max_calls
        and request.execution.campaign_max_tokens == old.execution.campaign_max_tokens == prior.execution.campaign_max_tokens,
        "campaign_changed")
    old_config = ResearchConfiguration.from_record(old.execution.configuration)
    config = ResearchConfiguration.from_record(request.execution.configuration)
    bounded = {"codex_run_max_calls", "codex_run_max_tokens", "deadline_seconds", "max_input_tokens", "max_output_tokens",
        "research_turns", "targeted_research_turns", "source_max_actions", "source_max_attempts"}
    for key, value in request.execution.configuration.items():
        if key in bounded:
            require(value <= old.execution.configuration[key], "allocation_increased")
        else:
            require(value == old.execution.configuration[key], "configuration_changed")
    require(now < request.execution.absolute_deadline_unix <= now + config.deadline_seconds, "invalid_new_window")
    old_profile = old.execution.profile.model_dump(mode="json")
    new_profile = request.execution.profile.model_dump(mode="json")
    require(all(new_profile[key] == value for key, value in old_profile.items()
        if key not in {"code_sha256", "prompts_sha256", "schemas_sha256"}), "execution_profile_changed")
    require(old_profile["code_sha256"] != new_profile["code_sha256"], "no_implementation_change")
    review = DevelopmentCycleReview.model_validate_json(json.dumps(values["review"]))
    require(review.implementer_id != review.reviewer_id and review.policy_raw_sha256 == authority.policy.raw_sha256
        and review.authorization_raw_sha256 == authority.authorization.raw_sha256
        and review.new_request_sha256 == request_hash and review.previous_code_sha256 == old_profile["code_sha256"]
        and review.reviewed_code_sha256 == new_profile["code_sha256"], "review_changed")
    campaign = json.loads(Path(campaign_path).read_bytes())
    require(not campaign.get("blocked") and not any(row.get("status") in {"dispatched", "outcome_unknown"}
        for row in campaign["operations"].values()), "campaign_unresolved")
    accounting = development_cycle_accounting(campaign_path, old.execution.child_run_id, prior.execution.child_run_id)
    require(digest(accounting) == authority.accounting_sha256, "accounting_changed")
    historical_requests = {old.execution.child_run_id: old, prior.execution.child_run_id: prior}
    for run_id, row in accounting.items():
        historical = historical_requests[run_id]
        require(row["campaign_id"] == request.execution.campaign_id
            and row["max_calls"] == request.execution.campaign_max_calls
            and row["max_tokens"] == request.execution.campaign_max_tokens
            and isinstance(row["run"], dict) and row["run"].get("status") == "incomplete"
            and row["run"].get("max_calls") == historical.execution.configuration["codex_run_max_calls"]
            and row["run"].get("max_tokens") == historical.execution.configuration["codex_run_max_tokens"]
            and not any(item.get("remaining", 0) for item in row["run"].get("protected_calls", {}).values())
            and all(item.get("status") == "completed" for item in row["operations"].values()), "historical_accounting_changed")
    prior_operations = accounting[prior.execution.child_run_id]["operations"]
    counted = runtime.get("counted_operations", {})
    ledger_roles: dict[str, set[str]] = {}
    for operation in prior_operations.values():
        ledger_roles.setdefault(operation["role"], set()).add(operation["id"])
    require({role: set(ids) for role, ids in counted.items() if ids} == ledger_roles
        and all(len(ids) == len(set(ids)) and runtime.get("counters", {}).get(role, 0) == len(ids)
            for role, ids in counted.items()), "runtime_accounting_changed")
    calls, tokens = CodexCampaignLedger._totals(campaign)
    require(calls < campaign["max_calls"] and tokens < campaign["max_tokens"], "campaign_capacity_exhausted")
    # New spending remains charged normally. Historical charges are never copied
    # as child operations or subtracted from the campaign's cumulative totals.
    metadata = {"schema_version": "qualified_development_cycle.v1", "cycle_id": CYCLE_ID,
        "authority_sha256": digest(authority.model_dump(mode="json")),
        "policy_raw_sha256": authority.policy.raw_sha256, "authorization_raw_sha256": authority.authorization.raw_sha256,
        "new_request_sha256": request_hash, "original_child_run_id": old.execution.child_run_id,
        "predecessor_child_run_id": prior.execution.child_run_id,
        "accounting_sha256": authority.accounting_sha256, "absolute_deadline_unix": request.execution.absolute_deadline_unix,
        "retained_source_checkpoint": (authority.retained_source_checkpoint.model_dump(mode="json")
            if authority.retained_source_checkpoint is not None else None),
        "original_per_attempt_calls": old_config.codex_run_max_calls, "original_per_attempt_tokens": old_config.codex_run_max_tokens}
    return QualifiedDevelopmentCycle(authority, dict(roots), metadata)


@dataclass(frozen=True)
class QualifiedComponentWork:
    request_sha256: str
    metadata: dict[str, Any]
    artifact_roots: Mapping[str, Path]
    owner_inputs: Any
    retained_source: Any = None
    retained_rank: Any = None
    sources: Any = None
    component_inputs: Any = None


def qualify_component_work(
    request: Any,
    *,
    owner_inputs: Any,
    campaign_path: Path,
    roots: Mapping[str, Path],
    now_unix: float | None = None,
    sources: Any = None,
    component_inputs: Any = None,
) -> QualifiedComponentWork:
    """Authenticate new work separately from its immutable source/spending ancestry."""
    from pipeline.research.guide_correction_contracts import (
        ComponentDeadlineExtension,
        ComponentDeadlinePermission,
        ComponentWorkAuthorization,
        ComponentWorkReview,
        GuideCorrectionRequestV8,
        component_work_identity,
    )
    from pipeline.research.guide_correction_runtime import (
        component_work_position,
        shared_original_correction_allocation,
    )
    from pipeline.research.guide_owner_inputs import VerifiedGuideOwnerInputs
    from pipeline.research.runtime import canonical_bytes

    if not isinstance(request, GuideCorrectionRequestV8) or not isinstance(
        owner_inputs, VerifiedGuideOwnerInputs
    ):
        raise CorrectionContractProblem("component_work_requires_qualified_current_owner")
    owner_inputs.validate()
    now = time.time() if now_unix is None else now_unix
    parent = verify_artifact_binding(request.parent_manifest, roots).value
    root = verify_artifact_binding(request.root_manifest, roots).value
    frozen = parent["frozen"]
    lineage = frozen.get("guide_correction_lineage")
    expected_root = (
        (lineage["root_run_id"], lineage["root_manifest_raw_sha256"])
        if lineage
        else (request.parent_run_id, request.parent_manifest.raw_sha256)
    )
    if (
        (request.correction_root_run_id, request.root_manifest.raw_sha256) != expected_root
        or root.get("frozen", {}).get("run_id") != request.correction_root_run_id
        or frozen.get("run_id") != request.parent_run_id
        or frozen.get("campaign_id") != request.execution.campaign_id
    ):
        raise CorrectionContractProblem("component_work_original_lineage_changed")
    parent_path = Path(roots[request.parent_manifest.root_id])
    state = json.loads((parent_path / "runtime-state.json").read_bytes())
    if state.get("state") not in {"complete", "incomplete", "preview_ready", "superseded"}:
        raise CorrectionContractProblem("component_work_parent_not_terminal")
    auth = ComponentWorkAuthorization.model_validate_json(
        canonical_bytes(verify_artifact_binding(request.work_authorization, roots).value)
    )
    review = ComponentWorkReview.model_validate_json(
        canonical_bytes(verify_artifact_binding(request.work_review, roots).value)
    )
    _validate_component_frontier(request, auth, campaign_path=campaign_path, roots=roots, owner_inputs=owner_inputs)
    if request.correction_ordinal != component_work_position(campaign_path, request):
        raise CorrectionContractProblem("component_work_position_stale_or_skipped")
    identity, scope_hash = (
        component_work_identity(request),
        digest(request.work_scope.model_dump(mode="json")),
    )
    execution_hash = digest(request.execution.model_dump(mode="json"))
    if (
        (
            auth.page_id,
            auth.parent_manifest,
            auth.work_identity_sha256,
            auth.work_scope_sha256,
            auth.execution_sha256,
        )
        != (request.page_id, request.parent_manifest, identity, scope_hash, execution_hash)
        or (
            review.authorization_raw_sha256,
            review.work_identity_sha256,
            review.work_scope_sha256,
            review.execution_sha256,
            review.implementer_id,
        )
        != (
            request.work_authorization.raw_sha256,
            identity,
            scope_hash,
            execution_hash,
            auth.implementer_id,
        )
        or review.verdict != "GO"
    ):
        raise CorrectionContractProblem("component_work_current_permission_changed")
    transition = _qualify_component_transition(
        request,
        auth,
        campaign_path=campaign_path,
        roots=roots,
        owner_inputs=owner_inputs,
        sources=sources,
        component_inputs=component_inputs,
    )
    permission_parent = (
        verify_artifact_binding(auth.transition.prior_attempt_manifest, roots).value
        if transition is not None
        else parent
    )
    permission_frozen = permission_parent["frozen"]
    permission_root_id = (
        auth.transition.prior_attempt_manifest.root_id
        if transition is not None
        else request.parent_manifest.root_id
    )
    verify_artifact_binding(auth.predecessor_execution_authority, roots)
    previous = permission_frozen.get("guide_component_work") or permission_frozen.get(
        "guide_authorized_continuation"
    )
    if previous is not None:
        predecessor_value = verify_artifact_binding(
            auth.predecessor_execution_authority, roots
        ).value
        expected_authority = previous.get("authority_raw_sha256", previous.get("authority_sha256"))
        actual_authority = (
            auth.predecessor_execution_authority.raw_sha256
            if "authority_raw_sha256" in previous
            else digest(predecessor_value)
        )
        if (
            auth.predecessor_execution_authority.root_id != permission_root_id
            or permission_parent.get("artifacts", {}).get(auth.predecessor_execution_authority.path)
            != auth.predecessor_execution_authority.raw_sha256
            or actual_authority != expected_authority
        ):
            raise CorrectionContractProblem("component_work_predecessor_permission_changed")
        inherited_deadline = previous["absolute_deadline_unix"]
        allowance = previous.get("public_pairs_remaining", previous.get("max_public_pairs", 0))
    else:
        if auth.predecessor_execution_authority != request.parent_manifest:
            raise CorrectionContractProblem("component_work_ordinary_permission_requires_parent")
        inherited_deadline = (lineage or {}).get("absolute_deadline_unix", state.get("deadline"))
        allowance = 2 if frozen.get("guide_quality_policy") == "guide_quality.v1" else 0
    if inherited_deadline is None or auth.deadline.prior_deadline_unix != inherited_deadline:
        raise CorrectionContractProblem("component_work_inherited_deadline_changed")
    import re

    native_public = re.compile(
        r"editorial/"
        + re.escape(request.page_id)
        + r"/guide-public-selection(?:-revision-[0-9]+)?\.json$"
    )
    spent_pairs = sum(
        bool(native_public.fullmatch(name)) for name in permission_parent.get("artifacts", {})
    )
    remaining_pairs = max(0, allowance - spent_pairs)
    additional_pairs = 0
    if request.kind == "public_assessment_return":
        from pipeline.research.guide_component_checkpoints import validate_public_assessment_scope
        if component_inputs is None or component_inputs.owner_inputs is not owner_inputs:
            raise CorrectionContractProblem("component_work_assessment_inputs_required")
        _, _, _, permission = validate_public_assessment_scope(component_inputs, request.work_scope, roots=roots)
        if (auth.transition is not None or auth.max_public_pairs != 0
                or (auth.authorizer_id, review.reviewer_id, auth.implementer_id)
                    != (permission.authorizer_id, permission.reviewer_id, permission.implementer_id)):
            raise CorrectionContractProblem("component_work_assessment_permission_changed")
    if request.kind == "cast_role_return":
        from pipeline.research.guide_cast_role_return import validate_cast_role_return_scope
        if component_inputs is None or component_inputs.owner_inputs is not owner_inputs:
            raise CorrectionContractProblem("component_work_cast_role_inputs_required")
        validate_cast_role_return_scope(owner_inputs, request.work_scope, library=owner_inputs.library)
        protected = component_inputs.protected_authoring
        if protected is None or component_inputs.authoring_artifacts is None:
            raise CorrectionContractProblem("cast_role_requires_exact_accepted_authoring")
        protected.validate(library=owner_inputs.library)
        scope = request.work_scope
        if ((scope.authoring, scope.prepared_draft, scope.prepared_plan)
                != (protected.recipe.authoring_output, protected.recipe.prepared_draft, protected.recipe.prepared_plan)
                or scope.prepared_body != component_inputs.authoring_artifacts.producer.prepared_body):
            raise CorrectionContractProblem("cast_role_retained_authoring_changed")
    if request.kind == "owner_prose_return":
        from pipeline.research.guide_owner_prose import owner_prose_correction_checkpoint
        if component_inputs is None or component_inputs.owner_inputs is not owner_inputs:
            raise CorrectionContractProblem("component_work_owner_prose_inputs_required")
        owner_prose_correction_checkpoint(component_inputs, request.work_scope, roots=roots)
    if request.kind == "public_selection_return":
        from pipeline.research.guide_public_selection_io import (
            public_return_permission_parties,
            validate_public_selection_return_scope,
        )

        if component_inputs is None or component_inputs.owner_inputs is not owner_inputs:
            raise CorrectionContractProblem("component_work_public_inputs_required")
        public_context = validate_public_selection_return_scope(component_inputs, request.work_scope, roots=roots)
        permission = public_context.permission
        retained_pair = transition is not None and auth.transition.kind == "retry_unaccepted"
        parties = public_return_permission_parties(auth, review, scope=request.work_scope, roots=roots)
        if (remaining_pairs != (1 if retained_pair else 0) or auth.max_public_pairs != 1
                or (permission.authorizer_id, permission.reviewer_id, permission.implementer_id) != parties):
            raise CorrectionContractProblem("component_work_new_public_permission_changed")
        # An authenticated zero-judgment retry carries the original unused pair;
        # its immutable semantic permission is not another additional grant.
        additional_pairs = 0 if retained_pair else permission.additional_pairs
    if (
        auth.inherited_public_pairs_remaining != remaining_pairs
        or auth.max_public_pairs > remaining_pairs + additional_pairs
        or request.kind in {"rank_coverage_return", "caption_return", "public_assessment_return", "owner_prose_return", "cast_role_return"}
        and auth.max_public_pairs != 0
    ):
        raise CorrectionContractProblem("component_work_public_allowance_expanded")
    if isinstance(auth.deadline, ComponentDeadlineExtension):
        permission = ComponentDeadlinePermission.model_validate_json(
            canonical_bytes(verify_artifact_binding(auth.deadline.permission, roots).value)
        )
        if (
            (
                permission.work_identity_sha256,
                permission.parent_manifest_raw_sha256,
                permission.prior_deadline_unix,
                permission.new_deadline_unix,
            )
            != (
                identity,
                request.parent_manifest.raw_sha256,
                inherited_deadline,
                request.execution.absolute_deadline_unix,
            )
            or auth.deadline.new_deadline_unix != permission.new_deadline_unix
            or permission.new_deadline_unix <= inherited_deadline
        ):
            raise CorrectionContractProblem("component_work_deadline_extension_changed")
    elif request.execution.absolute_deadline_unix > inherited_deadline:
        raise CorrectionContractProblem("component_work_implicit_deadline_extension")
    if request.execution.absolute_deadline_unix <= now:
        raise CorrectionContractProblem("component_work_deadline_invalid")
    variable_limits = {
        "codex_run_max_calls",
        "codex_run_max_tokens",
        "source_max_actions",
        "source_max_attempts",
        "deadline_seconds",
    }
    if any(
        request.execution.configuration.get(key) != value
        for key, value in frozen["configuration"].items()
        if key not in variable_limits
    ):
        raise CorrectionContractProblem("component_work_original_settings_changed")
    client = frozen["client"]
    execution = client.get("execution", {})
    profile = request.execution.profile
    if (
        profile.model,
        profile.reasoning_effort,
        profile.counter_sha256,
        profile.request_timeout_seconds,
    ) != (
        client["model"],
        client["reasoning_effort"],
        digest(client["input_counter"]),
        execution.get("request_policy", {}).get("request_timeout_seconds"),
    ):
        raise CorrectionContractProblem("component_work_native_settings_changed")
    campaign = json.loads(Path(campaign_path).read_bytes())
    if any(
        run.get("status") == "active" and run_id != request.execution.child_run_id
        for run_id, run in campaign.get("runs", {}).items()
    ):
        raise CorrectionContractProblem("component_work_other_run_active")
    if campaign.get("blocked") or any(
        op.get("status") in {"reserved", "dispatched", "outcome_unknown"}
        for op in campaign.get("operations", {}).values()
    ):
        raise CorrectionContractProblem("component_work_campaign_not_idle")
    allocation = shared_original_correction_allocation(owner_inputs, request, campaign_path)
    # Exact recovery reuses the already admitted grant, authenticated by the
    # actual slot, request and frozen child. New requests always use today's pool.

    from pipeline.research.guide_correction_runtime import _claim_directory

    slot = _claim_directory(campaign_path, request) / "component-work" / identity
    if transition is not None:
        slot = slot / "technical-transitions" / transition["prior_claim_raw_sha256"]
    saved_path = slot / "claim.json"
    child_manifest_path = Path(request.execution.output_path) / "run-manifest.json"
    if saved_path.is_file() and child_manifest_path.is_file():
        saved = json.loads(saved_path.read_bytes())
        child_manifest = json.loads(child_manifest_path.read_bytes())
        if (
            saved.get("binding", {}).get("request_sha256")
            != digest(request.model_dump(mode="json"))
            or (slot / "request.json").read_bytes()
            != canonical_bytes(request.model_dump(mode="json"))
            or child_manifest.get("frozen", {})
            .get("guide_correction_lineage", {})
            .get("claim_sha256")
            != digest(saved)
            or child_manifest["frozen"].get("guide_component_work") != saved.get("component_work")
            or child_manifest["frozen"].get("guide_shared_original_allocation")
            != saved["shared_original_allocation"]
        ):
            raise CorrectionContractProblem("component_work_recovery_grant_changed")
        allocation = saved["shared_original_allocation"]
    if transition is not None:
        allocation = {
            **allocation,
            "remaining": {
                key: min(value, transition["remaining_caps"][key])
                for key, value in allocation["remaining"].items()
            },
            "remaining_role_limits": {
                key: min(value, transition["remaining_role_limits"].get(key, 0))
                for key, value in allocation["remaining_role_limits"].items()
            },
        }
    verify_artifact_binding(auth.allocation_manifest, roots)
    if auth.allocation_manifest.raw_sha256 != allocation["parent_manifest_sha256"] or any(
        request.execution.configuration[key] > value
        for key, value in allocation["remaining"].items()
    ):
        raise CorrectionContractProblem("component_work_original_pool_expanded")
    metadata = {
        "schema_version": "qualified_component_work.v1",
        "request_sha256": digest(request.model_dump(mode="json")),
        "work_identity_sha256": identity,
        "scope_sha256": scope_hash,
        "correction_ordinal": request.correction_ordinal,
        "authority_raw_sha256": request.work_authorization.raw_sha256,
        "review_raw_sha256": request.work_review.raw_sha256,
        "parent_manifest_raw_sha256": request.parent_manifest.raw_sha256,
        "absolute_deadline_unix": request.execution.absolute_deadline_unix,
        "inherited_deadline_unix": inherited_deadline,
        "public_pairs_remaining": auth.max_public_pairs,
        "inherited_public_pairs_available": remaining_pairs,
        "transition": transition,
        "shared_original_allocation": allocation,
        "remaining_role_limits": allocation["remaining_role_limits"],
    }
    retained_rank = None
    if auth.transition is not None:
        from pipeline.research.guide_correction_contracts import ComponentFinishAcceptedRank
        if isinstance(auth.transition, ComponentFinishAcceptedRank):
            from pipeline.research.guide_selection_corrections import (
                qualify_retained_rank_completion,
            )
            retained_rank = qualify_retained_rank_completion(component_inputs, auth.transition,
                roots=roots, library=owner_inputs.library)
    if request.kind == "public_assessment_return":
        metadata["assessment_turns"] = 1
        metadata["assessment_permission"] = request.work_scope.assessment_permission.model_dump(mode="json")
        metadata["accepted_checkpoint"] = request.work_scope.accepted_checkpoint.model_dump(mode="json")
    if request.kind == "public_selection_return":
        metadata["additional_public_pairs"] = additional_pairs
        metadata["new_public_pair_permission"] = request.work_scope.new_pair_permission.model_dump(mode="json")
    return QualifiedComponentWork(
        digest(request.model_dump(mode="json")),
        metadata,
        dict(roots),
        owner_inputs,
        sources=sources,
        component_inputs=component_inputs,
        retained_rank=retained_rank,
    )


def _qualify_component_transition(
    request: Any,
    auth: Any,
    *,
    campaign_path: Path,
    roots: Mapping[str, Path],
    owner_inputs: Any,
    sources: Any,
    component_inputs: Any = None,
) -> dict[str, Any] | None:
    """Follow one exact immutable technical predecessor, without renewing semantics."""
    from hashlib import sha256

    from pipeline.research.guide_correction_contracts import (
        ComponentFinishAcceptedRank,
        ComponentFinishAcceptedSource,
        ComponentTechnicalDiagnosis,
        GuideCorrectionRequestV8,
        component_work_identity,
        parse_correction_request_json,
    )
    from pipeline.research.guide_correction_inputs import _Root
    from pipeline.research.guide_correction_runtime import _claim_directory
    from pipeline.research.runtime import canonical_bytes

    transition = auth.transition
    if transition is None:
        return None
    directory = (
        _claim_directory(campaign_path, request)
        / "component-work"
        / component_work_identity(request)
    )
    prior_path = directory / "claim.json"
    seen = set()
    # Each exact predecessor owns one child slot. A new approval cannot branch
    # from an older failure after a later attempt has already consumed that slot.
    while prior_path.is_file():
        raw = prior_path.read_bytes()
        prior_hash = sha256(raw).hexdigest()
        if prior_hash in seen:
            raise CorrectionContractProblem("component_work_transition_cycle")
        seen.add(prior_hash)
        following = directory / "technical-transitions" / prior_hash / "claim.json"
        if not following.is_file():
            break
        next_claim = json.loads(following.read_bytes())
        if (
            next_claim.get("binding", {}).get("request_sha256")
            == digest(request.model_dump(mode="json"))
            and next_claim.get("binding", {}).get("child_run_id") == request.execution.child_run_id
        ):
            break  # Exact interrupted recovery still names this immutable predecessor.
        prior_path = following
    if not prior_path.is_file() or prior_hash != transition.prior_claim_raw_sha256:
        raise CorrectionContractProblem("component_work_transition_predecessor_not_current")
    claim = json.loads(raw)
    old = parse_correction_request_json((prior_path.parent / "request.json").read_bytes())
    if (
        not isinstance(old, GuideCorrectionRequestV8)
        or component_work_identity(old) != component_work_identity(request)
        or digest(old.model_dump(mode="json")) != transition.prior_request_sha256
        or claim.get("binding", {}).get("request_sha256") != transition.prior_request_sha256
    ):
        raise CorrectionContractProblem("component_work_transition_claim_changed")
    stable = {
        "schema_version",
        "parent_run_id",
        "parent_manifest",
        "correction_root_run_id",
        "root_manifest",
        "correction_ordinal",
        "page_id",
        "depiction_key",
        "parent_page_sha256",
        "owner",
        "kind",
        "affected_keys",
        "allowed_mutations",
        "preserved_records",
        "question_revisions",
        "inputs",
        "sources",
        "required_checks",
        "work_scope",
    }
    before, after = old.model_dump(mode="json"), request.model_dump(mode="json")
    if any(before[key] != after[key] for key in stable):
        raise CorrectionContractProblem("component_work_transition_scope_changed")
    verify_artifact_binding(transition.prior_attempt_manifest, roots)
    attempt = _Root(
        transition.prior_attempt_manifest.root_id, roots[transition.prior_attempt_manifest.root_id]
    )
    runtime_raw, runtime_hash = attempt.bytes("runtime-state.json")
    runtime = json.loads(runtime_raw)
    if (
        attempt.manifest_binding != transition.prior_attempt_manifest
        or attempt.path.resolve() != Path(old.execution.output_path).resolve()
        or runtime_hash != transition.prior_runtime_sha256
        or runtime.get("state") != "incomplete"
        or attempt.manifest["frozen"].get("guide_correction_lineage", {}).get("claim_sha256")
        != digest(claim)
        or attempt.manifest["frozen"].get("guide_component_work") != claim.get("component_work")
    ):
        raise CorrectionContractProblem("component_work_transition_not_terminal_bound_attempt")
    diagnosis = ComponentTechnicalDiagnosis.model_validate_json(
        canonical_bytes(verify_artifact_binding(transition.diagnosis, roots).value)
    )
    if (
        diagnosis.prior_claim_raw_sha256,
        diagnosis.prior_runtime_sha256,
        diagnosis.previous_code_sha256,
        diagnosis.reviewed_code_sha256,
        diagnosis.implementer_id,
    ) != (
        prior_hash,
        runtime_hash,
        old.execution.profile.code_sha256,
        request.execution.profile.code_sha256,
        auth.implementer_id,
    ) or diagnosis.reviewer_id == diagnosis.implementer_id:
        raise CorrectionContractProblem("component_work_transition_diagnosis_changed")
    for binding in diagnosis.review_artifacts:
        verify_artifact_binding(binding, roots)
    from pipeline.research.guide_correction_inputs import _completed_phase
    from pipeline.research.guide_owner_inputs import (
        authenticated_native_action,
        verify_native_producer,
    )
    from pipeline.research.guide_source_coverage_revision import qualify_accepted_source_return

    retained_rank = None
    if isinstance(transition, ComponentFinishAcceptedRank):
        from pipeline.research.guide_correction_inputs import LoadedCorrectionInputs
        from pipeline.research.guide_selection_corrections import qualify_retained_rank_completion

        if not isinstance(component_inputs, LoadedCorrectionInputs) or component_inputs.owner_inputs is not owner_inputs:
            raise CorrectionContractProblem("component_work_rank_inputs_required")
        retained_rank = qualify_retained_rank_completion(component_inputs, transition,
            roots=roots, library=owner_inputs.library)
        if not retained_rank.ready:
            raise CorrectionContractProblem("component_work_finish_rank_judgment_not_ready")
        if any(name.startswith("editorial/" + request.page_id + "/") and any(token in name
                for token in ("guide-public-selection", "guide-plan-", "guide-draft-", "guide-body-"))
                for name in attempt.files) or "correction/authoring-receipt.json" in attempt.files:
            raise CorrectionContractProblem("component_work_finish_rank_requires_prebinding_stop")
    accepted = []
    for name in attempt.files:
        if not name.startswith("editorial/" + request.page_id + "/") or not name.endswith(".json"):
            continue
        value = attempt.read(name, manifested=True)[0]
        # These are the actual completed/failed phase formats. An expected
        # header or last invalid terminal in a failure archive is not acceptance.
        if (
            not isinstance(value, dict)
            or not {"header", "history", "payload"} <= value.keys()
            or "last_terminal" in value
            or "stop_kind" in value
        ):
            continue
        schema = value["header"].get("schema_version")
        packet = json.loads(value["history"][0]["content"])
        if schema == "EntrySource.v1" and "source_coverage_return_authority" in packet:
            reference = attempt.read(name, manifested=True)[1]
            native_authority = GuideArtifactBinding.model_validate_json(
                canonical_bytes(packet["source_coverage_return_authority"])
            )
            qualify_accepted_source_return(
                owner_inputs,
                native_authority,
                reference,
                roots=roots,
                library=owner_inputs.library,
                sources=sources,
                native_origins=owner_inputs.provenance.native_origins,
            )
            accepted.append(reference)
        elif request.kind == "public_selection_return" and schema in {"PublicSelectionProposal.v1", "PublicSelectionAssessment.v1"}:
            from pipeline.research.guide_owner_inputs import (
                authenticated_native_action,
                verify_native_producer,
            )

            phase = _completed_phase(attempt, name)
            verify_native_producer(attempt, phase)
            header = phase.artifact["header"]
            action, _ = authenticated_native_action(attempt, header["model_operation_id"], phase.artifact["history"])
            expected = "submit_public_selection" if schema == "PublicSelectionProposal.v1" else "submit_public_selection_check"
            if action.get("name") != expected or header["subject_id"] != request.page_id:
                raise CorrectionContractProblem("component_work_public_native_changed")
            raise CorrectionContractProblem("component_work_public_judgment_cannot_be_retried")
        elif request.kind == "caption_return" and schema == "CaptionResult.v1":
            from pipeline.research.guide_caption import qualify_caption_native
            from pipeline.research.guide_correction_inputs import LoadedCorrectionInputs

            if not isinstance(component_inputs, LoadedCorrectionInputs) or component_inputs.owner_inputs is not owner_inputs:
                raise CorrectionContractProblem("component_work_caption_inputs_required")
            qualify_caption_native(component_inputs, old.work_scope,
                source_phase=attempt.read(name, manifested=True)[1],
                authority_binding=attempt.read("correction/request.json", manifested=True)[1],
                roots=roots, library=owner_inputs.library)
            raise CorrectionContractProblem("component_work_caption_judgment_cannot_be_retried")
        elif retained_rank is None and request.kind == "rank_coverage_return" and schema in {
            "RankWarningDependencyProposal.v1",
            "RankWarningDependencyAssessment.v1",
        }:
            phase = _completed_phase(attempt, name)
            verify_native_producer(attempt, phase)
            action, _ = authenticated_native_action(
                attempt, phase.artifact["header"]["model_operation_id"], phase.artifact["history"]
            )
            native_request = attempt.read("model-operations/" + phase.artifact["header"]["model_operation_id"] + "/codex-request.json")[0]
            owner_judgment = schema == "RankWarningDependencyProposal.v1"
            terminal = (
                "submit_rank_warning_dependency_proposal"
                if owner_judgment
                else "submit_rank_warning_dependency_assessment"
            )
            role = request.page_id + ("-writer" if owner_judgment else "-review")
            if (
                action.get("name") != terminal
                or phase.artifact["header"]["subject_id"] != request.page_id
                or native_request.get("role") != role
                or native_request.get("run_id") != attempt.manifest["frozen"]["run_id"]
            ):
                raise CorrectionContractProblem("component_work_rank_judgment_producer_changed")
            raise CorrectionContractProblem("component_work_rank_judgment_cannot_be_retried")
    if isinstance(transition, ComponentFinishAcceptedSource):
        if (
            request.kind != "source_coverage_return"
            or accepted != [transition.source_phase]
            or transition.native_authority.root_id != attempt.root_id
            or transition.native_authority.path != "correction/request.json"
            or verify_artifact_binding(transition.native_authority, roots).value
            != old.model_dump(mode="json")
        ):
            raise CorrectionContractProblem("component_work_finish_native_producer_changed")
        # This first slice finishes a source judgment that stopped before any
        # downstream accepted public/planning/writing component. It never rewinds
        # or repeats later accepted work under a source-only permission.
        if any(
            name.startswith("editorial/" + request.page_id + "/guide-")
            and any(token in name for token in ("public-selection", "plan-", "draft-", "body-"))
            for name in attempt.files
        ):
            raise CorrectionContractProblem("component_work_finish_requires_preplanning_stop")
    elif not isinstance(transition, ComponentFinishAcceptedRank):
        successor = (
            attempt.read("correction/successor.json", manifested=True)[0]
            if "correction/successor.json" in attempt.files
            else None
        )
        if accepted or successor is not None and successor.get("owner_decision") == "accepted":
            raise CorrectionContractProblem("component_work_semantic_judgment_cannot_be_retried")
    from pipeline.research.guide_correction_runtime import implementation_retest_accounting

    accounting = implementation_retest_accounting(campaign_path, old.execution.child_run_id)
    used_actions = (
        json.loads((attempt.path / "sources/action-state.json").read_bytes()).get("attempts", 0)
        if (attempt.path / "sources/action-state.json").is_file()
        else 0
    )
    used_attempts = max(
        (
            json.loads(path.read_bytes()).get("attempts", 0)
            for path in (
                attempt.path / "sources/http-budget/state.json",
                attempt.path / "sources/acquisitions/state.json",
            )
            if path.is_file()
        ),
        default=0,
    )
    remaining_caps = {
        key: old.execution.configuration[key] - used
        for key, used in (
            ("codex_run_max_calls", accounting["used_calls"]),
            ("codex_run_max_tokens", accounting["used_tokens"]),
            ("source_max_actions", used_actions),
            ("source_max_attempts", used_attempts),
        )
    }
    if any(
        request.execution.configuration[key] > value or value < 0
        for key, value in remaining_caps.items()
    ):
        raise CorrectionContractProblem("component_work_transition_allocation_refreshed")
    roles = {
        key: max(0, limit - runtime.get("counters", {}).get(key, 0))
        for key, limit in claim["component_work"]["remaining_role_limits"].items()
    }
    return {
        "kind": transition.kind,
        "prior_claim_raw_sha256": prior_hash,
        "prior_claim_path": str(prior_path),
        "prior_attempt_manifest": transition.prior_attempt_manifest.model_dump(mode="json"),
        "prior_request_sha256": transition.prior_request_sha256,
        "prior_runtime_sha256": runtime_hash,
        "diagnosis_raw_sha256": transition.diagnosis.raw_sha256,
        "previous_public_pairs_remaining": claim["component_work"]["public_pairs_remaining"],
        "previous_deadline_unix": old.execution.absolute_deadline_unix,
        "accounting": accounting,
        "remaining_caps": remaining_caps,
        "remaining_role_limits": roles,
    }


def _validate_component_frontier(request: Any, auth: Any, *, campaign_path: Path,
        roots: Mapping[str, Path], owner_inputs: Any) -> None:
    """Keep the latest accepted work, using declared claims and hash-bound parents."""
    from hashlib import sha256

    from pipeline.research.guide_correction_contracts import (
        component_work_identity,
        parse_correction_request_json,
        parse_decision_successor_json,
    )
    from pipeline.research.guide_correction_inputs import _completed_phase, _Root
    from pipeline.research.guide_correction_runtime import _claim_directory
    from pipeline.research.guide_owner_inputs import (
        authenticated_native_action,
        parse_owner_input_state,
        verify_native_producer,
    )
    from pipeline.research.runtime import canonical_bytes

    directory = _claim_directory(campaign_path, request) / "component-work"
    current_id = component_work_identity(request)
    claims = []
    for path in directory.glob("*/claim.json"):
        old = parse_correction_request_json((path.parent / "request.json").read_bytes())
        claims.append((old.correction_ordinal, path.parent.name, path))
    if not claims:
        return
    last_position = max(position for position, _, _ in claims)
    own = next((position for position, identity, _ in claims if identity == current_id), None)
    if own is not None and own != last_position:
        raise CorrectionContractProblem("component_work_older_claim_cannot_resume")
    frontier = None
    partial = []
    for position, identity, path in sorted(claims):
        seen = set()
        while True:
            raw = path.read_bytes()
            key = sha256(raw).hexdigest()
            if key in seen:
                raise CorrectionContractProblem("component_work_frontier_claim_cycle")
            seen.add(key)
            following = directory / identity / "technical-transitions" / key / "claim.json"
            if not following.is_file():
                break
            path = following
        claim = json.loads(raw)
        old = parse_correction_request_json((path.parent / "request.json").read_bytes())
        output = Path(old.execution.output_path)
        if not (output / "run-manifest.json").is_file() or not (output / "runtime-state.json").is_file():
            if identity != current_id:
                partial.append(identity)
            continue
        root = _Root("frontier-" + old.execution.child_run_id, output)
        if (claim.get("binding", {}).get("request_sha256") != digest(old.model_dump(mode="json"))
                or root.manifest["frozen"].get("guide_correction_lineage", {}).get("claim_sha256") != digest(claim)):
            raise CorrectionContractProblem("component_work_frontier_claim_changed")
        state_path = root.manifest.get("guide_owner_input_states", {}).get(request.page_id)
        successor = (parse_decision_successor_json(canonical_bytes(root.read("correction/successor.json", manifested=True)[0]))
            if "correction/successor.json" in root.files else None)
        accepted = (successor is not None and successor.owner_decision == "accepted"
            and successor.request_sha256 == digest(old.model_dump(mode="json"))
            and successor.child_run_id == old.execution.child_run_id)
        if accepted and state_path in root.files:
            state = parse_owner_input_state(root.read(state_path, manifested=True)[0])
            if state.frozen_digest != root.manifest["frozen_digest"] or state.page_id != request.page_id:
                raise CorrectionContractProblem("component_work_frontier_state_changed")
            if old.kind == "public_selection_return":
                from pipeline.research.guide_public_selection_io import qualify_public_return_commit
                declared = {**roots, **{key: Path(value) for key,value in state.artifact_roots.items()}, root.root_id:root.path}
                committed = qualify_public_return_commit(owner_inputs,
                    root.read("correction/public-selection-return.json", manifested=True)[1],
                    roots=declared, library=owner_inputs.library)
                if committed.receipt.scope_sha256 != digest(old.work_scope.model_dump(mode="json")):
                    raise CorrectionContractProblem("component_work_public_component_not_committed")
            if old.kind == "public_assessment_return":
                from pipeline.research.guide_component_checkpoints import (
                    qualify_public_assessment_commit,
                )
                declared = {**roots, **{key: Path(value) for key, value in state.artifact_roots.items()}, root.root_id: root.path}
                committed = qualify_public_assessment_commit(owner_inputs,
                    root.read("correction/public-assessment-return.json", manifested=True)[1],
                    roots=declared, library=owner_inputs.library)
                if committed.receipt.scope_sha256 != digest(old.work_scope.model_dump(mode="json")):
                    raise CorrectionContractProblem("component_work_assessment_not_committed")
            if old.kind == "caption_return":
                reference = getattr(state, "authoring_output", None)
                receipt = root.read("correction/caption-return.json", manifested=True)[0]
                if (reference is None or Path(state.artifact_roots.get(reference.root_id, "")).resolve() != root.path.resolve()):
                    raise CorrectionContractProblem("component_work_caption_component_not_committed")
                authored, actual = root.read(reference.path, manifested=True)
                producer = authored.get("producer", {})
                if (actual.raw_sha256 != reference.raw_sha256 or digest(authored) != reference.canonical_payload_sha256
                        or authored.get("schema_version") != "guide_authoring_artifacts.v2"
                        or producer.get("prepared_caption") != receipt["prepared_caption"]
                        or producer.get("caption_phase") != receipt["caption_phase"]):
                    raise CorrectionContractProblem("component_work_caption_component_not_committed")
            frontier = (position, identity, root, state)
            continue
        completed = False
        for name in root.files:
            if not name.startswith("editorial/" + request.page_id + "/") or not name.endswith(".json"):
                continue
            value = root.read(name, manifested=True)[0]
            if (not isinstance(value, dict) or not {"header", "history", "payload"} <= value.keys()
                    or "last_terminal" in value or "stop_kind" in value):
                continue
            schema = value["header"].get("schema_version")
            expected = {"EntrySource.v1": "submit_entry_sources",
                "RankWarningDependencyProposal.v1": "submit_rank_warning_dependency_proposal",
                "RankWarningDependencyAssessment.v1": "submit_rank_warning_dependency_assessment",
                "CaptionResult.v1": "submit_guide_caption",
                "PublicSelectionProposal.v1": "submit_public_selection",
                "PublicSelectionAssessment.v1": "submit_public_selection_check"}.get(schema)
            if expected is None:
                continue
            phase = _completed_phase(root, name)
            verify_native_producer(root, phase)
            action, _ = authenticated_native_action(root, value["header"]["model_operation_id"], value["history"])
            if action.get("name") != expected or value["header"]["subject_id"] != request.page_id:
                raise CorrectionContractProblem("component_work_frontier_native_changed")
            completed = True
        if (accepted or completed) and identity != current_id:
            from pipeline.research.guide_component_checkpoints import assessment_covers_attempt
            if not assessment_covers_attempt(request, old, root, roots=roots):
                partial.append(identity)
    if partial:
        raise CorrectionContractProblem("component_work_prior_native_needs_completion")
    # Exact recovery/explicit technical transition owns its existing slot. Its
    # separate validator forbids reasking accepted source/rank judgments.
    if own is not None:
        return
    if frontier is None:
        return
    _, _, latest, state = frontier
    target_hash = latest.manifest_binding.raw_sha256
    manifest = verify_artifact_binding(request.parent_manifest, roots).value
    parent_hash = request.parent_manifest.raw_sha256
    visited = set()
    while parent_hash != target_hash:
        if parent_hash in visited:
            raise CorrectionContractProblem("component_work_parent_cycle")
        visited.add(parent_hash)
        frozen = manifest["frozen"]
        declared = [frozen[key] for key in ("guide_correction_lineage", "guide_selection_resume_lineage", "guide_entry_prefix_lineage")
            if key in frozen]
        lineage = declared[0] if len(declared) == 1 else None
        known = {"guide_correction_lineage.v1", *{f"guide_selection_resume_lineage.v{i}" for i in range(1, 7)},
            *{f"guide_entry_prefix_lineage.v{i}" for i in range(1, 5)}}
        if not isinstance(lineage, dict) or lineage.get("schema_version") not in known or lineage.get("page_id") != request.page_id:
            raise CorrectionContractProblem("component_work_parent_drops_accepted_component")
        wanted = lineage.get("parent_manifest_raw_sha256")
        wanted_run = lineage.get("parent_run_id")
        candidates = {}
        for root_id, root_path in roots.items():
            candidate_path = Path(root_path) / "run-manifest.json"
            if not candidate_path.is_file():
                continue
            data = candidate_path.read_bytes()
            if sha256(data).hexdigest() == wanted:
                candidates[Path(root_path).resolve()] = (root_id, json.loads(data))
        if len(candidates) != 1:
            raise CorrectionContractProblem("component_work_parent_ancestry_unselected")
        path, (root_id, manifest) = next(iter(candidates.items()))
        ancestor = _Root(root_id, path)
        if ancestor.manifest["frozen"].get("run_id") != wanted_run:
            raise CorrectionContractProblem("component_work_parent_ancestry_changed")
        parent_hash = wanted
    if state.entries.source_packet.get("source_coverage_return") is not None:
        expected = digest(state.entries.source_packet["source_coverage_return"])
        receipt = owner_inputs.entries.source_packet.get("source_coverage_return")
        found = False
        while isinstance(receipt, dict):
            if digest(receipt) == expected:
                found = True
                break
            receipt = receipt.get("previous")
        if not found:
            raise CorrectionContractProblem("component_work_parent_lost_source_successor")
    if state.rank_derivation is not None:
        current = owner_inputs.provenance.rank_derivation if owner_inputs.provenance is not None else None
        if current != state.rank_derivation:
            raise CorrectionContractProblem("component_work_parent_lost_rank_successor")

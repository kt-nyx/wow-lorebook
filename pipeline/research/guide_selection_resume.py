"""Resume verified entries or selected structure at their unfinished owner.

Research, roster and cast are immutable retained inputs. The new run owns only
the normal selection and downstream phases, sharing the original allocation.
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from pipeline.research.guide_correction_contracts import (
    SHA256,
    CorrectionModel,
    GuideArtifactBinding,
    GuideCorrectionExecution,
    Text,
    verify_artifact_binding,
)
from pipeline.research.runtime import ResearchRuntimeError, atomic_json, digest, run_lock


class SelectionResumeRequest(CorrectionModel):
    schema_version: Literal["guide_selection_resume_request.v1"] = "guide_selection_resume_request.v1"
    parent_manifest: GuideArtifactBinding
    page_id: Text
    owner_snapshot_sha256: SHA256
    source_bindings_sha256: SHA256
    owner_approval: GuideArtifactBinding
    independent_review: GuideArtifactBinding
    execution: GuideCorrectionExecution


class SelectionResumeRequestV2(SelectionResumeRequest):
    """Accepted selected structure, with public selection still unfinished."""

    schema_version: Literal["guide_selection_resume_request.v2"] = "guide_selection_resume_request.v2"  # type: ignore[assignment]
    next_owner: Literal["public_selection"]
    accepted_selection: GuideArtifactBinding
    failed_public_selection: GuideArtifactBinding


class SelectionResumeRequestV3(SelectionResumeRequestV2):
    """An explicit source-owner return before a fresh accountable selection."""

    schema_version: Literal["guide_selection_resume_request.v3"] = "guide_selection_resume_request.v3"  # type: ignore[assignment]
    next_owner: Literal["source_coverage"]  # type: ignore[assignment]
    accepted_entries: GuideArtifactBinding
    coverage_keys: list[Text]


class SelectionResumeRequestV4(SelectionResumeRequestV3):
    """Scoped reconsideration of provisional story importance and its old question."""

    schema_version: Literal["guide_selection_resume_request.v4"] = "guide_selection_resume_request.v4"  # type: ignore[assignment]
    next_owner: Literal["source_reconciliation"]  # type: ignore[assignment]
    accepted_selection_proposal: GuideArtifactBinding
    story_requiredness_keys: list[Text]
    question_relevance_keys: list[Text]


class SelectionResumeRequestV5(SelectionResumeRequest):
    """Spend the one remaining semantic revision after a checked proposal."""

    schema_version: Literal["guide_selection_resume_request.v5"] = "guide_selection_resume_request.v5"  # type: ignore[assignment]
    next_owner: Literal["public_selection"]
    accepted_selection: GuideArtifactBinding
    prior_public_proposal: GuideArtifactBinding
    prior_public_assessment: GuideArtifactBinding
    allocation_manifest: GuideArtifactBinding
    semantic_revision_pairs: Literal[1] = 1


class SelectionResumeRequestV6(SelectionResumeRequestV5):
    """One separately approved final pair after two authenticated revise pairs."""

    schema_version: Literal["guide_selection_resume_request.v6"] = "guide_selection_resume_request.v6"  # type: ignore[assignment]
    final_revision_amendment: Literal[True]


def selection_resume_version(request: SelectionResumeRequest) -> str:
    return "v6" if isinstance(request, SelectionResumeRequestV6) else "v5" if isinstance(request, SelectionResumeRequestV5) else "v4" if isinstance(request, SelectionResumeRequestV4) else "v3" if isinstance(request, SelectionResumeRequestV3) else "v2" if isinstance(request, SelectionResumeRequestV2) else "v1"


def selection_resume_boundary(request: SelectionResumeRequest) -> dict[str, Any]:
    if isinstance(request, SelectionResumeRequestV5):
        return {"next_owner": request.next_owner, "accepted_selection": request.accepted_selection.model_dump(mode="json"),
            "prior_public_proposal": request.prior_public_proposal.model_dump(mode="json"),
            "prior_public_assessment": request.prior_public_assessment.model_dump(mode="json"),
            "allocation_manifest": request.allocation_manifest.model_dump(mode="json"),
            "semantic_revision_pairs": request.semantic_revision_pairs,
            **({"final_revision_amendment": True} if isinstance(request, SelectionResumeRequestV6) else {})}
    if not isinstance(request, SelectionResumeRequestV2):
        return {}
    fields = {"next_owner": request.next_owner, "accepted_selection": request.accepted_selection.model_dump(mode="json"),
        "failed_public_selection": request.failed_public_selection.model_dump(mode="json")}
    if isinstance(request, SelectionResumeRequestV3):
        fields.update(accepted_entries=request.accepted_entries.model_dump(mode="json"), coverage_keys=list(request.coverage_keys))
    if isinstance(request, SelectionResumeRequestV4):
        fields.update(accepted_selection_proposal=request.accepted_selection_proposal.model_dump(mode="json"),
            story_requiredness_keys=request.story_requiredness_keys, question_relevance_keys=request.question_relevance_keys)
    return fields


def parse_selection_resume_request(value: dict[str, Any]) -> SelectionResumeRequest:
    if value.get("schema_version") == "guide_selection_resume_request.v6":
        return SelectionResumeRequestV6.model_validate(value)
    if value.get("schema_version") == "guide_selection_resume_request.v5":
        return SelectionResumeRequestV5.model_validate(value)
    if value.get("schema_version") == "guide_selection_resume_request.v4":
        return SelectionResumeRequestV4.model_validate(value)
    if value.get("schema_version") == "guide_selection_resume_request.v3":
        return SelectionResumeRequestV3.model_validate(value)
    if value.get("schema_version") == "guide_selection_resume_request.v2":
        return SelectionResumeRequestV2.model_validate(value)
    return SelectionResumeRequest.model_validate(value)


def selection_resume_request_scope(request: SelectionResumeRequest) -> str:
    return digest(request.model_dump(mode="json", exclude={"independent_review"}))


class SelectionResumeReview(CorrectionModel):
    schema_version: Literal["guide_selection_resume_review.v1"] = "guide_selection_resume_review.v1"
    request_scope_sha256: SHA256
    reviewer_id: Text
    approved: Literal[True]
    publication_approval: Literal[False] = False
    reason: Text


@dataclass(frozen=True)
class SelectionResumeBootstrap:
    page_id: str
    child_run_id: str
    output_path: Path
    configuration_sha256: str
    absolute_deadline_unix: float
    remaining_role_limits: dict[str, int]
    lineage: dict[str, Any]

    def verify(self, directory: Path, run_id: str, configuration: Any) -> None:
        if (directory.resolve() != self.output_path.resolve() or run_id != self.child_run_id
                or digest(dict(configuration)) != self.configuration_sha256):
            raise ValueError("Selection continuation bootstrap changed")


def load_selection_resume(parent_root: Path, page_id: str, *, seed_root: Path,
                          next_owner: Literal["selection", "public_selection", "source_coverage", "source_reconciliation"] = "selection",
                          review_revision: bool = False, final_amendment: bool = False) -> Any:
    """Use the common cold loader, without inventing a correction or prefix."""
    from pipeline.research.guide_correction_inputs import load_parent_inputs

    if final_amendment and not review_revision:
        raise ValueError("A final amendment requires its authenticated exhausted review boundary")
    if next_owner in {"public_selection", "source_coverage", "source_reconciliation"}:
        from pipeline.research.archive_read_context import archive_read_bytes

        parent_state = json.loads(archive_read_bytes(Path(parent_root) / "runtime-state.json"))
        if parent_state.get("state") not in {"complete", "incomplete", "preview_ready", "superseded"}:
            raise ValueError("Public-selection continuation requires a terminal ordinary parent")
    loaded = load_parent_inputs(parent_root, page_id, seed_root=seed_root)
    owner = loaded.owner_inputs
    manifest = verify_artifact_binding(loaded.parent_manifest, loaded.artifact_roots).value
    state = json.loads((loaded.parent_root / "runtime-state.json").read_bytes())
    unfinished = any(value is not None for value in (loaded.plan_proposal, loaded.prepared_plan,
        loaded.raw_draft, loaded.bound_prose, loaded.prepared_draft, loaded.source_review))
    missing_owner = owner is None or not loaded.basis.ready or owner.provenance is None
    selected = (loaded.selection is not None or (owner is not None and
        (owner.selection is not None or owner.selection_proposal is not None)))
    if next_owner not in {"selection", "public_selection", "source_coverage", "source_reconciliation"}:
        raise ValueError("Unknown selection continuation boundary")
    if (state.get("state") not in {"complete", "incomplete", "preview_ready", "superseded"}
            or missing_owner or unfinished or (next_owner == "selection" and selected)):
        raise ValueError("Selection continuation requires terminal accepted entries before first selection")
    if (not review_revision and any(key in manifest["frozen"] for key in (
            "guide_correction_lineage", "guide_entry_prefix_lineage", "guide_selection_resume_lineage"))):
        raise ValueError("First-selection continuation requires its original ordinary allocation owner")
    owner.validate()
    if owner.basis != loaded.basis or owner.entries != loaded.entries:
        raise ValueError("Selection continuation differs from the qualified complete owner")
    if next_owner in {"public_selection", "source_coverage", "source_reconciliation"}:
        if (loaded.selection is None or owner.selection != loaded.selection
                or owner.selection_proposal is None or owner.provenance.producers.selection is None
                or owner.provenance.producers.selection_proposal is None or loaded.entries.gaps):
            raise ValueError("Public-selection continuation requires the exact accepted selected structure")
        if review_revision:
            if next_owner != "public_selection":
                raise ValueError("A checked public revision cannot reopen another owner")
            _public_revision_boundary(loaded, final_amendment=final_amendment)
            _selection_resume_allocation_root(loaded, final_amendment=final_amendment)
        else:
            _public_selection_boundary(loaded)
    return loaded


def _public_selection_boundary(loaded: Any) -> tuple[GuideArtifactBinding, GuideArtifactBinding]:
    """Bind accepted selection and an authenticated rejected request, never its decision."""
    from pipeline.research.guide_correction_inputs import _Root
    from pipeline.research.guide_delivery import history_original_records, original_delivery_receipt
    from pipeline.research.guide_owner_inputs import authenticated_native_action
    from pipeline.research.guide_public_selection_io import public_selection_assignment_from_owner
    from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions

    root = _Root(loaded.parent_manifest.root_id, loaded.parent_root)
    relative = f"editorial/{loaded.page_id}/"
    forbidden = {"PublicSelectionProposal.v1", "PublicSelectionAssessment.v1", "GuidePlanProposalV2.v1",
        "PlanProposal.v1", "CaptionResult.v1", "GuideBodyDraft.v1", "AuthorDraft.v1",
        "GuideSourceReview.v1", "GuideReaderReview.v1"}
    for path in root.files:
        if not path.startswith(relative) or not path.endswith(".json"):
            continue
        value, _ = root.read(path, manifested=True)
        if (isinstance(value, dict) and (value.get("schema_version") in {
                "guide_public_selection.v1", "guide_public_selection_producers.v1", "guide_authoring_artifacts.v1",
                "guide_authoring_artifacts.v2"} or value.get("header", {}).get("schema_version") in forbidden)):
            raise ValueError("Public-selection continuation cannot discard later accepted work")
    failed, failed_ref = root.read(relative + "guide-public-selection-failed.json", manifested=True)
    packet = failed["phase_packet"]
    if (failed.get("frozen_digest") != root.manifest["frozen_digest"]
            or failed.get("input_digest") != digest({"packet": packet, "prior_history": None,
                "authorized_registry_corrections": None})
            or failed.get("terminal") != "submit_public_selection"
            or failed.get("stop_kind") != "phase_allowance" or failed.get("source_reads")
            or packet.get("envelope", {}).get("page_id") != loaded.page_id
            or not isinstance(failed.get("last_terminal"), dict)):
        raise ValueError("Public-selection continuation lacks its known rejected boundary")
    terminal = failed["last_terminal"]
    action, _ = authenticated_native_action(root, terminal["operation_id"], failed["history"])
    if (action.get("name") != failed["terminal"] or action.get("arguments") != terminal.get("arguments")
            or failed.get("original_delivery") != original_delivery_receipt(history_original_records(failed["history"]))):
        raise ValueError("Public-selection failure differs from its actual native request")
    owner = loaded.owner_inputs
    basis = authoring_basis_with_entry_dispositions(owner.basis, owner.selection_proposal.questions,
        library=loaded.library, offered_evidence_ids=set(owner.authorized_original_ids),
        entries=owner.entries, selection=owner.selection)
    expected = public_selection_assignment_from_owner(owner, basis=basis, selection=owner.selection,
        library=loaded.library)
    expected_packet = expected.model_dump(mode="json", exclude={"source_records"})
    if any(packet.get(name) != value for name, value in expected_packet.items()):
        raise ValueError("Public-selection failure belongs to another qualified assignment")
    selection = loaded.owner_inputs.provenance.producers.selection
    if verify_artifact_binding(selection, loaded.artifact_roots).value != loaded.selection.model_dump(mode="json"):
        raise ValueError("Public-selection continuation changed its accepted selection binding")
    return selection, failed_ref


def _public_revision_boundary(loaded: Any, *, final_amendment: bool = False) -> tuple[GuideArtifactBinding, GuideArtifactBinding, Any]:
    """An authenticated revise verdict is feedback, never accepted public meaning."""
    from pipeline.research.guide_correction_inputs import _Root
    from pipeline.research.guide_public_selection_io import (
        public_selection_assignment_from_owner,
        public_selection_context_from_owner,
        qualify_public_selection_review,
    )
    from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions

    root = _Root(loaded.parent_manifest.root_id, loaded.parent_root)
    relative = f"editorial/{loaded.page_id}/"
    forbidden = {"GuidePlanProposalV2.v1", "PlanProposal.v1", "CaptionResult.v1", "GuideBodyDraft.v1",
        "AuthorDraft.v1", "GuideSourceReview.v1", "GuideReaderReview.v1"}
    first_pair = [relative + "guide-public-selection.json", relative + "guide-public-selection-check.json"]
    revised_pair = [relative + "guide-public-selection-revision-1.json", relative + "guide-public-selection-revision-1-check.json"]
    lineage = root.manifest["frozen"].get("guide_selection_resume_lineage", {})
    inherited_first = final_amendment and lineage.get("schema_version") == "guide_selection_resume_lineage.v5"
    pair = revised_pair if final_amendment else first_pair
    expected_pairs = pair if not final_amendment or inherited_first else [*first_pair, *revised_pair]
    native_pairs = []
    for path in root.files:
        if not path.startswith(relative) or not path.endswith(".json"):
            continue
        value, _ = root.read(path, manifested=True)
        if not isinstance(value, dict):
            continue
        header = value.get("header", {}).get("schema_version")
        if (value.get("schema_version") in {"guide_public_selection.v1", "guide_public_selection_producers.v1",
                "guide_authoring_artifacts.v1", "guide_authoring_artifacts.v2"} or header in forbidden):
            raise ValueError("Public revision cannot discard accepted public meaning or writing")
        if not final_amendment and path.startswith(relative + "guide-public-selection-revision"):
            raise ValueError("Public selection already spent its semantic revision pair")
        if header in {"PublicSelectionProposal.v1", "PublicSelectionAssessment.v1"}:
            native_pairs.append(path)
    if set(native_pairs) != set(expected_pairs) or len(native_pairs) != len(expected_pairs):
        raise ValueError("Public revision requires its exact prior native proposal/check pairs")
    owner = loaded.owner_inputs
    basis = authoring_basis_with_entry_dispositions(owner.basis, owner.selection_proposal.questions,
        library=loaded.library, offered_evidence_ids=set(owner.authorized_original_ids),
        entries=owner.entries, selection=owner.selection)
    assignment = public_selection_assignment_from_owner(owner, basis=basis, selection=owner.selection,
        library=loaded.library)
    review_context = ({"current_selection_context": public_selection_context_from_owner(owner,
        selection=owner.selection)} if final_amendment else {})
    if final_amendment:
        if inherited_first:
            prior = parse_selection_resume_request(root.read("selection-resume/request.json", manifested=True)[0])
            if type(prior) is not SelectionResumeRequestV5:
                raise ValueError("Final amendment requires the exact first revision predecessor")
            earlier_refs = prior.prior_public_proposal, prior.prior_public_assessment
        else:
            earlier_refs = tuple(root.read(path, manifested=True)[1] for path in first_pair)
        _, earlier_check = qualify_public_selection_review(*earlier_refs, assignment=assignment,
            library=loaded.library, roots=loaded.artifact_roots, **review_context)
        if earlier_check.disposition != "revise" or not earlier_check.source_authorities_compatible:
            raise ValueError("Final amendment requires two compatible revise pairs")
    proposal_ref, assessment_ref = (root.read(path, manifested=True)[1] for path in pair)
    feedback = qualify_public_selection_review(proposal_ref, assessment_ref, assignment=assignment,
        library=loaded.library, roots=loaded.artifact_roots, **review_context)
    proposal, assessment = feedback
    if assessment.disposition != "revise" or not assessment.source_authorities_compatible:
        raise ValueError("Public revision requires a compatible revise verdict; source blocks need their owner")
    selected = owner.provenance.producers.selection
    if selected is None or verify_artifact_binding(selected, loaded.artifact_roots).value != loaded.selection.model_dump(mode="json"):
        raise ValueError("Public revision changed its exact accepted selected structure")
    return proposal_ref, assessment_ref, feedback


def _selection_resume_allocation_root(loaded: Any, expected: GuideArtifactBinding | None = None, *,
        final_amendment: bool = False) -> Any:
    """Follow exact existing family manifests back to its original ordinary pool."""
    from types import SimpleNamespace

    from pipeline.research.guide_correction_inputs import _Root

    root = _Root(loaded.parent_manifest.root_id, loaded.parent_root)
    seen = set()
    while ("guide_selection_resume_lineage" in root.manifest["frozen"]
            or (final_amendment and "guide_entry_prefix_lineage" in root.manifest["frozen"])):
        if root.manifest_binding.raw_sha256 in seen:
            raise ValueError("Selection continuation ancestry contains a cycle")
        seen.add(root.manifest_binding.raw_sha256)
        if "guide_entry_prefix_lineage" in root.manifest["frozen"]:
            from pipeline.research.guide_entry_prefix_service import parse_entry_prefix_request

            lineage = root.manifest["frozen"]["guide_entry_prefix_lineage"]
            raw = root.read("entry-prefix/request.json", manifested=True)[0]
            claim = root.read("entry-prefix/claim.json", manifested=True)[0]
            prior = parse_entry_prefix_request(raw)
            version = prior.schema_version.rsplit(".", 1)[1]
            if (lineage.get("schema_version") != "guide_entry_prefix_lineage." + version
                    or claim.get("schema_version") != "guide_entry_prefix_claim." + version
                    or lineage.get("request_sha256") != digest(raw) or claim.get("request_sha256") != digest(raw)
                    or lineage.get("claim_sha256") != digest(claim)
                    or lineage.get("page_id") != loaded.page_id or prior.page_id != loaded.page_id
                    or claim.get("page_id") != loaded.page_id
                    or prior.execution.child_run_id != root.manifest["frozen"]["run_id"]
                    or claim.get("child_run_id") != prior.execution.child_run_id
                    or Path(prior.execution.output_path).resolve() != root.path.resolve()
                    or claim.get("output_path") != str(root.path)
                    or lineage.get("parent_manifest_raw_sha256") != prior.parent_manifest.raw_sha256
                    or claim.get("parent_manifest_sha256") != prior.parent_manifest.raw_sha256):
                raise ValueError("Final amendment changed its exact entry-prefix allocation ancestry")
            parent = _Root(prior.parent_manifest.root_id, loaded.artifact_roots[prior.parent_manifest.root_id])
            if parent.manifest_binding != prior.parent_manifest:
                raise ValueError("Final amendment changed its bound entry-prefix predecessor")
            root = parent
            continue
        lineage = root.manifest["frozen"]["guide_selection_resume_lineage"]
        raw = root.read("selection-resume/request.json", manifested=True)[0]
        claim = root.read("selection-resume/claim.json", manifested=True)[0]
        prior = parse_selection_resume_request(raw)
        if isinstance(prior, SelectionResumeRequestV6) or (isinstance(prior, SelectionResumeRequestV5) and not final_amendment):
            raise ValueError("Public selection already spent its semantic revision pair")
        version = selection_resume_version(prior)
        if (lineage.get("schema_version") != "guide_selection_resume_lineage." + version
                or claim.get("schema_version") != "guide_selection_resume_claim." + version
                or lineage.get("request_sha256") != digest(raw) or lineage.get("claim_sha256") != digest(claim)
                or claim.get("request_sha256") != digest(raw)
                or prior.page_id != loaded.page_id or lineage.get("page_id") != loaded.page_id
                or prior.execution.child_run_id != root.manifest["frozen"]["run_id"]
                or Path(prior.execution.output_path).resolve() != root.path.resolve()
                or claim.get("child_run_id") != prior.execution.child_run_id
                or claim.get("parent_manifest_sha256") != prior.parent_manifest.raw_sha256
                or lineage.get("parent_manifest_raw_sha256") != prior.parent_manifest.raw_sha256
                or any(lineage.get(key) != value or claim.get(key) != value
                    for key, value in selection_resume_boundary(prior).items())):
            raise ValueError("Selection continuation changed its exact allocation ancestry")
        parent = _Root(prior.parent_manifest.root_id, loaded.artifact_roots[prior.parent_manifest.root_id])
        if parent.manifest_binding != prior.parent_manifest:
            raise ValueError("Selection continuation changed its bound ordinary predecessor")
        root = parent
    if any(name in root.manifest["frozen"] for name in ("guide_correction_lineage", "guide_entry_prefix_lineage")):
        raise ValueError("Public revision needs the original ordinary selection allocation")
    if expected is not None and expected != root.manifest_binding:
        raise ValueError("Public revision changed its exact original allocation manifest")
    return SimpleNamespace(parent_root=root.path, parent_manifest=root.manifest_binding,
        parent_run_id=root.manifest["frozen"]["run_id"], page_id=loaded.page_id, campaign_id=loaded.campaign_id)


def _selection_resume_allocation(request: SelectionResumeRequest, loaded: Any, campaign_path: Path) -> dict[str, Any]:
    from pipeline.research.guide_entry_prefix_service import entry_prefix_allocation

    origin = _selection_resume_allocation_root(loaded, request.allocation_manifest,
        final_amendment=isinstance(request, SelectionResumeRequestV6)) if isinstance(request, SelectionResumeRequestV5) else loaded
    allocation = entry_prefix_allocation(origin, campaign_path, child_run_id=request.execution.child_run_id)
    if isinstance(request, SelectionResumeRequestV5) and (allocation["linked_roots"].get(loaded.parent_run_id)
            != str(loaded.parent_root)):
        raise ValueError("Public revision predecessor lacks its original admitted allocation membership")
    return allocation


def _selection_resume_claim_directory(request: SelectionResumeRequest, loaded: Any, campaign_path: Path) -> Path:
    origin = _selection_resume_allocation_root(loaded, request.allocation_manifest,
        final_amendment=isinstance(request, SelectionResumeRequestV6)) if isinstance(request, SelectionResumeRequestV5) else loaded
    path = campaign_path.parent / "guide-selection-resume-admissions" / origin.parent_manifest.raw_sha256 / loaded.page_id
    if isinstance(request, SelectionResumeRequestV6):
        return path / "public-final-amendment"
    if isinstance(request, SelectionResumeRequestV5):
        return path / "public-revisions" / loaded.parent_manifest.raw_sha256
    return path / request.execution.child_run_id


def _validate_request(request: SelectionResumeRequest, loaded: Any, roots: dict[str, Path],
                      campaign_path: Path, *, now: float) -> dict[str, Any]:
    from pipeline.research.stage import ResearchConfiguration

    owner = loaded.owner_inputs
    owner.validate()
    parent = verify_artifact_binding(request.parent_manifest, roots).value
    if (request.parent_manifest != loaded.parent_manifest or request.page_id != loaded.page_id
            or request.owner_snapshot_sha256 != owner.snapshot_sha256
            or request.source_bindings_sha256 != digest(loaded.source_bindings.model_dump(mode="json"))):
        raise ValueError("Selection continuation request changed its qualified owner or source bindings")
    if isinstance(request, (SelectionResumeRequestV2, SelectionResumeRequestV5)):
        from pipeline.research.guide_quality_policy import GUIDE_QUALITY_POLICY

        if parent["frozen"].get("guide_quality_policy") != GUIDE_QUALITY_POLICY:
            raise ValueError("Public-selection continuation requires its recorded guide-quality contract")
        if isinstance(request, SelectionResumeRequestV5):
            proposal, assessment, _ = _public_revision_boundary(loaded,
                final_amendment=isinstance(request, SelectionResumeRequestV6))
            if (request.accepted_selection != owner.provenance.producers.selection
                    or request.prior_public_proposal != proposal or request.prior_public_assessment != assessment):
                raise ValueError("Public revision changed its exact accepted selection or review boundary")
        else:
            selection, failure = _public_selection_boundary(loaded)
            if request.accepted_selection != selection or request.failed_public_selection != failure:
                raise ValueError("Public-selection continuation changed its exact accepted or failed boundary")
    if isinstance(request, SelectionResumeRequestV3):
        inventory = loaded.entries.candidate_inventory or loaded.basis.inventory
        keys = tuple(row.proposal.key for row in inventory.coverage if row.proposal.required and row.proposal.status == "gap")
        if ((not keys and not isinstance(request, SelectionResumeRequestV4)) or request.coverage_keys != list(keys)
                or len(set(request.coverage_keys)) != len(request.coverage_keys)
                or request.accepted_entries != owner.provenance.producers.entries):
            raise ValueError("Source-coverage continuation changed its exact required obligations or entries")
    if isinstance(request, SelectionResumeRequestV4):
        from pipeline.research.guide_entries import entry_source_reconciliation_scope

        scope = entry_source_reconciliation_scope(loaded.entries,
            prior_selection_questions=owner.selection_proposal.questions)
        if (not request.story_requiredness_keys
                or request.story_requiredness_keys != scope["story_requiredness_keys"]
                or request.question_relevance_keys != scope["question_relevance_keys"]
                or request.accepted_selection_proposal != owner.provenance.producers.selection_proposal):
            raise ValueError("Source reconciliation changed its provisional story or question scope")
    for binding in (request.owner_approval, request.independent_review):
        if binding.root_id != "authorization":
            raise ValueError("Selection continuation requires explicit authorization artifacts")
    approval = verify_artifact_binding(request.owner_approval, roots).value
    if (approval.get("schema_version") != "owner_cycle_design_authorization.v1"
            or approval.get("scope") != "current editorial/completeness/recovery cycle only"
            or approval.get("publication_approval") is not False
            or "preserve evidence and accounting" not in approval.get("retained_restrictions", [])):
        raise ValueError("Selection continuation lacks the recorded cycle authorization")
    if isinstance(request, (SelectionResumeRequestV2, SelectionResumeRequestV5)) and approval.get("next_owner") != request.next_owner:
        raise ValueError("Public-selection continuation requires its explicit owner authorization")
    if isinstance(request, SelectionResumeRequestV3) and approval.get("coverage_keys") != list(request.coverage_keys):
        raise ValueError("Source-coverage continuation requires exact scoped owner authorization")
    if isinstance(request, SelectionResumeRequestV4) and any(approval.get(name) != getattr(request, name)
            for name in ("story_requiredness_keys", "question_relevance_keys")):
        raise ValueError("Source reconciliation requires exact editorial owner authorization")
    if isinstance(request, SelectionResumeRequestV5) and approval.get("semantic_revision_pairs") != 1:
        raise ValueError("Public revision requires explicit one-pair owner authorization")
    if isinstance(request, SelectionResumeRequestV6) and approval.get("final_revision_amendment") is not True:
        raise ValueError("Final public revision requires its explicit separately reviewed owner amendment")
    review = SelectionResumeReview.model_validate(verify_artifact_binding(request.independent_review, roots).value)
    if review.request_scope_sha256 != selection_resume_request_scope(request):
        raise ValueError("Selection continuation review belongs to another request")
    execution = request.execution
    config = ResearchConfiguration.from_record(execution.configuration)
    origin = _selection_resume_allocation_root(loaded, request.allocation_manifest,
        final_amendment=isinstance(request, SelectionResumeRequestV6)) if isinstance(request, SelectionResumeRequestV5) else None
    allocation_parent = verify_artifact_binding(origin.parent_manifest, loaded.artifact_roots).value if origin else parent
    prior = ResearchConfiguration.from_record(allocation_parent["frozen"]["configuration"])
    gazetteer = getattr(config, "aag_gazetteer_selection", None)
    if gazetteer != getattr(prior, "aag_gazetteer_selection", None) or gazetteer != parent["frozen"].get("aag_gazetteer_selection"):
        raise ValueError("Selection continuation must retain the original Gazetteer selection")
    if gazetteer is not None and str(campaign_path.resolve()) != parent["frozen"]["aag_gazetteer_ledger"]:
        raise ValueError("Selection continuation requires the same Gazetteer campaign file")
    if config.publication_format != "guide-v2" or config.compare_direct:
        raise ValueError("Selection continuation requires the normal complete guide route")
    budget_fields = {"codex_run_max_calls", "codex_run_max_tokens", "source_max_actions", "source_max_attempts"}
    if any(value != asdict(prior)[name] for name, value in asdict(config).items()
            if name not in budget_fields | {"deadline_seconds"}) or config.deadline_seconds > prior.deadline_seconds:
        raise ValueError("Selection continuation cannot change original route or source permissions")
    campaign = json.loads(campaign_path.read_bytes())
    if (loaded.campaign_id != execution.campaign_id or (campaign["campaign_id"], campaign["max_calls"], campaign["max_tokens"])
            != (execution.campaign_id, execution.campaign_max_calls, execution.campaign_max_tokens)):
        raise ValueError("Selection continuation campaign changed")
    if (campaign.get("blocked") or any(row["status"] == "active" for key, row in campaign["runs"].items()
            if key != execution.child_run_id) or any(op["status"] in {"dispatched", "outcome_unknown"}
            for op in campaign["operations"].values())):
        raise ResearchRuntimeError("Selection continuation requires a settled serial campaign")
    if not 0 < execution.absolute_deadline_unix - now <= config.deadline_seconds:
        raise ValueError("Selection continuation requires one finite new deadline")
    if isinstance(request, SelectionResumeRequestV5):
        state = json.loads((loaded.parent_root / "runtime-state.json").read_bytes())
        if execution.absolute_deadline_unix != state["deadline"]:
            raise ValueError("Public revision cannot renew its predecessor deadline")
    output = Path(execution.output_path).resolve()
    if output.name != execution.child_run_id or any(output.is_relative_to(root.resolve()) or root.resolve().is_relative_to(output)
            for root in roots.values()):
        raise ValueError("Selection continuation output overlaps retained inputs or authority")
    if isinstance(request, SelectionResumeRequestV5):
        claim_path = _selection_resume_claim_directory(request, loaded, campaign_path) / "claim.json"
        if claim_path.is_file():
            admitted = json.loads(claim_path.read_bytes())
            if admitted.get("child_run_id") != execution.child_run_id or admitted.get("request_sha256") != digest(request.model_dump(mode="json")):
                raise ValueError("This checked predecessor already claimed its one semantic revision")
    allocation = _selection_resume_allocation(request, loaded, campaign_path)
    if any(execution.configuration[name] > limit for name, limit in allocation["remaining"].items()):
        raise ValueError("Selection continuation replenishes the original allocation")
    return allocation


def _downstream(run: Any, loaded: Any, *, next_owner: str = "selection", public_selection_feedback: Any = None) -> dict[str, Any]:
    from pipeline.research.guide_authoring_artifacts import record_stage_failure
    from pipeline.research.guide_entries import (
        character_metadata_proofs,
        reconcile_entry_source_coverage,
        selection_phase,
    )
    from pipeline.research.guide_owner_inputs import (
        owner_state,
        persist_current_owner_inputs,
        verified_current_owner_inputs,
    )
    from pipeline.research.guide_workflow import (
        authoring_basis_with_entry_dispositions,
        compose_guide,
    )

    owner, basis, entries, page = loaded.owner_inputs, loaded.basis, loaded.entries, loaded.page_id
    report = {"schema_version": "guide_preview_report.v3", "route": "saved-owner-selection-continuation",
        "operation": "guide_generation", "catalog_state": "not_assembled", "run_id": run.run_id,
        "complete": False, "human_approval": False, "pages": {}, "frozen_digest": run.manifest["frozen_digest"],
        "backend": "codex_subscription", "normal_discovery_run": False, "initial_research_rerun": False,
        "lineage": run.manifest["frozen"]["guide_selection_resume_lineage"]}
    row: dict[str, Any] = {}
    try:
        run.guide_output_stage = next_owner
        prepared_aag = None
        if run.manifest["frozen"].get("aag_gazetteer_selection") is not None:
            from pipeline.aag.gazetteer_guide import check_children, import_component

            prepared_aag = import_component(run, loaded)
            check_children(run, page, list(loaded.child_guides))
        # This exact unchanged copy is not a new native entry producer. The
        # existing owner persistence preserves the explicitly declared parent.
        original_entries = verify_artifact_binding(owner.provenance.producers.entries, owner.artifact_roots).value
        if next_owner not in {"source_coverage", "source_reconciliation"}:
            run.save(f"editorial/{page}/guide-entries.json", original_entries)
        run.save(f"editorial/{page}/guide-child-metadata.json", {
            "child_guides": [asdict(child) for child in loaded.child_guides],
            "evidence_ids": sorted(entries.source_packet.get("child_type_evidence_ids", ())), "gaps": []})
        if next_owner in {"source_coverage", "source_reconciliation"}:
            from pipeline.research.guide_question_dependencies import (
                accepted_roster_question_assessments,
            )

            packets = [packet for packet in loaded.phase_packets.values()
                if packet.get("subject", {}).get("id") == page and "representation_refs" in packet
                and packet.get("depiction_key") == loaded.depiction_key]
            if not packets:
                raise ValueError("Source coverage lacks its original representation frame")
            representation_refs = packets[-1]["representation_refs"]
            if any(packet["representation_refs"] != representation_refs for packet in packets):
                raise ValueError("Source coverage has conflicting authenticated representation frames")
            entries = reconcile_entry_source_coverage(run, basis, entries,
                depiction_key=loaded.depiction_key, representation_refs=representation_refs,
                reconcile_editorial=next_owner == "source_reconciliation",
                prior_selection_questions=loaded.owner_inputs.selection_proposal.questions
                    if next_owner == "source_reconciliation" else (),
                accepted_question_assessments=accepted_roster_question_assessments(owner))
            run.save(f"editorial/{page}/guide-entries.json", owner_state(entries))
            owner = verified_current_owner_inputs(run, basis, entries, retained=owner)
        if next_owner == "public_selection":
            selection, proposal, selected_owner = owner.selection, owner.selection_proposal, owner
            selected_ids = owner.authorized_original_ids
            run.save(f"editorial/{page}/guide-selection.json", selection.model_dump(mode="json"))
        else:
            persist_current_owner_inputs(run, owner, depiction_key=loaded.depiction_key)
            selected = selection_phase(run, basis, entries, child_guides=loaded.child_guides, owner_inputs=owner,
                retained_owner_inputs=loaded.owner_inputs if next_owner in {"source_coverage", "source_reconciliation"} else None)
            selection, proposal, selected_owner = selected.selection, selected.proposal, selected.owner_inputs
            selected_ids = selected.offered_evidence_ids
            run.save(f"editorial/{page}/guide-selection.json", selection.model_dump(mode="json"))
        persist_current_owner_inputs(run, selected_owner, depiction_key=loaded.depiction_key)
        authoring = authoring_basis_with_entry_dispositions(basis, proposal.questions, library=run.library,
            offered_evidence_ids=set(selected_owner.authorized_original_ids), entries=entries, selection=selection)
        extras = {"candidate_inventory": (entries.candidate_inventory or basis.inventory).model_dump(mode="json"),
            "selection_proposal": proposal.model_dump(mode="json"),
            "child_type_evidence_ids": sorted(entries.source_packet.get("child_type_evidence_ids", ())),
            "independent_cast": entries.cast.model_dump(mode="json") if entries.cast else None,
            "story_decisions": entries.story_decisions.model_dump(mode="json") if entries.story_decisions else None,
            "qualified_story_cards": [card.model_dump(mode="json") for card in entries.story_cards],
            "map_resolutions": {key: value.model_dump(mode="json") for key, value in entries.map_resolutions.items()}}
        row = compose_guide(run, authoring, selection, depiction_key=loaded.depiction_key,
            offered_evidence_ids=set(selected_ids), extra_packet=extras, cast=entries.cast,
            character_metadata=character_metadata_proofs(selection, entries), owner_inputs=selected_owner,
            **({"prepared_aag": prepared_aag} if prepared_aag is not None else {}),
            **({"public_selection_feedback": public_selection_feedback} if public_selection_feedback is not None else {}))
    except (ResearchRuntimeError, ValueError, KeyError, TypeError, OSError) as exc:
        row = record_stage_failure(run, page, getattr(run, "guide_output_stage", "guide_generation"), exc, row)
    report["pages"][page] = row
    report.update(status="preview_ready" if row.get("complete") else "incomplete", complete=bool(row.get("complete")),
        source_view_digest=run.library.view_digest)
    atomic_json(run.directory / "guide-report.json", report)
    return report


def execute_selection_resume(request_path: Path, parent_root: Path, seed_root: Path, *, settings: Any,
                             campaign_root: Path) -> Any:
    from pipeline.ai.codex_research_client import CodexResearchClient
    from pipeline.ai.research_tokens import CodexTokenEstimate
    from pipeline.research.codex_runtime import CodexCampaignLedger
    from pipeline.research.guide_correction_inputs import restore_parent_inputs
    from pipeline.research.guide_corrections import execution_profile
    from pipeline.research.results import resolve_research_result
    from pipeline.research.stage import ResearchConfiguration, _prepare

    request = parse_selection_resume_request(json.loads(Path(request_path).read_bytes()))
    next_owner = request.next_owner if isinstance(request, (SelectionResumeRequestV2, SelectionResumeRequestV5)) else "selection"
    execution = request.execution
    directory = Path(execution.output_path).resolve()
    state_path = directory / "runtime-state.json"
    if state_path.exists() and json.loads(state_path.read_bytes())["state"] in {"complete", "incomplete", "preview_ready", "superseded"}:
        raise ResearchRuntimeError("Selection continuation is terminal; preserve its result")
    loaded = load_selection_resume(Path(parent_root), request.page_id, seed_root=Path(seed_root), next_owner=next_owner,
        review_revision=isinstance(request, SelectionResumeRequestV5),
        final_amendment=isinstance(request, SelectionResumeRequestV6))
    roots = {**loaded.artifact_roots, "authorization": Path(request_path).resolve().parent}
    campaign_path = Path(campaign_root) / (execution.campaign_id + ".json")
    if "aag_gazetteer_selection" in execution.configuration:
        frozen = verify_artifact_binding(request.parent_manifest, roots).value["frozen"]
        campaign_path = Path(campaign_root) / Path(frozen["aag_gazetteer_ledger"]).name
    _validate_request(request, loaded, roots, campaign_path, now=time.time())
    if not settings.provider_ready:
        raise ResearchRuntimeError("Qualified Codex subscription execution is unavailable")
    ledger = CodexCampaignLedger(campaign_path, execution.campaign_id,
        max_calls=execution.campaign_max_calls, max_tokens=execution.campaign_max_tokens, require_existing=True)
    client = CodexResearchClient(ledger, executable=settings.codex_executable, model=execution.profile.model,
        reasoning_effort=execution.profile.reasoning_effort, timeout_seconds=execution.profile.request_timeout_seconds,
        max_input_tokens=execution.configuration["max_input_tokens"], max_output_tokens=execution.configuration["max_output_tokens"],
        input_counter=CodexTokenEstimate(execution.profile.model))
    if execution_profile(client) != execution.profile:
        raise ValueError("Selection continuation execution profile changed")
    config = ResearchConfiguration.from_record(execution.configuration)
    origin = _selection_resume_allocation_root(loaded, request.allocation_manifest,
        final_amendment=isinstance(request, SelectionResumeRequestV6)) if isinstance(request, SelectionResumeRequestV5) else loaded
    claim_dir = _selection_resume_claim_directory(request, loaded, campaign_path)
    with run_lock(claim_dir / "ownership"):
        allocation = _validate_request(request, loaded, roots, campaign_path, now=time.time())
        claim = {"schema_version": "guide_selection_resume_claim." + selection_resume_version(request), "request_sha256": digest(request.model_dump(mode="json")),
            "parent_manifest_sha256": loaded.parent_manifest.raw_sha256, "owner_snapshot_sha256": loaded.owner_inputs.snapshot_sha256,
            "page_id": loaded.page_id, "child_run_id": execution.child_run_id, "output_path": str(directory),
            "absolute_deadline_unix": execution.absolute_deadline_unix, "allocation": allocation}
        claim.update(selection_resume_boundary(request))
        if isinstance(request, SelectionResumeRequestV5):
            claim.update(parent_run_id=loaded.parent_run_id, allocation_root_run_id=origin.parent_run_id,
                allocation_manifest_sha256=origin.parent_manifest.raw_sha256)
        claim_path = claim_dir / "claim.json"
        if claim_path.exists() and json.loads(claim_path.read_bytes()) != claim:
            raise ValueError("Selection continuation transaction already changed")
        if not claim_path.exists():
            atomic_json(claim_path, claim)
        ledger.bind_shared_allocation(origin.parent_manifest.raw_sha256, ancestor_run_id=origin.parent_run_id,
            members=[*allocation["linked_roots"], execution.child_run_id], max_calls=allocation["original_max_calls"],
            max_tokens=allocation["original_max_tokens"], active_child_run_id=execution.child_run_id)
        lineage = {"schema_version": "guide_selection_resume_lineage." + selection_resume_version(request), "parent_run_id": loaded.parent_run_id,
             "parent_manifest_raw_sha256": loaded.parent_manifest.raw_sha256, "page_id": loaded.page_id,
             "owner_snapshot_sha256": loaded.owner_inputs.snapshot_sha256, "request_sha256": digest(request.model_dump(mode="json")),
             "claim_sha256": digest(claim), "absolute_deadline_unix": execution.absolute_deadline_unix}
        lineage.update(selection_resume_boundary(request))
        if isinstance(request, SelectionResumeRequestV5):
            lineage.update(allocation_root_run_id=origin.parent_run_id,
                allocation_manifest_sha256=origin.parent_manifest.raw_sha256)
        bootstrap = SelectionResumeBootstrap(loaded.page_id, execution.child_run_id, directory, digest(asdict(config)),
            execution.absolute_deadline_unix, allocation["remaining_role_limits"], lineage)
    with run_lock(directory / "stage-ownership"):
        run = _prepare(loaded.source_seed_path.parent, directory, client, ledger, execution.child_run_id,
            config, resume=(directory / "run-manifest.json").exists(), selection_resume=bootstrap,
            **({"quality_contract": "guide_quality.v1"} if isinstance(request, (SelectionResumeRequestV2, SelectionResumeRequestV5)) else {}))
        try:
            run.state.transition("researching")
            restore_parent_inputs(run.sources, loaded)
            run.save("selection-resume/request.json", request.model_dump(mode="json"))
            run.save("selection-resume/claim.json", claim)
            run.save("selection-resume/allocation.json", allocation)
            feedback = _public_revision_boundary(loaded, final_amendment=isinstance(request, SelectionResumeRequestV6))[2] if isinstance(request, SelectionResumeRequestV5) else None
            report = _downstream(run, loaded, next_owner=next_owner, public_selection_feedback=feedback)
            run.state.transition(report["status"])
        finally:
            run.sources.close()
    if not ledger.summary()["blocked"]:
        ledger.close_run(execution.child_run_id, "complete" if report["complete"] else "incomplete")
    return resolve_research_result(directory, report, publication_format="guide-v2")

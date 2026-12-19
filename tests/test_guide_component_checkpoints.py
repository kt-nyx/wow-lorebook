"""One unchanged-proposal check preserves accepted work and old accounting."""
import json
from pathlib import Path

import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_correction_contracts import save_binding
from test_guide_public_component_return_v8 import public_request
from test_guide_public_component_return_v8 import public_return_parent as public_return_parent
from test_guide_story_prefix_v3 import StoryPrefixQualityRunner

from pipeline.ai import codex_research_client
from pipeline.research.guide_component_checkpoints import (
    _checkpoint_roots,
    _merge_roots,
    assessment_scope_core,
    reconstruct_accepted_component_checkpoint,
    validate_public_assessment_scope,
)
from pipeline.research.guide_correction_contracts import (
    AcceptedComponentCheckpointV1,
    ComponentWorkAuthorization,
    ComponentWorkReview,
    GuideCorrectionRecordBinding,
    GuideCorrectionRequestV8,
    PublicAssessmentOnlyPermission,
    PublicAssessmentReturnScope,
    component_work_identity,
    verify_artifact_binding,
)
from pipeline.research.guide_correction_inputs import (
    _Root,
    load_accepted_component_inputs,
    load_parent_inputs,
    prewriting_public_reassessment_checkpoint,
)
from pipeline.research.guide_correction_runtime import (
    _claim_directory,
    shared_original_correction_allocation,
)
from pipeline.research.guide_corrections import execute_guide_correction
from pipeline.research.guide_public_selection_io import public_return_assignment_identity
from pipeline.research.results import read_research_result
from pipeline.research.runtime import ResearchRuntimeError, canonical_bytes, digest


def assessment_request(parent, tmp_path, monkeypatch, base, *, reconstructed=False):
    loaded, first, path, settings, runner, campaigns, campaign, _ = public_request(
        parent, tmp_path / "first", monkeypatch, base)
    runner.revise = True
    result = execute_guide_correction(path, parent.directory, tmp_path / "first-seed",
        settings=settings, campaign_root=campaigns, lineage_roots={})
    assert not result.complete
    output = Path(first.execution.output_path)
    manifest = json.loads((output / "run-manifest.json").read_bytes())
    assert loaded.page_id in manifest["guide_owner_input_states"]
    assert loaded.page_id in manifest["accepted_component_checkpoints"]
    attempt_path = manifest["component_attempt_records"][loaded.page_id]
    attempt = json.loads((output / attempt_path).read_bytes())
    assert attempt["state"] == "rejected" and attempt["verdict"] == "revise"
    assert attempt["accepted_component"] is None and len(attempt["native_operation_ids"]) == 2
    current = load_parent_inputs(output, loaded.page_id, seed_root=tmp_path / "current")
    prior, assignment, _ = prewriting_public_reassessment_checkpoint(current)
    root = _Root(current.parent_manifest.root_id, output)
    checkpoint = root.read(manifest["accepted_component_checkpoints"][loaded.page_id], manifested=True)[1]
    sidecar = tmp_path / "assessment-work"

    def record(name, value):
        return save_binding(sidecar, name, value).model_copy(update={"root_id": "assessment-work"})

    if reconstructed:
        claim_dir = _claim_directory(campaign, first) / "component-work" / component_work_identity(first)
        claim = save_binding(tmp_path / "copy-proof", "claim.json", json.loads((claim_dir / "claim.json").read_bytes()))
        # The explicit alias points at the genuine immutable claim, not the copy.
        claim = claim.model_copy(update={"root_id": "actual-attempt-claim"})
        normalized, current = reconstruct_accepted_component_checkpoint(output, loaded.page_id,
            accepted_parent_root=parent.directory, attempt_claim=claim,
            seed_root=tmp_path / "normalization", lineage_roots={**current.artifact_roots,
                "actual-attempt-claim": claim_dir})
        checkpoint = record("reconstructed-checkpoint.json", normalized.model_dump(mode="json"))
        prior, assignment, _ = prewriting_public_reassessment_checkpoint(current)
    scope = PublicAssessmentReturnScope(entries=current.owner_inputs.provenance.producers.entries,
        selection_proposal=current.owner_inputs.provenance.producers.selection_proposal,
        selection=current.owner_inputs.provenance.producers.selection,
        assignment=record("assignment.json", assignment.model_dump(mode="json")),
        assignment_identity_sha256=public_return_assignment_identity(assignment),
        prior_proposal=prior.prior_proposal, prior_assessment=prior.prior_assessment,
        accepted_checkpoint=checkpoint, assessment_permission=checkpoint)
    permission = PublicAssessmentOnlyPermission(page_id=current.page_id,
        scope_core_sha256=assessment_scope_core(scope), authorizer_id="owner",
        reviewer_id="independent", implementer_id="implementer", reason="One blind check, no new proposal.")
    scope = scope.model_copy(update={"assessment_permission": record("assessment-permission.json", permission.model_dump(mode="json"))})
    execution_seed = tmp_path / "normalization/normalized" if reconstructed else tmp_path / "execute-seed"
    checkpoint_record = AcceptedComponentCheckpointV1.model_validate(
        verify_artifact_binding(checkpoint, {**current.artifact_roots, "assessment-work": sidecar}).value)
    execution_roots = {key: Path(value) for key, value in checkpoint_record.artifact_roots.items()}
    execution_roots.update({current.parent_manifest.root_id: output, "assessment-work": sidecar})
    current = load_accepted_component_inputs(output, current.page_id, seed_root=execution_seed,
        lineage_roots=execution_roots, work_scope=scope)
    campaign_data = json.loads(campaign.read_bytes())
    snapshot = current.correction_snapshot("public_selection", campaign_id=campaign_data["campaign_id"],
        campaign_max_calls=campaign_data["max_calls"], campaign_max_tokens=campaign_data["max_tokens"],
        component_work_scope=scope)
    request = first.model_copy(update={"kind": "public_assessment_return", "correction_ordinal": 3,
        "parent_run_id": current.parent_run_id, "parent_manifest": current.parent_manifest,
        "work_scope": scope, "inputs": current.artifact_roles, "sources": current.source_bindings,
        "question_revisions": dict(snapshot.question_revisions),
        "preserved_records": tuple(GuideCorrectionRecordBinding(target_key=k, field_name=f, canonical_sha256=h)
            for (k, f), h in snapshot.record_hashes.items() if (k, f) != (current.page_id, "public_selection"))})
    justification = request.justification.model_copy(update={"kind": "deterministic_functional_gap",
        "original_artifacts": (scope.prior_proposal, scope.prior_assessment),
        "explanation": "The owner authorizes one independent assessment of the exact settled proposal."})
    adjudication = request.adjudication.model_copy(update={"parent_manifest_raw_sha256": current.parent_manifest.raw_sha256,
        "source_bindings_sha256": digest(current.source_bindings.model_dump(mode="json")),
        "justification_sha256": digest(justification.model_dump(mode="json"))})
    request = request.model_copy(update={"justification": justification, "adjudication": adjudication,
        "justification_artifact": record("justification.json", justification.model_dump(mode="json")),
        "adjudication_artifact": record("adjudication.json", adjudication.model_dump(mode="json"))})
    execution = request.execution.model_copy(update={"child_run_id": "research-codex-public-assessment",
        "output_path": str(tmp_path / "research-codex-public-assessment")})
    request = request.model_copy(update={"execution": execution})
    allocation = shared_original_correction_allocation(current.owner_inputs, request, campaign)
    execution = execution.model_copy(update={"configuration": {**execution.configuration, **allocation["remaining"]}})
    request = request.model_copy(update={"execution": execution})
    predecessor = _Root(current.parent_manifest.root_id, output).read(
        "correction/component-work-authority.json", manifested=True)[1]
    auth = ComponentWorkAuthorization(approval_id="assessment-only", authorizer_id="owner", implementer_id="implementer",
        page_id=current.page_id, parent_manifest=current.parent_manifest,
        work_identity_sha256=component_work_identity(request), work_scope_sha256=digest(scope.model_dump(mode="json")),
        execution_sha256=digest(execution.model_dump(mode="json")),
        allocation_manifest=ComponentWorkAuthorization.model_validate_json(
            (output / "correction/component-work-authority.json").read_bytes()).allocation_manifest,
        predecessor_execution_authority=predecessor, inherited_public_pairs_remaining=0, max_public_pairs=0,
        deadline={"kind": "inherited", "prior_deadline_unix": first.execution.absolute_deadline_unix},
        reason="Retain the original spending pool; only one independent assessment is new.")
    auth_ref = record("work-authorization.json", auth.model_dump(mode="json"))
    review = ComponentWorkReview(reviewer_id="independent", implementer_id="implementer",
        authorization_raw_sha256=auth_ref.raw_sha256, work_identity_sha256=auth.work_identity_sha256,
        work_scope_sha256=auth.work_scope_sha256, execution_sha256=auth.execution_sha256, verdict="GO", findings=())
    request = request.model_copy(update={"work_authorization": auth_ref,
        "work_review": record("review.json", review.model_dump(mode="json"))})
    request = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(request.model_dump(mode="json")))
    request_path = sidecar / "request.json"
    request_path.write_bytes(canonical_bytes(request.model_dump(mode="json")))
    return current, request, request_path, settings, campaigns, campaign, sidecar, manifest, execution_seed, execution_roots


@pytest.mark.parametrize("verdict,reconstructed", [("pass", False), ("revise", False), ("blocked", False), ("pass", True)])
def test_v8_one_blind_check_or_stop_keeps_accepted_frontier(public_return_parent, tmp_path, monkeypatch, correction, verdict, reconstructed):
    current, request, path, settings, campaigns, campaign, sidecar, parent_manifest, execution_seed, execution_roots = assessment_request(
        public_return_parent, tmp_path, monkeypatch, correction[0], reconstructed=reconstructed)

    class AssessmentRunner(StoryPrefixQualityRunner):
        def response(self, prompt):
            result = super().response(prompt)
            if result["name"] == "submit_public_selection_check":
                packet = json.loads(prompt["conversation"][0]["content"])
                assert not {"prior_assessment", "findings", "review"} & packet.keys()
                if verdict != "pass":
                    result["arguments"].update(disposition=verdict, no_missing_important_meaning=False,
                        findings=["The selected meaning still needs work."])
            return result

    runner = AssessmentRunner()
    monkeypatch.setattr(codex_research_client.subprocess, "run", runner)
    if verdict == "pass":
        bad = request.work_scope.model_copy(update={"prior_proposal":
            request.work_scope.prior_proposal.model_copy(update={"raw_sha256": "0" * 64})})
        with pytest.raises(ValueError):
            validate_public_assessment_scope(current, bad,
                roots={**current.artifact_roots, "assessment-work": sidecar})
        assert not runner.calls
    before = json.loads(campaign.read_bytes())
    old_manifest = (current.parent_root / "run-manifest.json").read_bytes()
    result = execute_guide_correction(path, current.parent_root, execution_seed, settings=settings,
        campaign_root=campaigns, lineage_roots=execution_roots)
    assert result.complete == (verdict == "pass"), result.report
    assert runner.calls.count("submit_public_selection_check") == 1
    assert "submit_public_selection" not in runner.calls
    assert not {"submit_entry_sources", "submit_guide_selection", "submit_story_decisions"} & set(runner.calls)
    after = json.loads(campaign.read_bytes())
    assert all(after["operations"][key] == value for key, value in before["operations"].items())
    assert (current.parent_root / "run-manifest.json").read_bytes() == old_manifest
    output = Path(request.execution.output_path)
    assert read_research_result(output).complete == (verdict == "pass")
    new_manifest = json.loads((output / "run-manifest.json").read_bytes())
    assert current.page_id in new_manifest["guide_owner_input_states"]
    assert parent_manifest["accepted_component_checkpoints"][current.page_id]
    if verdict == "pass":
        cold = load_parent_inputs(output, current.page_id, seed_root=tmp_path / "cold")
        assert cold.selection == current.selection
        assert runner.calls.count("submit_guide_source_review") == 1
        assert runner.calls.count("submit_guide_reader_review") == 6
    calls = list(runner.calls)
    with pytest.raises(ResearchRuntimeError, match="terminal"):
        execute_guide_correction(path, current.parent_root, execution_seed, settings=settings,
            campaign_root=campaigns, lineage_roots=execution_roots)
    assert runner.calls == calls


def test_assessment_permission_and_work_identity_are_not_new_pair_grants(correction):
    base = correction[0]
    entry = next(row.artifacts[0] for row in base.inputs if row.role == "entries")
    scope = PublicAssessmentReturnScope(entries=entry, selection_proposal=entry, selection=entry, assignment=entry,
        assignment_identity_sha256="1" * 64, prior_proposal=entry, prior_assessment=entry,
        accepted_checkpoint=entry, assessment_permission=entry)
    raw = base.model_dump(mode="json")
    raw.update(schema_version="guide_correction_request.v8", kind="public_assessment_return", owner="public_selection",
        correction_ordinal=2, parent_page_sha256=None, work_scope=scope.model_dump(mode="json"),
        affected_keys=[base.page_id], allowed_mutations=[{"target_key": base.page_id, "field_name": "public_selection"}],
        work_authorization=entry.model_dump(mode="json"), work_review=entry.model_dump(mode="json"))
    for key in ("justification", "adjudication"):
        raw[key]["required_owner"] = "public_selection"
    request = GuideCorrectionRequestV8.model_validate_json(canonical_bytes(raw))
    identity = component_work_identity(request)
    alias = entry.model_copy(update={"root_id": "another-copy", "path": "same-native.json"})
    changed = request.model_copy(update={"work_scope": scope.model_copy(update={
        "prior_assessment": alias, "accepted_checkpoint": alias, "assessment_permission": alias,
        "prior_proposal": alias})})
    assert component_work_identity(changed) == identity
    changed = request.model_copy(update={"work_scope": scope.model_copy(update={
        "prior_proposal": entry.model_copy(update={"raw_sha256": "2" * 64})})})
    assert component_work_identity(changed) != identity
    with pytest.raises(ValueError):
        PublicAssessmentOnlyPermission(page_id=base.page_id, scope_core_sha256="3" * 64,
            max_check_turns=2, authorizer_id="owner", reviewer_id="reviewer", implementer_id="implementer", reason="No.")
    with pytest.raises(ValueError, match="exact actual attempt"):
        AcceptedComponentCheckpointV1(page_id=base.page_id, depiction_key=base.depiction_key,
            owner_state=entry, accepted_parent_manifest=base.parent_manifest, pending_parent_manifest=base.parent_manifest,
            accepted_content_sha256="4" * 64, source_authority_sha256="5" * 64,
            assignment_identity_sha256="6" * 64, current_context_sha256="7" * 64,
            artifact_roots={}, normalization="retained_parent_after_attempt")


def test_local_import_names_are_pruned_only_when_no_source_or_provider_uses_them(tmp_path):
    roots = {"correction-seed": tmp_path / "local", "checkpoint-seed-x": tmp_path / "scratch",
             "source-originals": tmp_path / "source"}
    state = {"artifact_roots": {"correction-seed": "old-unused-copy"},
        "provider_archives": [{"root_id": "checkpoint-seed-x", "directory": "provider", "files": {}}],
        "source_segments": [{"root_id": "source-originals"}]}
    assert set(_checkpoint_roots(state, roots)) == {"checkpoint-seed-x", "source-originals"}
    with pytest.raises(ValueError, match="conflicting declared roots"):
        _merge_roots(roots, {"source-originals": tmp_path / "different-source"})

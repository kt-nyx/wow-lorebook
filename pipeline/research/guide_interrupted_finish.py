"""Finish an interrupted native manuscript in a separate, review-only receiver.

Old producer identities and deadlines stay immutable. The new host can qualify
their exact saved work and perform only missing ordinary reviews. This is not
another writer attempt, an accepted correction, or a normal discovery run.
"""
from __future__ import annotations

import json
import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import Field, TypeAdapter, model_validator

from pipeline.research.guide_authoring_artifacts import (
    GuideAuthoringArtifactsV1,
    GuideAuthoringArtifactsV2,
    GuideReviewArtifactsV1,
    SavedGuideOutputV1,
    artifact_roots,
    current_progress,
    progress_row,
    qualify_output,
    read_model,
    save_progress,
    save_record,
    validate_authoring_artifacts,
    validate_composition_owner,
    validate_saved_output,
)
from pipeline.research.guide_correction_contracts import (
    SHA256,
    CorrectionModel,
    GuideArtifactBinding,
    GuideCorrectionExecutionProfile,
    GuideCorrectionRequestV8,
    Text,
    parse_correction_request_json,
    verify_artifact_binding,
)
from pipeline.research.historical_verification import (
    exclude_current_output,
    historical_verification_operation,
)
from pipeline.research.runtime import (
    ResearchRuntimeError,
    RunState,
    atomic_bytes,
    atomic_json,
    canonical_bytes,
    digest,
    run_lock,
    safe_id,
)


class FinishOperationProof(CorrectionModel):
    request: GuideArtifactBinding
    dispatch: GuideArtifactBinding
    response: GuideArtifactBinding
    ledger_record_sha256: SHA256


class GuideInterruptedFinishRequest(CorrectionModel):
    schema_version: Literal["guide_interrupted_finish_request.v1"] = "guide_interrupted_finish_request.v1"
    authorizer_id: Text
    implementer_id: Text
    reviewer_id: Text
    reason: Text
    user_instruction: GuideArtifactBinding
    worker_audit: GuideArtifactBinding
    review_artifacts: tuple[GuideArtifactBinding, ...] = Field(min_length=1)
    original_request: GuideArtifactBinding
    original_claim: GuideArtifactBinding
    attempt_manifest: GuideArtifactBinding
    attempt_runtime: GuideArtifactBinding
    saved_output: GuideArtifactBinding
    candidate: GuideAuthoringArtifactsV2
    prior_review: GuideArtifactBinding | None
    operations: dict[Text, FinishOperationProof] = Field(min_length=1)
    roots: dict[Text, Text]
    input_roots: dict[Text, Text]
    seed_root: Text
    campaign_path: Text
    child_run_id: Text
    output_path: Text
    current_profile: GuideCorrectionExecutionProfile
    absolute_deadline_unix: float = Field(gt=0, allow_inf_nan=False)
    duration_seconds: int = Field(gt=0, le=14400)
    max_review_calls: int = Field(ge=0)
    max_tokens: int = Field(gt=0)
    publication_approval: Literal[False] = False

    @model_validator(mode="after")
    def independent_and_exact(self) -> Self:
        if self.implementer_id == self.reviewer_id:
            raise ValueError("Interrupted finish requires independent review")
        safe_id(self.child_run_id)
        if self.candidate.saved_output != self.saved_output:
            raise ValueError("Finish candidate changed its exact saved manuscript")
        return self


def _binding(root_id: str, directory: Path, name: str) -> GuideArtifactBinding:
    raw = (directory / name).read_bytes()
    return GuideArtifactBinding(root_id=root_id, path=name, raw_sha256=sha256(raw).hexdigest(),
        canonical_payload_sha256=digest(json.loads(raw)))


def inspect_finish_candidate(attempt: Path, *, original_request_path: Path,
        original_claim_path: Path, roots: Mapping[str, Path], campaign_path: Path) -> dict[str, Any]:
    """Read-only draft of exact existing bindings; grants no execution permission."""
    from pipeline.research.guide_correction_inputs import _Root
    from pipeline.research.guide_owner_prose import owner_prose_component_source

    original = parse_correction_request_json(original_request_path.read_bytes())
    if not isinstance(original, GuideCorrectionRequestV8) or original.kind != "owner_prose_return":
        raise ValueError("Finish currently supports exact interrupted owner-prose components only")
    root_id = "owner-" + original.execution.child_run_id
    source = _Root(root_id, attempt)
    input_roots = {key: str(Path(value).resolve()) for key, value in roots.items()}
    declared = {key: Path(value) for key, value in roots.items()}
    for field in (original.justification_artifact, original.adjudication_artifact,
            original.work_authorization, original.work_review):
        directory = original_request_path.resolve().parent
        if field.root_id in declared and declared[field.root_id].resolve() != directory:
            raise ValueError("Finish cannot remap an original current-envelope namespace")
        declared[field.root_id] = directory
    declared[root_id] = attempt.resolve()
    progress_path = source.manifest.get("guide_page_progress", {}).get(original.page_id)
    if progress_path is None:
        raise ValueError("Interrupted finish has no manifested saved-output checkpoint")
    progress = source.read(progress_path, manifested=True)[0]
    if len(progress["saved_outputs"]) != 1:
        raise ValueError("Finish requires one unambiguous saved candidate, not revision guessing")
    row = progress["saved_outputs"][0]
    saved_ref = GuideArtifactBinding.model_validate(row["saved"])
    saved = read_model(saved_ref, declared, SavedGuideOutputV1)
    if row["authoring"] is not None:
        candidate = read_model(GuideArtifactBinding.model_validate(row["authoring"]), declared, GuideAuthoringArtifactsV1)
    else:
        prior = read_model(original.work_scope.authoring, declared, GuideAuthoringArtifactsV1)
        components = owner_prose_component_source(prior, declared)
        prefix = f"editorial/{original.page_id}/"
        revision = saved.revision_key
        readers = [name for name in source.files if name.startswith(prefix + "composition-readers/") and name.endswith(".json")]
        if len(readers) != 1:
            raise ValueError("Finish requires the exact unambiguous persisted composition reader")
        producer = components.producer.model_copy(update=dict(
            prepared_body=source.read(prefix + f"guide-prepared-body-{revision}.json", manifested=True)[1],
            body_phase=source.read(prefix + f"guide-body-{revision}.json", manifested=True)[1],
            composition_receipt=source.read(prefix + f"guide-composition-{revision}.json", manifested=True)[1],
            assembled_draft=source.read(prefix + f"guide-draft-{revision}.json", manifested=True)[1],
            source_reader=source.read(readers[0], manifested=True)[1]))
        candidate = GuideAuthoringArtifactsV2(page_id=original.page_id, depiction_key=original.depiction_key,
            revision_key=revision, producer=producer,
            selection=source.read(prefix + "guide-selection.json", manifested=True)[1],
            plan_proposal=prior.plan_proposal, prepared_plan=prior.prepared_plan,
            draft=producer.assembled_draft,
            bound_prose=source.read(prefix + f"guide-bound-prose-{revision}.json", manifested=True)[1],
            saved_output=saved_ref, link_state="compiled",
            effective_links=source.read(prefix + f"guide-links-{revision}.json", manifested=True)[1]
                if prefix + f"guide-links-{revision}.json" in source.files else None)
    if not isinstance(candidate, GuideAuthoringArtifactsV2):
        raise ValueError("Interrupted finish requires the actual independently composed manuscript")
    campaign = json.loads(campaign_path.read_bytes())
    operations = {}
    for key, value in campaign["operations"].items():
        if value["run"] != original.execution.child_run_id:
            continue
        # The ledger's compound key is private; its own operation field is used
        # when available, otherwise select the exact saved native run/id pair.
        matches = [p.parent.name for p in (attempt / "model-operations").glob("*/codex-request.json")
            if digest(json.loads(p.read_bytes())) == value["fingerprint"]]
        if len(matches) != 1:
            raise ValueError("Interrupted operation has no unique exact durable native request")
        name = matches[0]
        prefix = f"model-operations/{name}/"
        operations[name] = FinishOperationProof(
            request=_binding(root_id, attempt, prefix + "codex-request.json"),
            dispatch=_binding(root_id, attempt, prefix + "codex-dispatch.json"),
            response=_binding(root_id, attempt, prefix + "codex-response-receipt.json"),
            ledger_record_sha256=digest(value)).model_dump(mode="json")
    claim_id = "finish-original-claim"
    request_id = "finish-original-request"
    declared[claim_id] = original_claim_path.resolve().parent
    declared[request_id] = original_request_path.resolve().parent
    return dict(original_request=_binding(request_id, declared[request_id], original_request_path.name).model_dump(mode="json"),
        original_claim=_binding(claim_id, declared[claim_id], original_claim_path.name).model_dump(mode="json"),
        attempt_manifest=source.manifest_binding.model_dump(mode="json"),
        attempt_runtime=_binding(root_id, attempt, "runtime-state.json").model_dump(mode="json"),
        saved_output=saved_ref.model_dump(mode="json"), candidate=candidate.model_dump(mode="json"),
        prior_review=progress["completed_review"], operations=operations,
        roots={key: str(value.resolve()) for key, value in declared.items()}, input_roots=input_roots)


@dataclass(frozen=True)
class QualifiedInterruptedFinish:
    request: GuideInterruptedFinishRequest
    original: Any
    inputs: Any
    attempt: Any
    allocation: dict[str, Any]
    remaining_review_calls: int
    prior_phases: dict[str, Any]
    original_records: dict[str, dict[str, Any]]
    remaining_tokens: int


def finish_accounting_claim(request: GuideInterruptedFinishRequest, original: Any,
        allocation: Mapping[str, Any]) -> dict[str, Any]:
    """Account for one receiver without creating a source/correction decision."""
    return dict(schema_version="guide_interrupted_finish_claim.v1",
        request_sha256=digest(request.model_dump(mode="json")),
        original_run_id=original.execution.child_run_id,
        original_request_sha256=digest(original.model_dump(mode="json")),
        original_claim_raw_sha256=request.original_claim.raw_sha256,
        original_manifest_raw_sha256=request.attempt_manifest.raw_sha256,
        original_runtime_raw_sha256=request.attempt_runtime.raw_sha256,
        allocation_root_run_id=allocation["ancestor_run_id"],
        allocation_manifest_sha256=allocation["parent_manifest_sha256"], page_id=original.page_id,
        child_run_id=request.child_run_id, output_path=str(Path(request.output_path).resolve()),
        campaign_path=str(Path(request.campaign_path).resolve()), max_review_calls=request.max_review_calls,
        max_tokens=request.max_tokens, absolute_deadline_unix=request.absolute_deadline_unix,
        current_profile_sha256=digest(request.current_profile.model_dump(mode="json")))


def finish_claim_directory(request: GuideInterruptedFinishRequest, original: Any,
        allocation: Mapping[str, Any]) -> Path:
    return (Path(request.campaign_path).parent / "guide-interrupted-finish-admissions"
        / allocation["parent_manifest_sha256"] / digest(original.model_dump(mode="json")))


def _finish_profile_matches(frozen: Mapping[str, Any], request: GuideInterruptedFinishRequest) -> bool:
    profile, client, configuration = request.current_profile, frozen["client"], frozen["configuration"]
    return (digest(frozen["code"]) == profile.code_sha256
        and digest(frozen["prompts"]) == profile.prompts_sha256
        and digest({key: value for key, value in frozen["code"].items() if key.endswith(".json")}) == profile.schemas_sha256
        and client["model"] == profile.model and client["reasoning_effort"] == profile.reasoning_effort
        and digest(client["input_counter"]) == profile.counter_sha256
        and client["execution"]["request_policy"]["request_timeout_seconds"] == profile.request_timeout_seconds
        and configuration["codex_run_max_calls"] == max(1, request.max_review_calls)
        and configuration["codex_run_max_tokens"] == request.max_tokens
        and configuration["deadline_seconds"] == request.duration_seconds
        and frozen["guide_interrupted_finish"]["absolute_deadline_unix"] == request.absolute_deadline_unix)


def verify_finish_accounting_claim(directory: Path, *, campaign_path: Path, allocation_root_run_id: str,
        allocation_manifest_sha256: str, authenticated_roots: Mapping[str, Path],
        campaign: Mapping[str, Any]) -> tuple[str, Path, str | None]:
    """The normal pool follows a bound old attempt, never a bare membership string."""
    request = GuideInterruptedFinishRequest.model_validate_json((directory / "request.json").read_bytes())
    declared = {key: Path(value) for key, value in request.roots.items()}
    original = parse_correction_request_json(canonical_bytes(verify_artifact_binding(request.original_request, declared).value))
    allocation = dict(ancestor_run_id=allocation_root_run_id, parent_manifest_sha256=allocation_manifest_sha256)
    claim = json.loads((directory / "claim.json").read_bytes())
    if (claim != finish_accounting_claim(request, original, allocation)
            or directory.resolve() != finish_claim_directory(request, original, allocation).resolve()
            or Path(request.campaign_path).resolve() != Path(campaign_path).resolve()
            or original.execution.child_run_id not in authenticated_roots):
        raise ValueError("Finish accounting claim changed its exact original allocation ancestry")
    parent = Path(authenticated_roots[original.execution.child_run_id]).resolve()
    parent_raw = (parent / "run-manifest.json").read_bytes()
    if (parent != Path(original.execution.output_path).resolve()
            or sha256(parent_raw).hexdigest() != request.attempt_manifest.raw_sha256):
        raise ValueError("Finish accounting claim changed its authenticated interrupted parent")
    runtime_raw = (parent / "runtime-state.json").read_bytes()
    if sha256(runtime_raw).hexdigest() != request.attempt_runtime.raw_sha256:
        raise ValueError("Finish accounting retirement changed its original runtime snapshot")
    retired = (original.execution.child_run_id
        if campaign["runs"][original.execution.child_run_id]["status"] == "incomplete" else None)
    output = Path(request.output_path).resolve()
    if request.child_run_id in campaign["runs"]:
        manifest = json.loads((output / "run-manifest.json").read_bytes())
        lineage = manifest.get("frozen", {}).get("guide_interrupted_finish", {})
        archived_request = (output / "finish/request.json").read_bytes()
        archived_claim = (output / "finish/accounting-claim.json").read_bytes()
        if (output.name != request.child_run_id or manifest["frozen"].get("run_id") != request.child_run_id
                or manifest["frozen_digest"] != digest(manifest["frozen"])
                or lineage.get("request_sha256") != claim["request_sha256"]
                or lineage.get("accounting_claim_sha256") != digest(claim)
                or lineage.get("original_run_id") != original.execution.child_run_id
                or lineage.get("original_request_sha256") != claim["original_request_sha256"]
                or lineage.get("original_frozen_digest") != json.loads(parent_raw)["frozen_digest"]
                or not _finish_profile_matches(manifest["frozen"], request)
                or digest(json.loads(archived_request)) != claim["request_sha256"]
                or json.loads(archived_claim) != claim
                or manifest["artifacts"].get("finish/request.json") != sha256(archived_request).hexdigest()
                or manifest["artifacts"].get("finish/accounting-claim.json") != sha256(archived_claim).hexdigest()):
            raise ValueError("Finish accounting execution lost its exact reviewed claim or current identity")
    return request.child_run_id, output, retired


def _verify_old_execution(request: GuideInterruptedFinishRequest, *,
        campaign_snapshot: Mapping[str, Any] | None = None) -> tuple[Any, Any, dict[str, Any]]:
    from pipeline.research.guide_correction_inputs import _Root
    from pipeline.research.guide_owner_inputs import authenticated_native_action
    from pipeline.research.results import read_manifest

    roots = {key: Path(value) for key, value in request.roots.items()}
    original = parse_correction_request_json(canonical_bytes(verify_artifact_binding(request.original_request, roots).value))
    if not isinstance(original, GuideCorrectionRequestV8) or original.kind != "owner_prose_return":
        raise ValueError("Finish does not grant a new correction or research scope")
    attempt = _Root(request.attempt_manifest.root_id, roots[request.attempt_manifest.root_id])
    if (attempt.manifest_binding != request.attempt_manifest
            or attempt.path.resolve() != Path(original.execution.output_path).resolve()
            or attempt.manifest["frozen"]["run_id"] != original.execution.child_run_id
            or attempt.manifest["frozen_digest"] != digest(attempt.manifest["frozen"])):
        raise ValueError("Interrupted finish changed its exact producing attempt")
    read_manifest(attempt.path)
    if "guide-report.json" in attempt.files or (attempt.path / "guide-report.json").exists():
        raise ValueError("A terminal saved correction must use its existing result reader")
    runtime = verify_artifact_binding(request.attempt_runtime, roots).value
    if (request.attempt_runtime.root_id != request.attempt_manifest.root_id
            or request.attempt_runtime.path != "runtime-state.json"
            or runtime.get("state") not in {"created", "researching"}
            or runtime.get("deadline") != original.execution.absolute_deadline_unix):
        raise ValueError("Finish requires the exact nonterminal interrupted runtime")
    claim = verify_artifact_binding(request.original_claim, roots).value
    if (attempt.read("correction/request.json", manifested=True)[0] != original.model_dump(mode="json")
            or claim.get("binding", {}).get("request_sha256") != digest(original.model_dump(mode="json"))
            or claim["binding"].get("child_run_id") != original.execution.child_run_id
            or claim["binding"].get("campaign_path") != str(Path(request.campaign_path).resolve())
            or claim["binding"].get("absolute_deadline_unix") != original.execution.absolute_deadline_unix
            or attempt.manifest["frozen"]["guide_correction_lineage"].get("claim_sha256") != digest(claim)):
        raise ValueError("Finish changed the original claimed request or lineage")
    campaign = dict(campaign_snapshot) if campaign_snapshot is not None else json.loads(Path(request.campaign_path).read_bytes())
    if (campaign["campaign_id"] != original.execution.campaign_id
            or campaign["max_calls"] != original.execution.campaign_max_calls
            or campaign["max_tokens"] != original.execution.campaign_max_tokens
            or campaign.get("blocked") or any(row["status"] in {"reserved", "dispatched", "outcome_unknown"}
                for row in campaign["operations"].values())):
        raise ValueError("Finish requires the same idle, settled campaign")
    actual = {key: row for key, row in campaign["operations"].items() if row["run"] == original.execution.child_run_id}
    if len(actual) != len(request.operations):
        raise ValueError("Finish changed the original operation accounting")
    if (runtime.get("configuration_hash") != attempt.manifest["frozen_digest"]
            or runtime.get("deadline_seconds") != original.execution.configuration["deadline_seconds"]
            or runtime.get("limits") != claim.get("component_work", {}).get("remaining_role_limits")):
        raise ValueError("Finish changed the original runtime configuration or claimed role allowances")
    for role in set(runtime["limits"]) | set(runtime.get("counters", {})) | {row["role"] for row in actual.values()}:
        counted = runtime.get("counted_operations", {}).get(role, [])
        native_ids = {row["id"] for row in actual.values() if row["role"] == role}
        if (len(counted) != len(set(counted)) or set(counted) != native_ids
                or runtime.get("counters", {}).get(role, 0) != len(counted)):
            raise ValueError("Finish runtime counters do not match settled native accounting")
    for name, proof in request.operations.items():
        prefix = f"model-operations/{name}/"
        if any(reference.root_id != attempt.root_id or reference.path != prefix + filename
                for reference, filename in ((proof.request, "codex-request.json"),
                    (proof.dispatch, "codex-dispatch.json"), (proof.response, "codex-response-receipt.json"))):
            raise ValueError("Finish operation changed its actual producing namespace")
        native = verify_artifact_binding(proof.request, roots).value
        response = verify_artifact_binding(proof.response, roots).value
        dispatch = verify_artifact_binding(proof.dispatch, roots).value
        matches = [row for row in actual.values() if row["fingerprint"] == digest(native)]
        if (len(matches) != 1 or digest(matches[0]) != proof.ledger_record_sha256
                or matches[0]["status"] != "completed"
                or native.get("run_id") != original.execution.child_run_id or native.get("operation_id") != name
                or response.get("request_fingerprint") != digest(native)
                or dispatch.get("request_fingerprint") != digest(native)):
            raise ValueError("Finish operation is not the exact settled native receipt")
        authenticated_native_action(attempt, name, native["host_request"]["input"])
    return original, attempt, runtime


@historical_verification_operation
def qualify_interrupted_finish(request: GuideInterruptedFinishRequest, *, client: Any,
        now_unix: float | None = None) -> QualifiedInterruptedFinish:
    """Read-only source/native/accounting qualification; never closes or claims."""
    from pipeline.research.guide_authoring import BoundAuthorProse
    from pipeline.research.guide_caption import CaptionAssignment
    from pipeline.research.guide_correction_inputs import (
        _completed_phase,
        _restore_records,
        load_parent_inputs,
    )
    from pipeline.research.guide_correction_runtime import shared_original_correction_allocation
    from pipeline.research.guide_corrections import execution_profile
    from pipeline.research.guide_delivery import (
        merge_original_records,
        packet_original_records,
        phase_original_records,
    )
    from pipeline.research.guide_owner_inputs import verify_native_producer

    now = time.time() if now_unix is None else now_unix
    if not now < request.absolute_deadline_unix <= now + request.duration_seconds:
        raise ValueError("Finish requires its separately approved finite current window")
    if execution_profile(client) != request.current_profile:
        raise ValueError("Finish actual current code/settings differ from the reviewed profile")
    roots = {key: Path(value) for key, value in request.roots.items()}
    for reference in (request.user_instruction, request.worker_audit, *request.review_artifacts):
        verify_artifact_binding(reference, roots)
    audit = verify_artifact_binding(request.worker_audit, roots).value
    original, attempt, runtime = _verify_old_execution(request)
    if Path(request.output_path).resolve().name != request.child_run_id:
        raise ValueError("Finish output directory must identify its exact child run")
    if audit.get("live_workers") != [] or original.execution.child_run_id not in audit.get("run_ids", []):
        raise ValueError("Finish requires the independently reviewed no-live-worker audit")
    directory = Path(request.output_path).resolve()
    if any(directory.is_relative_to(Path(path).resolve()) or Path(path).resolve().is_relative_to(directory)
            for path in roots.values()):
        raise ValueError("Finish output overlaps its protected historical inputs")
    if directory.exists() and any(path.name != "stage-ownership" for path in directory.iterdir()):
        from pipeline.research.results import read_manifest
        existing = read_manifest(directory)
        if (existing["frozen"].get("guide_interrupted_finish", {}).get("request_sha256")
                != digest(request.model_dump(mode="json")) or existing["frozen"]["run_id"] != request.child_run_id):
            raise ValueError("Finish requires a fresh receiver or its exact unchanged interrupted recovery")
    parent = roots[original.parent_manifest.root_id]
    original_roots = {key: Path(value) for key, value in request.input_roots.items()}
    if any(key not in roots or roots[key].resolve() != value.resolve() for key, value in original_roots.items()):
        raise ValueError("Finish cannot remap the original input recipe namespace")
    inputs = load_parent_inputs(parent, original.page_id, seed_root=Path(request.seed_root), lineage_roots=original_roots)
    if inputs.owner_inputs is None or inputs.selection != inputs.owner_inputs.selection:
        raise ValueError("Finish lacks its original accepted source and selection owners")
    from pipeline.research.guide_owner_prose import owner_prose_correction_checkpoint
    _, checkpoint, _ = owner_prose_correction_checkpoint(inputs, original.work_scope, roots=roots)
    # The original correction enters composition with this qualified planning
    # owner, which also retains the planner's actually delivered originals.
    inputs = replace(inputs, owner_inputs=checkpoint.owner_inputs)
    candidate = request.candidate
    if (candidate.page_id != original.page_id or candidate.depiction_key != original.depiction_key
            or candidate.link_state != "compiled" or candidate.saved_output != request.saved_output):
        raise ValueError("Finish changed its saved complete-guide candidate")
    prepared = validate_authoring_artifacts(candidate, roots,
        native_origins=inputs.owner_inputs.provenance.native_origins)
    from pipeline.research.guide_workflow import authoring_basis_with_entry_dispositions
    basis = authoring_basis_with_entry_dispositions(inputs.basis, inputs.selection_proposal.questions,
        library=inputs.library, offered_evidence_ids=inputs.owner_inputs.authorized_original_ids,
        entries=inputs.entries, selection=inputs.selection)
    validate_composition_owner(candidate, roots, owner=inputs.owner_inputs, basis=basis, library=inputs.library)
    if (prepared.mode != "complete_guide" or not prepared.structurally_complete
            or prepared.status == "links_pending" or prepared.selection_sha256 != digest(inputs.selection.model_dump(mode="json"))):
        raise ValueError("Finish cannot promote a partial or differently selected manuscript")
    bound = read_model(candidate.bound_prose, roots, BoundAuthorProse)
    if candidate.producer.body_phase.root_id != attempt.root_id:
        raise ValueError("Finish must retain the interrupted attempt's actual body producer")
    body = _completed_phase(attempt, candidate.producer.body_phase.path)
    verify_native_producer(attempt, body)
    caption_assignment = read_model(candidate.producer.caption_assignment, roots, CaptionAssignment)
    originals = merge_original_records(checkpoint.planning_inputs.original_records, phase_original_records(body),
        {row["evidence_id"]: row for row in caption_assignment.source_records})
    prior_phases = {}
    if request.prior_review is not None:
        review = read_model(request.prior_review, roots, GuideReviewArtifactsV1)
        if review.saved_output != request.saved_output:
            raise ValueError("Finish retained reviews belong to a different manuscript")
        for reference in [review.source_review, *review.reader_reviews]:
            if reference.root_id != attempt.root_id:
                raise ValueError("Finish retained review has an unexpected native origin")
            phase = _completed_phase(attempt, reference.path)
            verify_native_producer(attempt, phase)
            prior_phases[reference.path] = phase
            _restore_records(inputs.library, list(phase_original_records(phase).values()))
        if len(prior_phases) != 7 or request.max_review_calls != 0:
            raise ValueError("A completely reviewed manuscript permits zero new model calls")
    elif request.max_review_calls < 7:
        raise ValueError("An unreviewed guide needs the complete source and six-view review allowance")
    _restore_records(inputs.library, list(originals.values()))
    _restore_records(inputs.library, list(packet_original_records(bound.source_packet).values()))
    role = original.page_id + "-review"
    remaining = runtime["limits"][role] - runtime.get("counters", {}).get(role, 0)
    allocation_request = (original.model_copy(update={"execution": original.execution.model_copy(update={
        "child_run_id": request.child_run_id, "output_path": request.output_path})}) if directory.exists()
        and (directory / "run-manifest.json").is_file() else original)
    allocation = shared_original_correction_allocation(inputs.owner_inputs, allocation_request, Path(request.campaign_path))
    claim_path = finish_claim_directory(request, original, allocation) / "claim.json"
    if claim_path.exists() and json.loads(claim_path.read_bytes()) != finish_accounting_claim(request, original, allocation):
        raise ValueError("Interrupted attempt already has a different finish receiver grant")
    from pipeline.research.guide_correction_runtime import implementation_retest_accounting
    spent = implementation_retest_accounting(Path(request.campaign_path), original.execution.child_run_id)
    if request.max_review_calls > min(remaining, original.execution.configuration["codex_run_max_calls"] - spent["used_calls"],
            allocation["remaining"]["codex_run_max_calls"]):
        raise ValueError("Finish cannot increase original unused review or shared call allowances")
    tokens = min(allocation["remaining"]["codex_run_max_tokens"],
        original.execution.configuration["codex_run_max_tokens"] - spent["used_tokens"])
    if request.max_tokens > tokens:
        raise ValueError("Finish cannot increase the original unused token allowance")
    return QualifiedInterruptedFinish(request, original, inputs, attempt, allocation, remaining, prior_phases, originals, request.max_tokens)


class _ReviewOnlyTransport:
    def __init__(self, client: Any, *, page_id: str, run_id: str, max_calls: int) -> None:
        self.client, self.page_id, self.run_id, self.max_calls = client, page_id, run_id, max_calls

    def __getattr__(self, name: str) -> Any:
        return getattr(self.client, name)

    def perform_model_turn(self, body: Any, *, operation_id: str, run_id: str,
            run_dir: Path, role: str, state: Any = None) -> Any:
        names = {tool.get("name") for tool in body.get("tools", [])}
        if (run_id != self.run_id or role != self.page_id + "-review"
                or not operation_id.startswith(self.page_id + "-guide-review-0-")
                or not names or names - {"submit_guide_source_review", "submit_guide_reader_review"}):
            raise ResearchRuntimeError("Finish transport permits only the missing ordinary reviews")
        counted = sum(row["run"] == run_id for row in self.client.ledger.summary()["operations"])
        if counted >= self.max_calls and self.client.ledger.operation(run_id, operation_id) is None:
            raise ResearchRuntimeError("Finish review-only call ceiling reached")
        return self.client.perform_model_turn(body, operation_id=operation_id, run_id=run_id,
            run_dir=run_dir, role=role, state=state)


def _receiving_run(qualified: QualifiedInterruptedFinish, client: Any, ledger: Any) -> Any:
    from pipeline.common.page_catalog import load_page_catalog
    from pipeline.research.stage import (
        ResearchConfiguration,
        _preparation_inputs,
        _Run,
        _run_limits,
    )

    request, original, inputs = qualified.request, qualified.original, qualified.inputs
    configuration = dict(original.execution.configuration)
    configuration.update(codex_run_max_calls=max(1, request.max_review_calls),
        codex_run_max_tokens=qualified.remaining_tokens,
        deadline_seconds=request.duration_seconds)
    config = ResearchConfiguration.from_record(configuration)
    directory = Path(request.output_path).resolve()
    prepared = _preparation_inputs(inputs.source_seed_path.parent, directory, client, ledger,
        request.child_run_id, config, code_profile_record=qualified.attempt.manifest["frozen"],
        quality_contract=qualified.attempt.manifest["frozen"].get("guide_quality_policy"))
    frozen = {**prepared.frozen, "guide_interrupted_finish": {
        "schema_version": "guide_interrupted_finish_lineage.v1", "request_sha256": digest(request.model_dump(mode="json")),
        "original_run_id": original.execution.child_run_id, "original_frozen_digest": qualified.attempt.manifest["frozen_digest"],
        "original_request_sha256": digest(original.model_dump(mode="json")),
        "original_deadline_unix": original.execution.absolute_deadline_unix,
        "absolute_deadline_unix": request.absolute_deadline_unix,
        "max_review_calls": request.max_review_calls, "native_writer_replayed": False,
        "accounting_claim_sha256": digest(finish_accounting_claim(request, original, qualified.allocation))}}
    directory.mkdir(parents=True, exist_ok=True)
    manifest_path = directory / "run-manifest.json"
    if manifest_path.exists():
        from pipeline.research.results import read_manifest
        manifest = read_manifest(directory)
        if manifest["frozen"] != frozen:
            raise ResearchRuntimeError("Finish receiver code/settings changed; preserve and inspect it")
    else:
        atomic_bytes(directory / "source_manifest.json", prepared.manifest_bytes)
        atomic_bytes(directory / "inputs" / prepared.snapshots.name, prepared.snapshots.read_bytes())
        manifest = dict(schema_version="research_run.v1", frozen=frozen, frozen_digest=digest(frozen), artifacts={
            "source_manifest.json": sha256(prepared.manifest_bytes).hexdigest(),
            "inputs/" + prepared.snapshots.name: sha256(prepared.snapshots.read_bytes()).hexdigest()})
        atomic_json(manifest_path, manifest)
    catalog = load_page_catalog(directory / "source_manifest.json")
    limits = {key: 0 for key in _run_limits(catalog, config, (original.page_id,))}
    limits[original.page_id + "-review"] = min(qualified.remaining_review_calls, request.max_review_calls)
    state = RunState(directory, frozen, limits, deadline_seconds=request.duration_seconds,
        absolute_deadline_unix=request.absolute_deadline_unix)
    transport = _ReviewOnlyTransport(client, page_id=original.page_id, run_id=request.child_run_id,
        max_calls=request.max_review_calls)

    class FinishRun(_Run):
        def phase(self, page_id: str, name: str, role: str, model: Any, instruction: str,
                packet: dict[str, Any], **kwargs: Any) -> Any:
            from pipeline.research.guide_correction_inputs import _restore_records
            from pipeline.research.guide_delivery import phase_original_records
            from pipeline.research.stage import _Phase

            path = f"editorial/{page_id}/{name}.json"
            if page_id != original.page_id or role != original.page_id + "-review" or not name.startswith("guide-review-0-"):
                raise ResearchRuntimeError("Finish cannot invoke research, selection, planning, caption or body work")
            retained = qualified.prior_phases.get(path)
            if retained is None:
                kwargs["source_tools"] = False
                return super().phase(page_id, name, role, model, instruction, packet, **kwargs)
            # Discovery handles grant access only; their absence in the new
            # tool-free receiver changes neither delivered facts nor judgment.
            def core(value: Mapping[str, Any]) -> dict[str, Any]:
                return {key: item for key, item in value.items() if key != "source_discovery_leads"}
            if core(retained.packet) != core(packet):
                changed = sorted(key for key in set(retained.packet) | set(packet)
                    if core(retained.packet).get(key) != core(packet).get(key))
                self.save("finish/retained-review-input-mismatch.json", dict(path=path,
                    changed_top_level_keys=changed, old_input_sha256=digest(retained.packet),
                    new_input_sha256=digest(packet), new_packet=packet))
                raise ResearchRuntimeError("Retained review input changed; no fresh fallback is permitted: " + ", ".join(changed))
            payload = model.model_validate_json(canonical_bytes(retained.artifact["payload"]))
            originals = phase_original_records(retained)
            _restore_records(self.library, list(originals.values()))
            validator = kwargs.get("semantic_validator")
            if validator is not None:
                validator(payload, set(originals))
            return _Phase(payload, retained.artifact["history"], set(originals),
                retained.artifact["header"]["model_operation_id"], path, originals)

    run = FinishRun(directory, transport, ledger, request.child_run_id, config, inputs.library,
        catalog, manifest, state)
    from pipeline.research.inputs import load_capture_input
    retained = load_capture_input(prepared.snapshots,
        destination_store=directory / "sources/objects")
    retain_finish_reader_views(inputs.library, retained.store)
    run.qualified_artifact_roots = {**{key: Path(value) for key, value in request.roots.items()}, **inputs.artifact_roots}
    return run


def retain_finish_reader_views(library: Any, destination: Any) -> tuple[str, ...]:
    """Retain qualified historical reader identities alongside the latest view.

    The latest view already supplies their captures and raw objects. Keeping
    just that latest view loses the earlier view identifiers used by source
    journals when the ordinary next-guide loader reopens this receiver.
    """
    selected = set(library.source_view.capture_digests)
    views = {view.digest: view for view in getattr(library, "_retained_reader_views", {}).values()}
    with destination.verification_batch():
        for key, view in sorted(views.items()):
            if not set(view.capture_digests).issubset(selected):
                raise ValueError("Retained finish reader view exceeds the qualified capture selection")
            destination.put_view(view)
    return tuple(sorted(views))


@historical_verification_operation
def execute_interrupted_finish(request_path: Path, *, client: Any) -> Any:
    """Root-authorized execution; append a receiver and retain every old byte."""
    from pipeline.research.guide_authoring import (
        BoundAuthorProse,
        PreparedGuidePlan,
        decode_plan_proposal,
    )
    from pipeline.research.guide_corrections import _story_context
    from pipeline.research.guide_owner_inputs import persist_current_owner_inputs
    from pipeline.research.guide_retained_authoring import load_retained_context
    from pipeline.research.guide_review import review_guide
    from pipeline.research.guide_workflow import (
        authoring_basis_with_entry_dispositions,
        save_guide_views,
    )

    request = GuideInterruptedFinishRequest.model_validate_json(request_path.read_bytes())
    directory = Path(request.output_path).resolve()
    exclude_current_output(directory)
    if (directory / "guide-report.json").is_file():
        from pipeline.research.results import read_research_result
        return read_research_result(directory)
    qualified = qualify_interrupted_finish(request, client=client)
    original, inputs, attempt = qualified.original, qualified.inputs, qualified.attempt
    ledger = client.ledger
    if Path(ledger.path).resolve() != Path(request.campaign_path).resolve():
        raise ValueError("Finish client uses a different authoritative ledger")
    with run_lock(attempt.path / "stage-ownership"), run_lock(directory / "stage-ownership"):
        _verify_old_execution(request)
        run = _receiving_run(qualified, client, ledger)
        if "source-view.json" not in run.manifest["artifacts"]:
            run.save("source-view.json", run.library.manifest())
        run.save("finish/request.json", request.model_dump(mode="json"))
        claim = finish_accounting_claim(request, original, qualified.allocation)
        admission_dir = finish_claim_directory(request, original, qualified.allocation)
        admission_dir.mkdir(parents=True, exist_ok=True)
        with run_lock(admission_dir / "ownership"):
            for name, value in (("request.json", request.model_dump(mode="json")), ("claim.json", claim)):
                target = admission_dir / name
                raw = canonical_bytes(value) + b"\n"
                if target.exists() and target.read_bytes() != raw:
                    raise ValueError("Finish accounting admission changed its one immutable receiver slot")
                atomic_bytes(target, raw)
        run.save("finish/accounting-claim.json", claim)
        run.save_exact("finish/original-manifest.json", (attempt.path / "run-manifest.json").read_bytes())
        run.save_exact("finish/original-runtime.json", (attempt.path / "runtime-state.json").read_bytes())
        if "finish/original-accounting.json" not in run.manifest["artifacts"]:
            run.save("finish/original-accounting.json", json.loads(Path(request.campaign_path).read_bytes()))
        # The old worker is retired as interrupted, not accepted. All original
        # files and request/deadline bytes remain untouched. Snapshots precede it.
        ledger.close_run(original.execution.child_run_id, "incomplete")
        allocation = qualified.allocation
        ledger.attach_run(request.child_run_id, max_calls=run.config.codex_run_max_calls,
            max_tokens=run.config.codex_run_max_tokens)
        ledger.bind_shared_allocation(allocation["parent_manifest_sha256"],
            ancestor_run_id=allocation["ancestor_run_id"], members=[*allocation["linked_roots"], request.child_run_id],
            max_calls=allocation["original_max_calls"], max_tokens=allocation["original_max_tokens"],
            active_child_run_id=request.child_run_id)
        if request.max_review_calls:
            ledger.protect(request.child_run_id, original.page_id + "-review", 7,
                tokens_per_call=client.max_input_tokens + client.max_output_tokens)
        if "finish/original-allocation.json" not in run.manifest["artifacts"]:
            run.save("finish/original-allocation.json", allocation)
        run.state.transition("researching")
        roots = artifact_roots(run, inputs.owner_inputs)
        prepared = validate_saved_output(read_model(request.saved_output, roots, SavedGuideOutputV1), roots)
        local = save_guide_views(run, prepared, revision=request.candidate.revision_key)
        authored = request.candidate.model_copy(update={"saved_output": GuideArtifactBinding.model_validate(local["saved_output"])})
        authoring_ref = qualify_output(run, authored, owner=inputs.owner_inputs)
        # Persist only unchanged already-qualified source/entry/selection owners.
        prefix = f"editorial/{original.page_id}/"
        from pipeline.research.guide_corrections import _entry_return_payload
        run.save(prefix + "guide-entries.json", _entry_return_payload(inputs.entries, retained_owner=inputs.owner_inputs))
        run.save(prefix + "guide-selection.json", inputs.selection.model_dump(mode="json"))
        owner_state_path = persist_current_owner_inputs(run, inputs.owner_inputs, depiction_key=original.depiction_key,
            authoring_artifacts=authored, authoring_reference=authoring_ref)
        roots = artifact_roots(run, inputs.owner_inputs)
        bound = read_model(authored.bound_prose, roots, BoundAuthorProse)
        plan = read_model(authored.prepared_plan, roots, PreparedGuidePlan)
        proposal_raw = verify_artifact_binding(authored.plan_proposal, roots).value
        proposal = decode_plan_proposal(proposal_raw.get("payload", proposal_raw))
        basis = authoring_basis_with_entry_dispositions(inputs.basis, inputs.selection_proposal.questions,
            library=run.library, offered_evidence_ids=inputs.owner_inputs.authorized_original_ids,
            entries=inputs.entries, selection=inputs.selection)
        body_phase_raw = verify_artifact_binding(authored.producer.body_phase, roots).value
        body_packet = json.loads(body_phase_raw["history"][0]["content"])
        marker = body_packet.get("retained_authoring_context")
        if marker:
            effective = load_retained_context(marker, roots=roots, library=run.library).effective
        else:
            from pipeline.research.guide_owner_inputs import qualified_loaded_planning_inputs
            from pipeline.research.guide_retained_authoring import planning_context
            effective = planning_context(qualified_loaded_planning_inputs(inputs), library=run.library).effective
        caption = read_model(authored.producer.prepared_caption, roots,
            __import__('pipeline.research.guide_caption', fromlist=['PreparedCaption']).PreparedCaption)
        checked = review_guide(run, prepared_draft=prepared, selection=inputs.selection, prepared_plan=plan,
            basis=basis, cast=inputs.entries.cast, story_context=_story_context(inputs.entries, inputs.selection_proposal, basis),
            max_turns=min(run.config.review_check_turns, max(1, request.max_review_calls // 7)),
            phase_prefix="guide-review-0", source_tools=False, bound_prose=bound, plan_proposal=proposal,
            entries=inputs.entries, selection_proposal=inputs.selection_proposal, owner_inputs=inputs.owner_inputs,
            current_delivery_records=qualified.original_records,
            **({"effective_public_obligations": effective} if effective is not None else {}),
            **({"aag_caption": caption} if bound.source_packet.get("aag_visual_component") or bound.source_packet.get("aag_web_component") else {}))
        review_path = prefix + "guide-review-result-0.json"
        run.save(review_path, TypeAdapter(type(checked)).dump_python(checked, mode="json"))
        from pipeline.research.guide_owner_inputs import owner_producer_binding
        def phase_ref(path: str) -> GuideArtifactBinding:
            return (attempt.read(path, manifested=True)[1] if path in qualified.prior_phases
                else owner_producer_binding(run, path))
        audit_path = prefix + "guide-review-0-source-metadata-audit.json"
        reviewed = GuideReviewArtifactsV1(authoring=authoring_ref, saved_output=authored.saved_output,
            review_result=owner_producer_binding(run, review_path), source_review=phase_ref(checked.phase_paths[0]),
            reader_reviews=[phase_ref(path) for path in checked.phase_paths[1:]],
            metadata_audit=owner_producer_binding(run, audit_path), page_sha256=prepared.page_sha256,
            selection_sha256=prepared.selection_sha256, plan_sha256=prepared.plan_sha256,
            view_sha256={view.key.removeprefix("view-"): view.display_sha256 for view in checked.views})
        reviewed_ref = save_record(run, reviewed, category="reviewed-outputs", page_id=original.page_id)
        progress = current_progress(run, original.page_id)
        progress.selected_output = progress.saved_outputs[-1]
        progress.completed_review = reviewed_ref
        progress.latest_stage = "review_completed"
        save_progress(run, progress)
        owner_state_path = persist_current_owner_inputs(run, inputs.owner_inputs, depiction_key=original.depiction_key,
            authoring_artifacts=authored, authoring_reference=authoring_ref, review_artifacts=reviewed_ref,
            current_state_path=owner_state_path)
        row = progress_row(run, original.page_id, dict(complete=checked.passed,
            status="preview_ready" if checked.passed else "incomplete", blockers=list(checked.gaps),
            owner_input_state=owner_state_path, human_approval=False,
            cast_validation="passed" if checked.cast_semantic_review is not None else "not_applicable" if inputs.entries.cast is None else "failed"))
        report = dict(schema_version="guide_preview_report.v3", route="interrupted-guide-finish",
            operation="guide_generation", catalog_state="not_assembled", run_id=run.run_id,
            frozen_digest=run.manifest["frozen_digest"], human_approval=False,
            normal_discovery_run=False, native_writer_replayed=False,
            complete=checked.passed, status=row["status"], pages={original.page_id: row},
            lineage=run.manifest["frozen"]["guide_interrupted_finish"])
        run.save("guide-report.json", report)
        run.state.transition("preview_ready" if checked.passed else "incomplete")
        ledger.close_run(run.run_id, "complete" if checked.passed else "incomplete")
        _verify_old_execution(request)
    from pipeline.research.results import read_research_result
    result = read_research_result(directory)
    # Prove the resulting boundary is usable by the ordinary next correction,
    # including its independently sourced current owner and foreign producers.
    from pipeline.research.guide_correction_inputs import load_parent_inputs
    readback = load_parent_inputs(directory, original.page_id,
        seed_root=Path(request.seed_root).parent / (request.child_run_id + "-readback"),
        _seed_root_id="finish-readback-" + digest(request.child_run_id)[:16])
    if (readback.prepared_draft != prepared or readback.owner_inputs.selection != inputs.selection
            or readback.authoring_artifacts.producer != authored.producer):
        raise ValueError("Finished guide does not reproduce through ordinary saved-input loading")
    return result


@historical_verification_operation
def verify_saved_finish_result(root: Path, manifest: Mapping[str, Any], report: Mapping[str, Any]) -> None:
    """Cold-check the exact old producers and new saved manuscript, never a green label."""
    from pipeline.research.guide_owner_inputs import (
        owner_bundle_from_state,
        parse_owner_input_state,
        verify_bundle_bindings,
    )

    if (report.get("route") != "interrupted-guide-finish" or report.get("normal_discovery_run") is not False
            or report.get("native_writer_replayed") is not False or report.get("human_approval") is not False
            or report.get("lineage") != manifest["frozen"].get("guide_interrupted_finish")):
        raise ValueError("Saved finish changed its explicit recovery or approval identity")
    for name in ("finish/request.json", "finish/accounting-claim.json", "finish/original-manifest.json", "finish/original-runtime.json", "finish/original-accounting.json"):
        if name not in manifest["artifacts"]:
            raise ValueError("Saved finish omitted its original proof snapshots")
    request = GuideInterruptedFinishRequest.model_validate_json((root / "finish/request.json").read_bytes())
    lineage = report["lineage"]
    if (lineage.get("request_sha256") != digest(request.model_dump(mode="json"))
            or request.child_run_id != manifest["frozen"]["run_id"]
            or str(root.resolve()) != str(Path(request.output_path).resolve())
            or not _finish_profile_matches(manifest["frozen"], request)
            or digest(json.loads((root / "finish/accounting-claim.json").read_bytes())) != lineage.get("accounting_claim_sha256")
            or lineage.get("max_review_calls") != request.max_review_calls
            or lineage.get("absolute_deadline_unix") != request.absolute_deadline_unix
            or sha256((root / "finish/original-manifest.json").read_bytes()).hexdigest() != request.attempt_manifest.raw_sha256
            or sha256((root / "finish/original-runtime.json").read_bytes()).hexdigest() != request.attempt_runtime.raw_sha256):
        raise ValueError("Saved finish changed its approved request, code, window or old snapshots")
    original, _, _ = _verify_old_execution(request,
        campaign_snapshot=json.loads((root / "finish/original-accounting.json").read_bytes()))
    page_id = original.page_id
    state_path = manifest.get("guide_owner_input_states", {}).get(page_id)
    if state_path is None or state_path not in manifest["artifacts"]:
        raise ValueError("Saved finish lacks its ordinary current-owner proof")
    state = parse_owner_input_state(json.loads((root / state_path).read_bytes()))
    if state.frozen_digest != manifest["frozen_digest"] or state.page_id != page_id:
        raise ValueError("Saved finish owner state changed its current frozen identity")
    from pipeline.research.guide_correction_inputs import _completed_phase, _Root
    from pipeline.research.guide_owner_inputs import verify_native_producer
    current = _Root(state.producer_root_id, root)
    roots = {**{key: Path(value) for key, value in state.artifact_roots.items()}, state.producer_root_id: root}
    verify_bundle_bindings(owner_bundle_from_state(state, current.manifest_binding), roots)
    if state.authoring_output is None or state.reviewed_output is None:
        raise ValueError("Saved finish lacks its qualified manuscript and complete reviews")
    authored = read_model(state.authoring_output, roots, GuideAuthoringArtifactsV1)
    prepared = validate_authoring_artifacts(authored, roots, native_origins=state.native_origins)
    if (authored.producer != request.candidate.producer or prepared.page_sha256
            != read_model(request.saved_output, roots, SavedGuideOutputV1).page_sha256):
        raise ValueError("Saved finish replaced its original native manuscript")
    reviewed = read_model(state.reviewed_output, roots, GuideReviewArtifactsV1)
    if reviewed.authoring != state.authoring_output or reviewed.saved_output != authored.saved_output:
        raise ValueError("Saved finish reviews belong to a different authored manuscript")
    raw = verify_artifact_binding(reviewed.review_result, roots).value
    for reference in (reviewed.source_review, *reviewed.reader_reviews):
        producer_root = _Root(reference.root_id, roots[reference.root_id])
        phase = _completed_phase(producer_root, reference.path)
        verify_native_producer(producer_root, phase)
        expected = (raw["source_review"] if reference == reviewed.source_review else
            raw["reader_reviews"][list(reviewed.reader_reviews).index(reference)]["review"])
        if phase.artifact["payload"] != expected:
            raise ValueError("Saved finish substituted a native review verdict")
    passed = not raw["gaps"]
    row = report["pages"][page_id]
    from pipeline.research.guide_authoring import PreparedGuidePlan, authored_fields
    from pipeline.research.guide_review import (
        DISCLOSURE_POLICY,
        GuideReaderReview,
        GuideSourceReview,
        guide_review_views,
        validate_reader_review,
        validate_source_review,
    )
    views = guide_review_views(prepared.page)
    if (len(raw["reader_reviews"]) != 6 or len(raw["phase_paths"]) != 7
            or raw["disclosure_policy"] != DISCLOSURE_POLICY
            or raw["selection_sha256"] != prepared.selection_sha256 or raw["plan_sha256"] != prepared.plan_sha256
            or reviewed.view_sha256 != {view.key.removeprefix("view-"): view.display_sha256 for view in views}):
        raise ValueError("Saved finish changed its exact six-view, plan or disclosure coverage")
    source_root = _Root(reviewed.source_review.root_id, roots[reviewed.source_review.root_id])
    source_phase = _completed_phase(source_root, reviewed.source_review.path)
    validate_source_review(GuideSourceReview.model_validate(raw["source_review"]),
        field_paths=set(authored_fields(prepared.page)), view_keys={view.key for view in views},
        **({"aag_web_review": source_phase.packet["aag_web_review"]} if "aag_web_review" in source_phase.packet else {}))
    for expected, entry, reference in zip(views, raw["reader_reviews"], reviewed.reader_reviews, strict=True):
        reader_root = _Root(reference.root_id, roots[reference.root_id])
        phase = _completed_phase(reader_root, reference.path)
        if (entry["view_keys"] != [expected.key] or entry["display_sha256"] != expected.display_sha256
                or phase.packet.get("view", {}).get("key") != expected.key
                or phase.packet["view"]["markdown"] != expected.markdown):
            raise ValueError("Saved finish borrowed a reader verdict from another display")
        validate_reader_review(GuideReaderReview.model_validate(entry["review"]),
            applicable_dimensions=tuple(phase.packet["dimensions"]))
    if (report.get("complete") is not passed or row.get("complete") is not passed
            or (report.get("status") == "preview_ready") is not passed
            or raw["page_sha256"] != prepared.page_sha256):
        raise ValueError("Saved finish completion contradicts its actual source and six-view checks")
    if passed and (raw["source_review"]["disposition"] != "pass"
            or any(item["review"]["disposition"] != "pass" for item in raw["reader_reviews"])
            or prepared.gaps or read_model(authored.prepared_plan, roots, PreparedGuidePlan).gaps
            or not prepared.structurally_complete
            or state.entries.cast is not None and (raw.get("cast_semantic_review") or {}).get("disposition") != "pass"):
        raise ValueError("Saved finish cannot report success over failed native or structural checks")


def main() -> None:
    """Use the same subscription client/settings as the ordinary correction CLI."""
    import argparse

    from pipeline.ai.codex_research_client import CodexResearchClient
    from pipeline.ai.config import AISettings
    from pipeline.ai.research_tokens import CodexTokenEstimate
    from pipeline.research.codex_runtime import CodexCampaignLedger

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--qualify-only", action="store_true")
    args = parser.parse_args()
    request = GuideInterruptedFinishRequest.model_validate_json(args.request.read_bytes())
    roots = {key: Path(value) for key, value in request.roots.items()}
    original = parse_correction_request_json(canonical_bytes(verify_artifact_binding(request.original_request, roots).value))
    campaign = json.loads(Path(request.campaign_path).read_bytes())
    settings = AISettings()
    if not settings.provider_ready:
        raise ResearchRuntimeError("Qualified Codex subscription execution is unavailable")
    ledger = CodexCampaignLedger(Path(request.campaign_path), campaign["campaign_id"],
        max_calls=campaign["max_calls"], max_tokens=campaign["max_tokens"], require_existing=True)
    client = CodexResearchClient(ledger, executable=settings.codex_executable,
        model=request.current_profile.model, reasoning_effort=request.current_profile.reasoning_effort,
        timeout_seconds=request.current_profile.request_timeout_seconds,
        max_input_tokens=original.execution.configuration["max_input_tokens"],
        max_output_tokens=original.execution.configuration["max_output_tokens"],
        input_counter=CodexTokenEstimate(request.current_profile.model))
    if args.qualify_only:
        before = Path(request.campaign_path).read_bytes()
        qualified = qualify_interrupted_finish(request, client=client)
        if Path(request.campaign_path).read_bytes() != before:
            raise ValueError("Read-only finish qualification changed campaign accounting")
        output = dict(qualified=True, claimed=False, dispatched=False,
            request_sha256=digest(request.model_dump(mode="json")),
            source="saved_native_manuscript_not_normal_discovery", max_review_calls=request.max_review_calls,
            retained_review_phases=len(qualified.prior_phases), campaign_unchanged=True)
    else:
        result = execute_interrupted_finish(args.request, client=client)
        output = dict(complete=result.complete, status=result.status,
            report_path=str(result.report_path), pages=result.pages)
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()

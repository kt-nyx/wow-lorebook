"""Pure correction admission binds real local artifacts without creating a run."""

from __future__ import annotations

import json
from dataclasses import asdict, replace
from hashlib import sha256

import pytest
from pydantic import ValidationError

from pipeline.research.guide_correction_contracts import (
    CorrectionContractProblem,
    GuideArtifactBinding,
    GuideCorrectionAdjudication,
    GuideCorrectionChange,
    GuideCorrectionCheckResult,
    GuideCorrectionExecution,
    GuideCorrectionExecutionProfile,
    GuideCorrectionInputRole,
    GuideCorrectionJustification,
    GuideCorrectionMutation,
    GuideCorrectionRecordBinding,
    GuideCorrectionRequest,
    GuideCorrectionSnapshot,
    GuideCorrectionSourceBindings,
    GuideDecisionSuccessor,
    validate_correction_request,
    validate_decision_successor,
    verify_artifact_binding,
)
from pipeline.research.runtime import canonical_bytes, digest
from pipeline.research.stage import ResearchConfiguration


def record_digest(value):
    return digest(value.model_dump(mode="json"))


def save_binding(root, name, value, *, member=None, pretty=False):
    raw = (
        json.dumps(value, indent=2, ensure_ascii=False).encode()
        if pretty
        else canonical_bytes(value)
    )
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return GuideArtifactBinding(
        root_id="parent",
        path=name,
        raw_sha256=sha256(raw).hexdigest(),
        canonical_payload_sha256=digest(value if member is None else value[member]),
        json_member=member,
    )


@pytest.fixture
def correction(tmp_path):
    root = tmp_path / "parent"
    frozen = {"run_id": "research-codex-parent", "campaign_id": "shared"}
    manifest = save_binding(
        root,
        "run-manifest.json",
        {
            "schema_version": "research_run.v1",
            "frozen": frozen,
            "frozen_digest": digest(frozen),
            "artifacts": {},
        },
    )
    payload = save_binding(
        root, "verified-input.json", {"payload": {"id": "retained"}}, member="payload"
    )
    roles = tuple(
        GuideCorrectionInputRole(role=role, artifacts=(payload,))
        for role in (
            "reconciled_research",
            "boundary",
            "source_reader",
            "capture_view",
            "registry",
            "source_actions",
            "source_deliveries",
            "original_evidence",
            "candidate_inventory",
            "entries",
            "questions",
            "page",
            "child_metadata",
            "selection",
            "selection_proposal",
            "plan_proposal",
            "prepared_plan",
            "author_draft",
            "prepared_draft",
            "review",
            "quest_universe",
            "story_decisions",
            "maps",
            "provider_proof",
            "offers",
        )
    )
    sources = GuideCorrectionSourceBindings(
        reader_view_sha256=digest("reader"),
        capture_view_sha256=digest("capture"),
        registry_sha256=digest("registry"),
        delivery_scope_sha256=digest("delivered"),
    )
    page_hash = digest("exact page")
    justification = GuideCorrectionJustification(
        finding_id="finding-1",
        proposer_id="entry-proposer",
        kind="material_finding",
        required_owner="entries",
        target_keys=("story-1",),
        severity="material",
        support="supported",
        original_evidence_ids=("ev-original",),
        original_artifacts=(payload,),
        explanation="A supported significant story has no qualified invitation.",
    )
    adjudication = GuideCorrectionAdjudication(
        adjudication_id="adjudication-1",
        adjudicator_id="source-reviewer",
        adjudicator_kind="agent",
        justification_sha256=record_digest(justification),
        parent_manifest_raw_sha256=manifest.raw_sha256,
        page_id="zone-fixture",
        page_sha256=page_hash,
        source_bindings_sha256=record_digest(sources),
        required_owner="entries",
        target_keys=("story-1",),
        verdict="uphold_material",
        original_evidence_ids=("ev-original",),
        reason="Exact local originals support reconsidering that entry; qualification remains required.",
    )
    execution = GuideCorrectionExecution(
        child_run_id="research-codex-child",
        output_path=str(tmp_path / "research-codex-child"),
        campaign_id="shared",
        campaign_max_calls=1200,
        campaign_max_tokens=40000000,
        configuration=asdict(ResearchConfiguration()),
        absolute_deadline_unix=1500.0,
        profile=GuideCorrectionExecutionProfile(
            model="qualified-model",
            reasoning_effort="medium",
            request_timeout_seconds=1800,
            counter_sha256=digest("counter"),
            code_sha256=digest("code"),
            prompts_sha256=digest("prompts"),
            schemas_sha256=digest("schemas"),
        ),
    )
    preserved = (
        GuideCorrectionRecordBinding(
            target_key="retained-chapter", field_name="text", canonical_sha256=digest("unchanged")
        ),
    )
    request = GuideCorrectionRequest(
        parent_run_id=frozen["run_id"],
        parent_manifest=manifest,
        correction_root_run_id=frozen["run_id"],
        root_manifest=manifest,
        page_id="zone-fixture",
        depiction_key="persistent-opening",
        parent_page_sha256=page_hash,
        owner="entries",
        kind="missing_entry",
        affected_keys=("story-1",),
        allowed_mutations=(GuideCorrectionMutation(target_key="story-1", field_name="entries"),),
        preserved_records=preserved,
        question_revisions={"start-question": digest("question revision")},
        inputs=roles,
        sources=sources,
        justification=justification,
        justification_artifact=save_binding(
            root, "justification.json", justification.model_dump(mode="json")
        ),
        adjudication=adjudication,
        adjudication_artifact=save_binding(
            root, "adjudication.json", adjudication.model_dump(mode="json")
        ),
        required_checks=(
            "owner_validation",
            "source_qualification",
            "map_qualification",
            "selection_finalization",
            "plan_finalization",
            "draft_preservation",
            "link_compilation",
            "source_review",
            "distinct_view_reader_reviews",
            "publication_scope",
        ),
        execution=execution,
    )
    snapshot = GuideCorrectionSnapshot(
        parent_run_id=request.parent_run_id,
        parent_manifest=manifest,
        correction_root_run_id=request.correction_root_run_id,
        root_manifest=manifest,
        campaign_id="shared",
        campaign_max_calls=1200,
        campaign_max_tokens=40000000,
        page_id=request.page_id,
        depiction_key=request.depiction_key,
        page_sha256=page_hash,
        inputs=roles,
        sources=sources,
        qualified_evidence_ids=frozenset({"ev-original"}),
        question_revisions=request.question_revisions,
        record_hashes={
            ("retained-chapter", "text"): digest("unchanged"),
            ("story-1", "entries"): digest("old entry"),
        },
        required_preserved_records=frozenset({("retained-chapter", "text")}),
    )
    return request, snapshot, {"parent": root}


def admit(correction):
    request, snapshot, roots = correction
    return validate_correction_request(request, roots=roots, snapshot=snapshot, now_unix=1000.0)


def reauthorize(request, roots, *, justification=None, adjudication=None):
    justification = justification or request.justification
    adjudication = adjudication or request.adjudication
    adjudication = adjudication.model_copy(
        update={"justification_sha256": record_digest(justification)}
    )
    return request.model_copy(
        update={
            "justification": justification,
            "adjudication": adjudication,
            "justification_artifact": save_binding(
                roots["parent"], "justification.json", justification.model_dump(mode="json")
            ),
            "adjudication_artifact": save_binding(
                roots["parent"], "adjudication.json", adjudication.model_dump(mode="json")
            ),
        }
    )


def test_supported_request_is_read_only_and_has_finite_child_identity(correction):
    request, _, roots = correction
    before = {p: p.read_bytes() for p in roots["parent"].rglob("*") if p.is_file()}
    admission = admit(correction)
    assert admission.request_sha256 == record_digest(request)
    assert admission.absolute_deadline_unix == 1500.0
    assert admission.configuration == ResearchConfiguration()
    assert not admission.canonical_output_path.exists()
    assert {p: p.read_bytes() for p in roots["parent"].rglob("*") if p.is_file()} == before


def test_raw_file_and_canonical_member_hash_domains_are_separate(tmp_path):
    value = {"payload": {"text": "Exact"}, "host": "envelope"}
    binding = save_binding(tmp_path, "pretty.json", value, member="payload", pretty=True)
    assert binding.raw_sha256 != binding.canonical_payload_sha256
    assert verify_artifact_binding(binding, {"parent": tmp_path}).value == value["payload"]
    wrong = binding.model_copy(update={"canonical_payload_sha256": binding.raw_sha256})
    with pytest.raises(CorrectionContractProblem, match="payload_hash_mismatch"):
        verify_artifact_binding(wrong, {"parent": tmp_path})


@pytest.mark.parametrize(
    "path",
    [
        "../outside.json",
        "a/../outside.json",
        "/outside.json",
        "C:/outside.json",
        "a\\b.json",
        "a//b.json",
        "./a.json",
    ],
)
def test_bindings_reject_unconfined_or_noncanonical_paths(path):
    with pytest.raises(ValidationError):
        GuideArtifactBinding(
            root_id="parent", path=path, raw_sha256="a" * 64, canonical_payload_sha256=None
        )


@pytest.mark.parametrize("fault", ["missing", "raw", "payload", "unselected_root"])
def test_missing_or_changed_artifact_refuses(correction, fault):
    request, _, roots = correction
    binding = request.inputs[0].artifacts[0]
    if fault == "missing":
        (roots["parent"] / binding.path).unlink()
    elif fault == "raw":
        (roots["parent"] / binding.path).write_bytes(b"changed")
    elif fault == "payload":
        binding = binding.model_copy(update={"canonical_payload_sha256": "0" * 64})
    else:
        roots = {}
    with pytest.raises(CorrectionContractProblem):
        verify_artifact_binding(binding, roots)


def test_symlink_escape_is_rejected_when_supported(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside.json"
    outside.write_bytes(b"{}")
    try:
        (root / "inside.json").symlink_to(outside)
    except OSError as exc:
        pytest.skip(f"Symbolic link unavailable: {exc}")
    binding = GuideArtifactBinding(
        root_id="parent",
        path="inside.json",
        raw_sha256=sha256(b"{}").hexdigest(),
        canonical_payload_sha256=digest({}),
    )
    with pytest.raises(CorrectionContractProblem, match="path_escape"):
        verify_artifact_binding(binding, {"parent": root})


@pytest.mark.parametrize(
    "fault,code",
    [
        ("page", "parent_binding_stale"),
        ("source", "source_bindings_stale"),
        ("question", "question_revision_stale"),
        ("role", "input_roles_stale"),
        ("preserved", "preserved_record_stale"),
        ("campaign", "campaign_binding_changed"),
        ("adjudication", "adjudication_stale"),
        ("evidence", "evidence_not_qualified"),
        ("checks", "downstream_check_missing"),
        ("deadline", "child_deadline_invalid"),
    ],
)
def test_current_host_authority_rejects_stale_or_incomplete_request(correction, fault, code):
    request, snapshot, roots = correction
    if fault == "page":
        request = request.model_copy(update={"parent_page_sha256": "0" * 64})
    elif fault == "source":
        request = request.model_copy(
            update={"sources": request.sources.model_copy(update={"reader_view_sha256": "0" * 64})}
        )
    elif fault == "question":
        request = request.model_copy(update={"question_revisions": {"start-question": "0" * 64}})
    elif fault == "role":
        request = request.model_copy(update={"inputs": request.inputs[1:]})
    elif fault == "preserved":
        snapshot = replace(snapshot, record_hashes={})
    elif fault == "campaign":
        request = request.model_copy(
            update={"execution": request.execution.model_copy(update={"campaign_max_calls": 1300})}
        )
    elif fault == "adjudication":
        request = reauthorize(
            request,
            roots,
            adjudication=request.adjudication.model_copy(update={"page_sha256": "0" * 64}),
        )
    elif fault == "evidence":
        snapshot = replace(snapshot, qualified_evidence_ids=frozenset())
    elif fault == "checks":
        request = request.model_copy(update={"required_checks": ("owner_validation",)})
    elif fault == "deadline":
        request = request.model_copy(
            update={
                "execution": request.execution.model_copy(update={"absolute_deadline_unix": 900.0})
            }
        )
    with pytest.raises(CorrectionContractProblem, match=code):
        admit((request, snapshot, roots))


@pytest.mark.parametrize(
    "support,severity",
    [("unsupported", "material"), ("uncertain", "material"), ("supported", "optional")],
)
def test_optional_or_unsupported_criticism_cannot_authorize_work(correction, support, severity):
    request, snapshot, roots = correction
    request = reauthorize(
        request,
        roots,
        justification=request.justification.model_copy(
            update={"support": support, "severity": severity}
        ),
    )
    with pytest.raises(CorrectionContractProblem, match="not_material_supported"):
        admit((request, snapshot, roots))


@pytest.mark.parametrize(
    "fault", ["self_review", "rejected", "missing_originals", "forged_receipt"]
)
def test_independent_supported_adjudication_is_required(correction, fault):
    request, snapshot, roots = correction
    if fault == "self_review":
        request = reauthorize(
            request,
            roots,
            adjudication=request.adjudication.model_copy(
                update={"adjudicator_id": request.justification.proposer_id}
            ),
        )
    elif fault == "rejected":
        request = reauthorize(
            request,
            roots,
            adjudication=request.adjudication.model_copy(update={"verdict": "reject"}),
        )
    elif fault == "missing_originals":
        request = reauthorize(
            request,
            roots,
            justification=request.justification.model_copy(update={"original_evidence_ids": ()}),
        )
    else:
        request = request.model_copy(
            update={
                "adjudication": request.adjudication.model_copy(
                    update={"reason": "An unrecorded changed reason"}
                )
            }
        )
    with pytest.raises(CorrectionContractProblem):
        admit((request, snapshot, roots))


@pytest.mark.parametrize("owner", ["basis", "planning", "prose"])
def test_out_of_scope_semantics_report_the_real_owner(correction, owner):
    request, snapshot, roots = correction
    request = reauthorize(
        request,
        roots,
        justification=request.justification.model_copy(update={"required_owner": owner}),
    )
    with pytest.raises(CorrectionContractProblem, match="unsupported_return_owner") as error:
        admit((request, snapshot, roots))
    assert error.value.required_owner == owner


def test_mixed_owner_and_undeclared_mutations_refuse(correction):
    request, snapshot, roots = correction
    request = reauthorize(
        request,
        roots,
        adjudication=request.adjudication.model_copy(update={"required_owner": "selection"}),
    )
    with pytest.raises(CorrectionContractProblem, match="mixed_ownership"):
        admit((request, snapshot, roots))
    request = correction[0].model_copy(
        update={
            "allowed_mutations": (
                GuideCorrectionMutation(target_key="unlisted", field_name="entries"),
            )
        }
    )
    with pytest.raises(ValidationError, match="outside the exact affected"):
        admit((request, snapshot, roots))


def test_incomplete_configuration_and_reused_run_are_invalid(correction):
    request, _, _ = correction
    config = dict(request.execution.configuration)
    config.pop("guide_revision_limit")
    with pytest.raises(ValidationError, match="saved_configuration_not_exact"):
        GuideCorrectionExecution.model_validate_json(
            canonical_bytes({**request.execution.model_dump(mode="json"), "configuration": config})
        )
    with pytest.raises(ValidationError, match="new linked child"):
        GuideCorrectionRequest.model_validate_json(
            canonical_bytes(
                {
                    **request.model_dump(mode="json"),
                    "execution": {
                        **request.execution.model_dump(mode="json"),
                        "child_run_id": request.parent_run_id,
                    },
                }
            )
        )


def test_missing_manuscript_is_explicit_not_a_historical_substitute(correction):
    request, snapshot, roots = correction
    missing = {
        "page",
        "selection",
        "selection_proposal",
        "plan_proposal",
        "prepared_plan",
        "author_draft",
        "prepared_draft",
        "review",
    }
    roles = tuple(
        GuideCorrectionInputRole(role=role.role, absence="not_yet_created")
        if role.role in missing
        else role
        for role in request.inputs
    )
    adjudication = request.adjudication.model_copy(update={"page_sha256": None})
    request = reauthorize(
        request.model_copy(update={"parent_page_sha256": None, "inputs": roles}),
        roots,
        adjudication=adjudication,
    )
    snapshot = replace(snapshot, page_sha256=None, inputs=roles)
    assert admit((request, snapshot, roots)).page_id == request.page_id


def test_deterministic_gap_can_bind_artifacts_without_invented_source_text(correction):
    request, snapshot, roots = correction
    request = reauthorize(
        request,
        roots,
        justification=request.justification.model_copy(
            update={"kind": "deterministic_functional_gap", "original_evidence_ids": ()}
        ),
        adjudication=request.adjudication.model_copy(update={"original_evidence_ids": ()}),
    )
    assert admit((request, snapshot, roots))


def test_caller_cannot_choose_a_different_correction_root(correction):
    request, snapshot, roots = correction
    frozen = {"run_id": "research-codex-other", "campaign_id": "shared"}
    other = save_binding(
        roots["parent"],
        "other-manifest.json",
        {
            "schema_version": "research_run.v1",
            "frozen": frozen,
            "frozen_digest": digest(frozen),
            "artifacts": {},
        },
    )
    request = request.model_copy(
        update={"root_manifest": other, "correction_root_run_id": "research-codex-other"}
    )
    snapshot = replace(snapshot, root_manifest=other, correction_root_run_id="research-codex-other")
    with pytest.raises(CorrectionContractProblem, match="root_not_parent"):
        admit((request, snapshot, roots))


def successor_for(request, admission, binding):
    return GuideDecisionSuccessor(
        request_sha256=admission.request_sha256,
        import_specification_sha256=admission.import_specification_sha256,
        parent_run_id=request.parent_run_id,
        correction_root_run_id=request.correction_root_run_id,
        child_run_id=request.execution.child_run_id,
        page_id=request.page_id,
        owner=request.owner,
        kind=request.kind,
        owner_decision="accepted",
        selected_result="successor",
        changes=(
            GuideCorrectionChange(
                target_key="story-1",
                field_name="entries",
                before_sha256=digest("old entry"),
                after_sha256=digest("new entry"),
            ),
        ),
        preserved_records=request.preserved_records,
        source_additions=(),
        reuse_receipts=(binding,),
        output_artifacts=(binding,),
        checks=tuple(
            GuideCorrectionCheckResult(
                check=check,
                status="passed" if check == "owner_validation" else "missing",
                artifact=binding if check == "owner_validation" else None,
            )
            for check in request.required_checks
        ),
        prose_changed=True,
        binding_only_revalidation=False,
    )


def test_successor_records_incomplete_checks_and_compares_actual_records(correction):
    request, snapshot, roots = correction
    admission = admit(correction)
    successor = successor_for(request, admission, request.inputs[0].artifacts[0])
    after = {**snapshot.record_hashes, ("story-1", "entries"): digest("new entry")}
    validate_decision_successor(
        successor,
        request,
        admission=admission,
        roots=roots,
        before_records=snapshot.record_hashes,
        after_records=after,
    )
    assert (
        all(
            check.status == "missing"
            for check in successor.checks
            if check.check != "owner_validation"
        )
        and successor.publication_approval is False
    )
    # A descriptor omitting a real changed field cannot hide it behind a pass.
    after[("sibling", "entries")] = digest("unapproved")
    with pytest.raises(CorrectionContractProblem, match="changes_undeclared"):
        validate_decision_successor(
            successor,
            request,
            admission=admission,
            roots=roots,
            before_records=snapshot.record_hashes,
            after_records=after,
        )


def test_successor_may_not_change_preserved_text_or_publish_failed_owner(correction):
    request, snapshot, roots = correction
    admission = admit(correction)
    successor = successor_for(request, admission, request.inputs[0].artifacts[0])
    after = {
        **snapshot.record_hashes,
        ("story-1", "entries"): digest("new entry"),
        ("retained-chapter", "text"): digest("drift"),
    }
    with pytest.raises(CorrectionContractProblem):
        validate_decision_successor(
            successor,
            request,
            admission=admission,
            roots=roots,
            before_records=snapshot.record_hashes,
            after_records=after,
        )
    with pytest.raises(ValidationError, match="leaves the parent selected"):
        GuideDecisionSuccessor.model_validate_json(
            canonical_bytes({**successor.model_dump(mode="json"), "owner_decision": "rejected"})
        )
    with pytest.raises(ValidationError):
        GuideDecisionSuccessor.model_validate_json(
            canonical_bytes({**successor.model_dump(mode="json"), "publication_approval": True})
        )


def rank_request(correction):
    request, snapshot, roots = correction
    binding = request.inputs[0].artifacts[0]
    roles = (
        *request.inputs,
        *(
            GuideCorrectionInputRole(role=role, artifacts=(binding,))
            for role in ("cast", "cast_proposal", "pending_rank", "rank_decision")
        ),
    )
    request = reauthorize(
        request.model_copy(
            update={
                "owner": "selection",
                "kind": "rank_coverage_reconciliation",
                "inputs": roles,
                "allowed_mutations": (
                    GuideCorrectionMutation(target_key="story-1", field_name="coverage"),
                ),
                "required_checks": (*request.required_checks, "cast_validation"),
                "preserved_records": (
                    *request.preserved_records,
                    GuideCorrectionRecordBinding(
                        target_key="story-1",
                        field_name="entries",
                        canonical_sha256=digest("old entry"),
                    ),
                ),
            }
        ),
        roots,
        justification=request.justification.model_copy(update={"required_owner": "selection"}),
        adjudication=request.adjudication.model_copy(update={"required_owner": "selection"}),
    )
    snapshot = replace(
        snapshot,
        inputs=roles,
        record_hashes={**snapshot.record_hashes, ("story-1", "coverage"): digest("old coverage")},
    )
    return request, snapshot, roots


def test_rank_contract_allows_only_coverage_binding_with_cast_and_question_proof(correction):
    request, snapshot, roots = rank_request(correction)
    admission = admit((request, snapshot, roots))
    successor = successor_for(request, admission, request.inputs[0].artifacts[0]).model_copy(
        update={
            "changes": (
                GuideCorrectionChange(
                    target_key="story-1",
                    field_name="coverage",
                    before_sha256=digest("old coverage"),
                    after_sha256=digest("reconciled coverage"),
                ),
            ),
            "prose_changed": False,
            "binding_only_revalidation": True,
        }
    )
    after = {**snapshot.record_hashes, ("story-1", "coverage"): digest("reconciled coverage")}
    validate_decision_successor(
        successor,
        request,
        admission=admission,
        roots=roots,
        before_records=snapshot.record_hashes,
        after_records=after,
    )
    with pytest.raises(CorrectionContractProblem, match="binding_only_revalidation"):
        validate_decision_successor(
            successor.model_copy(update={"binding_only_revalidation": False}),
            request,
            admission=admission,
            roots=roots,
            before_records=snapshot.record_hashes,
            after_records=after,
        )
    with pytest.raises(CorrectionContractProblem, match="outside_owner_scope"):
        admit(
            (
                request.model_copy(
                    update={
                        "allowed_mutations": (
                            GuideCorrectionMutation(target_key="story-1", field_name="questions"),
                        )
                    }
                ),
                snapshot,
                roots,
            )
        )


def test_full_source_growth_universe_cannot_be_replaced_with_an_absence(correction):
    request, snapshot, roots = correction
    request = request.model_copy(update={"kind": "source_universe_growth"})
    assert admit((request, snapshot, roots))
    roles = tuple(
        GuideCorrectionInputRole(role="quest_universe", absence="not_applicable")
        if role.role == "quest_universe"
        else role
        for role in request.inputs
    )
    with pytest.raises(CorrectionContractProblem, match="full_source_universe_missing"):
        admit(
            (request.model_copy(update={"inputs": roles}), replace(snapshot, inputs=roles), roots)
        )


@pytest.mark.parametrize("field,value", [("correction_ordinal", True), ("correction_ordinal", 2)])
def test_correction_transaction_cannot_reset_its_ordinal(correction, field, value):
    request, _, _ = correction
    with pytest.raises(ValidationError):
        GuideCorrectionRequest.model_validate_json(
            canonical_bytes({**request.model_dump(mode="json"), field: value})
        )


def test_child_output_cannot_overlap_or_replace_parent_inputs(correction):
    request, snapshot, roots = correction
    output = roots["parent"] / request.execution.child_run_id
    request = request.model_copy(
        update={"execution": request.execution.model_copy(update={"output_path": str(output)})}
    )
    with pytest.raises(CorrectionContractProblem, match="output_overlaps_inputs"):
        admit((request, snapshot, roots))


def test_successor_cannot_rebase_its_mutable_parent_field(correction):
    request, snapshot, roots = correction
    admission = admit(correction)
    successor = successor_for(request, admission, request.inputs[0].artifacts[0])
    before = {**snapshot.record_hashes, ("story-1", "entries"): digest("different parent")}
    after = {**snapshot.record_hashes, ("story-1", "entries"): digest("new entry")}
    with pytest.raises(CorrectionContractProblem, match="parent_records_stale"):
        validate_decision_successor(
            successor,
            request,
            admission=admission,
            roots=roots,
            before_records=before,
            after_records=after,
        )


@pytest.mark.parametrize("owner_status", ["failed", "stopped", "missing"])
def test_accepted_successor_requires_passed_owning_validation(correction, owner_status):
    request, snapshot, roots = correction
    admission = admit(correction)
    binding = request.inputs[0].artifacts[0]
    successor = successor_for(request, admission, binding)
    checks = tuple(
        check.model_copy(update={"status": owner_status})
        if check.check == "owner_validation"
        else check
        for check in successor.checks
    )
    after = {**snapshot.record_hashes, ("story-1", "entries"): digest("new entry")}
    with pytest.raises(ValidationError, match="requires passed owner validation"):
        validate_decision_successor(
            successor.model_copy(update={"checks": checks}),
            request,
            admission=admission,
            roots=roots,
            before_records=snapshot.record_hashes,
            after_records=after,
        )
    # A rejected owner with its failed result retained can describe the failed
    # candidate, but the selected result must remain the parent.
    refused = successor.model_copy(
        update={"checks": checks, "owner_decision": "rejected", "selected_result": "parent"}
    )
    validate_decision_successor(
        refused,
        request,
        admission=admission,
        roots=roots,
        before_records=snapshot.record_hashes,
        after_records=after,
    )


@pytest.mark.parametrize(
    "downstream_check",
    ["source_review", "distinct_view_reader_reviews", "link_compilation", "publication_scope"],
)
def test_passed_owner_can_retain_a_successor_with_failed_downstream_check(
    correction, downstream_check
):
    request, snapshot, roots = correction
    admission = admit(correction)
    binding = request.inputs[0].artifacts[0]
    successor = successor_for(request, admission, binding)
    checks = tuple(
        check.model_copy(update={"status": "failed", "artifact": binding})
        if check.check == downstream_check
        else check
        for check in successor.checks
    )
    incomplete = successor.model_copy(update={"checks": checks})
    after = {**snapshot.record_hashes, ("story-1", "entries"): digest("new entry")}
    validate_decision_successor(
        incomplete,
        request,
        admission=admission,
        roots=roots,
        before_records=snapshot.record_hashes,
        after_records=after,
    )
    assert incomplete.selected_result == "successor" and incomplete.publication_approval is False


@pytest.mark.parametrize(
    "kind", ["source_universe_growth", "missing_entry", "rank_coverage_reconciliation"]
)
def test_source_growth_can_authorize_joins_without_opening_other_owners(correction, kind):
    if kind == "rank_coverage_reconciliation":
        request, snapshot, roots = rank_request(correction)
    else:
        request, snapshot, roots = correction
        request = request.model_copy(update={"kind": kind})
    request = request.model_copy(
        update={
            "allowed_mutations": (
                *request.allowed_mutations,
                GuideCorrectionMutation(target_key="story-1", field_name="joins"),
            )
        }
    )
    if kind == "source_universe_growth":
        assert admit((request, snapshot, roots))
    else:
        with pytest.raises(CorrectionContractProblem, match="outside_owner_scope"):
            admit((request, snapshot, roots))

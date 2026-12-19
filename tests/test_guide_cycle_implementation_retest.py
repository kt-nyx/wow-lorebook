"""One code-only retest fits inside the already allocated development cycle."""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_guide_correction_contracts import correction as correction
from test_guide_correction_cycle import fixture as cycle_fixture
from test_guide_correction_cycle import qualify as qualify_cycle

from pipeline.research.guide_correction_contracts import (
    CorrectionContractProblem,
    GuideDecisionSuccessor,
)
from pipeline.research.guide_correction_runtime import (
    ImplementationRetestAuthority,
    ImplementationRetestDiagnosis,
    claim_correction,
    implementation_retest_accounting,
    implementation_retest_roots,
    qualify_implementation_retest,
)
from pipeline.research.runtime import canonical_bytes, digest


def fixture(tmp_path, correction, *, grown=False):
    f = cycle_fixture(tmp_path, correction)
    token = qualify_cycle(f)
    g_request = f.new
    g_claim = claim_correction(g_request, f.admission(g_request), campaign_path=f.campaign,
        execution_record={"native": "G"}, development_cycle=token, now_unix=2000)
    child = tmp_path / "research-codex-new-cycle"
    f.roots.update({"cycle-child": child, "cycle-claim": g_claim.path.parent})
    frozen = {"run_id": g_request.execution.child_run_id, "configuration": g_request.execution.configuration,
        "guide_correction_lineage": g_claim.bootstrap().lineage, "guide_development_cycle": token.metadata}
    role, operation_id = g_request.page_id + "-research", "completed-owning-phase-1"
    native_request = {"run_id": g_request.execution.child_run_id, "operation_id": operation_id, "role": role}
    fingerprint = digest(native_request)
    native = tuple(f.save("cycle-child", f"model-operations/{operation_id}/{name}", value) for name, value in (
        ("codex-request.json", native_request), ("codex-dispatch.json", {"request_fingerprint": fingerprint}),
        ("codex-response-receipt.json", {"request_fingerprint": fingerprint, "returncode": 0, "redacted": False}),
        ("codex-normalized-turn.json", {"status": "completed"})))
    f.ledger["runs"][g_request.execution.child_run_id] = {"status": "incomplete",
        "max_calls": g_request.execution.configuration["codex_run_max_calls"],
        "max_tokens": g_request.execution.configuration["codex_run_max_tokens"]}
    f.ledger["operations"][g_request.execution.child_run_id + "/" + operation_id] = {"id": operation_id,
        "run": g_request.execution.child_run_id, "status": "completed", "fingerprint": fingerprint,
        "role": role, "input_tokens": 80, "output_tokens": 20, "reserved_tokens": 500}
    f.campaign.write_bytes(canonical_bytes(f.ledger))
    limits = {g_request.page_id + "-" + name: g_request.execution.configuration[field] for name, field in (
        ("research", "research_turns"), ("boundary", "boundary_turns"), ("writer", "writer_turns"),
        ("review", "review_turns"), ("revisits", "max_revisits"), ("direct-review", "review_turns"))}
    limits[g_request.page_id + "-direct-writer"] = 2
    runtime = f.save("cycle-child", "runtime-state.json", {"state": "incomplete", "configuration_hash": digest(frozen),
        "deadline": g_request.execution.absolute_deadline_unix, "limits": limits, "counters": {role: 1},
        "counted_operations": {role: [operation_id]}})
    successor_value = GuideDecisionSuccessor(request_sha256=digest(g_request.model_dump(mode="json")),
        import_specification_sha256=digest("import G"), parent_run_id=g_request.parent_run_id,
        correction_root_run_id=g_request.correction_root_run_id, child_run_id=g_request.execution.child_run_id,
        page_id=g_request.page_id, owner=g_request.owner, kind=g_request.kind, owner_decision="blocked", selected_result="parent",
        changes=(), preserved_records=g_request.preserved_records, source_additions=(), reuse_receipts=(),
        output_artifacts=(), checks=(), prose_changed=False, binding_only_revalidation=False)
    successor = f.save("cycle-child", "correction/successor.json", successor_value.model_dump(mode="json"))
    report = f.save("cycle-child", "guide-report.json", {"complete": False, "status": "incomplete",
        "run_id": g_request.execution.child_run_id, "frozen_digest": digest(frozen), "lineage": frozen["guide_correction_lineage"],
        "source_view_digest": digest("lawful map growth") if grown else g_request.sources.reader_view_sha256,
        "pages": {g_request.page_id: {"status": "incomplete", "blockers": ["integration_guard"]}}})
    stop = f.save("cycle-child", "correction/stop.json", {"owner_accepted": False, "reason": "integration_guard",
        "error_type": "ParentInputProblem"})
    cycle = f.save("cycle-child", "correction/development-cycle-authority.json", token.authority.model_dump(mode="json"))
    manifest = f.save("cycle-child", "run-manifest.json", {"schema_version": "research_run.v1", "frozen": frozen,
        "frozen_digest": digest(frozen), "artifacts": {a.path: a.raw_sha256 for a in (successor, report, stop, cycle)}})
    config = {**g_request.execution.configuration,
        "codex_run_max_calls": g_request.execution.configuration["codex_run_max_calls"] - 1,
        "codex_run_max_tokens": g_request.execution.configuration["codex_run_max_tokens"] - 100}
    h = g_request.model_copy(update={"execution": g_request.execution.model_copy(update={
        "child_run_id": "research-codex-cycle-retest", "output_path": str(tmp_path / "research-codex-cycle-retest"),
        "configuration": config, "profile": g_request.execution.profile.model_copy(update={"code_sha256": digest("fixed integration")})})})
    policy = f.save("policy", "cycle-retest-policy.json", {"reason": "One missed integration guard; same original window and remaining allocation."})
    proof = {"schema_version": "guide_correction_map_sources.v2", "child_manifest_raw_sha256": manifest.raw_sha256,
        "request_sha256": digest(g_request.model_dump(mode="json")), "before_reader_view_sha256": g_request.sources.reader_view_sha256,
        "after_reader_view_sha256": digest("lawful map growth")}
    proof_binding = f.save("policy", "actual-map-audit.json", proof)
    review_artifacts = (proof_binding,) if grown else (f.save("policy", "integration-review.json", {"accepted": True}),)
    diagnosis = ImplementationRetestDiagnosis(implementer_id="implementer", reviewer_id="independent-reviewer", disposition="accepted",
        original_claim_sha256=f.binding("cycle-claim", "claim.json").raw_sha256, terminal_failure_sha256=stop.raw_sha256,
        previous_code_sha256=g_request.execution.profile.code_sha256, reviewed_code_sha256=h.execution.profile.code_sha256,
        policy_raw_sha256=policy.raw_sha256, review_artifacts=review_artifacts, reason="Exact guard fix; no new execution window.")
    authority = ImplementationRetestAuthority(policy=policy, diagnosis=f.save("policy", "retest-diagnosis.json", diagnosis.model_dump(mode="json")),
        original_claim=f.binding("cycle-claim", "claim.json"), original_request=f.binding("cycle-claim", "request.json"),
        terminal_manifest=manifest, terminal_runtime=runtime, terminal_successor=successor, terminal_report=report,
        terminal_failure=stop, source_artifacts=(), native_artifacts=native,
        original_accounting_sha256=digest(implementation_retest_accounting(f.campaign, g_request.execution.child_run_id)),
        new_request_sha256=digest(h.model_dump(mode="json")))
    return SimpleNamespace(base=f, g=g_request, g_claim=g_claim, h=h, authority=authority, proof=proof,
        roots=f.roots, campaign=f.campaign, role=role, admission=lambda request: replace(f.admission(g_request),
            request_sha256=digest(request.model_dump(mode="json")), canonical_output_path=tmp_path/request.execution.child_run_id,
            configuration=type(f.admission(g_request).configuration).from_record(request.execution.configuration)))


def qualify(f, now=2100):
    return qualify_implementation_retest(f.authority, request=f.h, campaign_path=f.campaign, roots=f.roots, now_unix=now)


def test_cycle_retest_keeps_deadline_caps_lineage_and_used_slot(tmp_path, correction):
    f = fixture(tmp_path, correction)
    original = {p: p.read_bytes() for p in f.g_claim.path.parent.rglob("*") if p.is_file()}
    ledger = f.campaign.read_bytes()
    token = qualify(f)
    assert token.metadata["used_calls"] == 1 and token.metadata["used_tokens"] == 100
    assert token.remaining_role_limits[f.role] == f.g.execution.configuration["research_turns"] - 1
    roots = implementation_retest_roots(tmp_path / "authority.json", f.campaign, f.h, authority=f.authority)
    assert roots["original-admission"] == f.g_claim.path.parent
    claim = claim_correction(f.h, f.admission(f.h), campaign_path=f.campaign, execution_record={}, retest_authority=token, now_unix=2100)
    assert claim.path.parent == f.g_claim.path.parent / "implementation-retest"
    assert claim.bootstrap().development_cycle == token.metadata["inherited_development_cycle"]
    assert claim.bootstrap().absolute_deadline_unix == f.g.execution.absolute_deadline_unix
    assert claim.bootstrap().lineage["development_cycle_authority_sha256"] == f.g_claim.payload["binding"]["development_cycle_authority_sha256"]
    assert all(p.read_bytes() == raw for p, raw in original.items()) and f.campaign.read_bytes() == ledger
    assert claim_correction(f.h, f.admission(f.h), campaign_path=f.campaign, execution_record={}, retest_authority=token, now_unix=2200) == claim


@pytest.mark.parametrize("change", ["deadline", "caps", "context", "profile"])
def test_cycle_retest_cannot_reset_or_broaden_original_cycle(tmp_path, correction, change):
    f = fixture(tmp_path, correction)
    if change == "deadline":
        f.h = f.h.model_copy(update={"execution": f.h.execution.model_copy(update={"absolute_deadline_unix": 2600.0})})
    elif change == "caps":
        config = {**f.h.execution.configuration, "codex_run_max_calls": f.g.execution.configuration["codex_run_max_calls"]}
        f.h = f.h.model_copy(update={"execution": f.h.execution.model_copy(update={"configuration": config})})
    elif change == "context":
        f.h = f.h.model_copy(update={"question_revisions": {}})
    else:
        f.h = f.h.model_copy(update={"execution": f.h.execution.model_copy(update={
            "profile": f.h.execution.profile.model_copy(update={"prompts_sha256": digest("changed prompts")})})})
    f.authority = f.authority.model_copy(update={"new_request_sha256": digest(f.h.model_dump(mode="json"))})
    with pytest.raises(CorrectionContractProblem):
        qualify(f)


def test_grown_map_view_needs_exact_recomputed_audit_not_an_asserted_sidecar(tmp_path, correction, monkeypatch):
    f = fixture(tmp_path, correction, grown=True)
    from pipeline.research import guide_correction_inputs

    monkeypatch.setattr(guide_correction_inputs, "audit_saved_correction_maps", lambda root: f.proof, raising=False)
    assert qualify(f).metadata["map_growth_proof"] is not None
    monkeypatch.setattr(guide_correction_inputs, "audit_saved_correction_maps", lambda root: {**f.proof, "changed": True})
    with pytest.raises(CorrectionContractProblem, match="map_growth_proof_changed"):
        qualify(f)


def test_expired_cycle_retest_cannot_gain_a_new_window(tmp_path, correction):
    f = fixture(tmp_path, correction)
    with pytest.raises(CorrectionContractProblem, match="deadline_expired"):
        qualify(f, now=2600)


def test_cycle_retest_slot_cannot_admit_second_child_or_become_an_original(tmp_path, correction):
    f = fixture(tmp_path, correction)
    first = claim_correction(f.h, f.admission(f.h), campaign_path=f.campaign, execution_record={},
        retest_authority=qualify(f), now_unix=2100)
    retained = first.path.read_bytes()
    other = f.h.model_copy(update={"execution": f.h.execution.model_copy(update={
        "child_run_id": "research-codex-second-retest", "output_path": str(tmp_path / "research-codex-second-retest")})})
    authority = f.authority.model_copy(update={"new_request_sha256": digest(other.model_dump(mode="json"))})
    token = qualify_implementation_retest(authority, request=other, campaign_path=f.campaign, roots=f.roots, now_unix=2100)
    with pytest.raises(CorrectionContractProblem, match="already_claimed"):
        claim_correction(other, f.admission(other), campaign_path=f.campaign, execution_record={},
            retest_authority=token, now_unix=2100)
    assert first.path.read_bytes() == retained
    f.base.roots["retest-claim"] = first.path.parent
    nested = authority.model_copy(update={"original_claim": f.base.binding("retest-claim", "claim.json"),
        "original_request": f.base.binding("retest-claim", "request.json")})
    with pytest.raises(CorrectionContractProblem, match="original_claim_path"):
        implementation_retest_roots(tmp_path / "authority.json", f.campaign, other, authority=nested)

"""Exercise real stopped executions; only the first implementation fault is injected."""
import json
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import pytest

from pipeline.research.guide_correction_contracts import GuideArtifactBinding
from pipeline.research.guide_correction_runtime import (
    ImplementationRetestAuthority,
    ImplementationRetestDiagnosis,
    OriginalOwnerTechnicalRetestPolicy,
    OwnerTechnicalRetestAuthorization,
    _claim_directory,
    implementation_retest_accounting,
    qualify_implementation_retest,
    shared_original_correction_allocation,
)
from pipeline.research.runtime import canonical_bytes, digest


def prepare_native_technical_retry(request, path, loaded, settings, campaigns, monkeypatch, runner, *, zero, default_namespace=False):
    """Return a normal retry request after an actual terminal original execution.

    The prior implementation hash is fixture bookkeeping, not a claim to run a
    preserved older checkout. The first fault is injected at the owner boundary
    (zero calls) or in native independent protocol output (spent calls).
    """
    from pipeline.research import guide_corrections as service

    original_execute_profile = service.execution_profile
    reviewed_profile = request.execution.profile
    old = request.model_copy(update={"execution": request.execution.model_copy(update={
        "profile": reviewed_profile.model_copy(update={"code_sha256": digest("prior technical-fault fixture implementation")})})})
    path.write_bytes(canonical_bytes(old.model_dump(mode="json")))
    with monkeypatch.context() as patch:
        patch.setattr(service, "execution_profile", lambda client: old.execution.profile)
        if zero:
            def stopped(*args, **kwargs):
                raise ValueError("Injected terminal prewriting document-classification fault")
            patch.setattr(service, "run_entry_correction", stopped)
        else:
            original_response = runner.response
            def response(prompt):
                result = original_response(prompt)
                if result["name"] == "submit_independent_question_assessment":
                    result["arguments"]["owner_assessment_sha256"] = digest("wrong question fingerprint")
                return result
            patch.setattr(runner, "response", response)
        failed = service.execute_guide_correction(path, loaded.parent_root, path.parent.parent / "failed-seed",
            settings=settings, campaign_root=campaigns, lineage_roots={"authorization": path.parent})
    assert not failed.complete
    child = Path(old.execution.output_path)
    campaign = campaigns / (old.execution.campaign_id + ".json")
    accounting = implementation_retest_accounting(campaign, old.execution.child_run_id)
    assert (accounting["used_calls"] == 0) == zero
    old_bytes = {p: p.read_bytes() for p in child.rglob("*") if p.is_file()}
    ledger_before = deepcopy(json.loads(campaign.read_bytes()))
    root = path.parent / "technical-retest"
    root.mkdir()
    for ref in (old.justification_artifact, old.adjudication_artifact):
        destination = root / ref.path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes((path.parent / ref.path).read_bytes())
    new_id = old.execution.child_run_id + "-retry"
    config = dict(old.execution.configuration)
    allocation = shared_original_correction_allocation(loaded.owner_inputs, old, campaign)
    state = json.loads((child / "sources/action-state.json").read_bytes()) if (child / "sources/action-state.json").exists() else {}
    attempts = max((json.loads(p.read_bytes())["attempts"] for p in (
        child / "sources/http-budget/state.json", child / "sources/acquisitions/state.json") if p.exists()), default=0)
    spent = {"codex_run_max_calls": accounting["used_calls"], "codex_run_max_tokens": accounting["used_tokens"],
        "source_max_actions": state.get("attempts", 0), "source_max_attempts": attempts}
    config.update({key: min(config[key] - spent[key], value) for key, value in allocation["remaining"].items()})
    new = old.model_copy(update={"execution": old.execution.model_copy(update={"child_run_id": new_id,
        "output_path": str(child.parent / new_id), "configuration": config, "profile": reviewed_profile})})
    roots = {**loaded.artifact_roots, "authorization": path.parent, "implementation-retest": root,
        "original-attempt": child, "original-admission": _claim_directory(campaign, old)}
    from pipeline.research.guide_correction_inputs import load_parent_inputs

    # Owner capabilities bind their exact source namespace, including supplied
    # lineage roots. Qualify the same original owner in the execution namespace.
    retry_loaded = load_parent_inputs(loaded.parent_root, loaded.page_id,
        seed_root=path.parent.parent / "execution-seed", lineage_roots={} if default_namespace else {"authorization": root})
    original_owner = retry_loaded.owner_inputs
    def binding(root_id, relative):
        raw = (roots[root_id] / relative).read_bytes()
        return GuideArtifactBinding(root_id=root_id, path=relative, raw_sha256=sha256(raw).hexdigest(),
            canonical_payload_sha256=digest(json.loads(raw)))
    def save(name, value):
        (root / name).write_bytes(canonical_bytes(value))
        return binding("implementation-retest", name)
    failure = binding("original-attempt", "correction/stop.json")
    approval = OwnerTechnicalRetestAuthorization(authority_kind="coordinator_under_owner_standing_authority",
        approver_id="fixture-coordinator", authority_basis="Fixture current owner authorization for one technical retry.",
        correction_root_run_id=old.correction_root_run_id, root_manifest_raw_sha256=old.root_manifest.raw_sha256,
        page_id=old.page_id, original_child_run_id=old.execution.child_run_id,
        original_request_sha256=digest(old.model_dump(mode="json")), terminal_failure_sha256=failure.raw_sha256,
        new_request_sha256=digest(new.model_dump(mode="json")), reviewed_profile_sha256=digest(reviewed_profile.model_dump(mode="json")))
    policy = OriginalOwnerTechnicalRetestPolicy(owner_authorization=save("current-authorization.json", approval.model_dump(mode="json")),
        accepted_owner_snapshot_sha256=original_owner.snapshot_sha256,
        source_bindings_sha256=digest(old.sources.model_dump(mode="json")),
        original_request_sha256=approval.original_request_sha256, terminal_failure_sha256=failure.raw_sha256,
        scope="exact prewriting technical retry from original accepted owner; failed work is evidence/accounting only")
    policy_ref = save("policy.json", policy.model_dump(mode="json"))
    review = save("independent-review.json", {"disposition": "accepted", "request": approval.new_request_sha256,
        "profile": reviewed_profile.model_dump(mode="json"), "classification": "fixture independent technical review"})
    diagnosis = ImplementationRetestDiagnosis(implementer_id="fixture-implementer", reviewer_id="fixture-independent-reviewer",
        disposition="accepted", original_claim_sha256=binding("original-admission", "claim.json").raw_sha256,
        terminal_failure_sha256=failure.raw_sha256, previous_code_sha256=old.execution.profile.code_sha256,
        reviewed_code_sha256=reviewed_profile.code_sha256, policy_raw_sha256=policy_ref.raw_sha256,
        review_artifacts=(review,), reason="Exact prewriting technical fault; no failed proposal is promoted.")
    natives = tuple(binding("original-attempt", p.relative_to(child).as_posix()) for p in (child / "model-operations").glob("*/*.json"))
    sources = {p.relative_to(child).as_posix() for p in (child / "sources/results").glob("*.json")}
    sources.update(name for name in ("sources/action-state.json", "sources/http-budget/state.json", "sources/acquisitions/state.json") if (child / name).exists())
    authority = ImplementationRetestAuthority(policy=policy_ref, diagnosis=save("diagnosis.json", diagnosis.model_dump(mode="json")),
        original_claim=binding("original-admission", "claim.json"), original_request=binding("original-admission", "request.json"),
        terminal_manifest=binding("original-attempt", "run-manifest.json"), terminal_runtime=binding("original-attempt", "runtime-state.json"),
        terminal_successor=binding("original-attempt", "correction/successor.json"), terminal_report=binding("original-attempt", "guide-report.json"),
        terminal_failure=failure, native_artifacts=natives, source_artifacts=tuple(binding("original-attempt", name) for name in sorted(sources)),
        original_accounting_sha256=digest(accounting), new_request_sha256=approval.new_request_sha256)
    # The same read-only qualification is repeated under the actual claim lock.
    token = qualify_implementation_retest(authority, request=new, campaign_path=campaign, roots=roots, original_owner=original_owner)
    assert token.metadata["used_calls"] == accounting["used_calls"]
    assert token.metadata["original_accepted_owner_only"]["failed_source_authority_reused"] is False
    # Exercise the new policy's serial guard with no change to historical use.
    ledger_raw = campaign.read_bytes()
    for defect in ("active-run", "reserved-operation"):
        altered = json.loads(ledger_raw)
        if defect == "active-run":
            altered["runs"]["unrelated-child"] = {"status": "active"}
        else:
            altered["operations"]["unrelated/reserved"] = {"status": "reserved"}
        campaign.write_bytes(canonical_bytes(altered))
        try:
            with pytest.raises(ValueError, match="campaign_active_run|campaign_unresolved"):
                qualify_implementation_retest(authority, request=new, campaign_path=campaign, roots=roots, original_owner=original_owner)
        finally:
            campaign.write_bytes(ledger_raw)
    save("authority.json", authority.model_dump(mode="json"))
    new_path = root / "request.json"
    new_path.write_bytes(canonical_bytes(new.model_dump(mode="json")))
    assert service.execution_profile is original_execute_profile
    def unchanged():
        assert all(p.read_bytes() == raw for p, raw in old_bytes.items())
        current = json.loads(campaign.read_bytes())
        assert all(current["operations"][key] == value for key, value in ledger_before["operations"].items())
    return new, new_path, {"implementation_retest": root / "authority.json", "lineage_roots": {} if default_namespace else {"authorization": root}}, unchanged

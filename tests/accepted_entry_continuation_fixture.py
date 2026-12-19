"""Real accepted early return followed by existing checkpoint continuation."""
import json
from hashlib import sha256
from pathlib import Path

from pipeline.research.guide_correction_contracts import (
    GuideArtifactBinding,
    parse_correction_request_json,
)
from pipeline.research.guide_correction_cycle import (
    AuthorizedContinuationAuthorityV3,
    AuthorizedContinuationReviewV3,
    qualify_accepted_entry_checkpoint,
    qualify_authorized_continuation,
)
from pipeline.research.guide_correction_inputs import load_parent_inputs
from pipeline.research.guide_correction_runtime import (
    _claim_directory,
    implementation_retest_accounting,
)
from pipeline.research.guide_owner_inputs import owner_bundle_from_state, parse_owner_input_state
from pipeline.research.runtime import canonical_bytes, digest


def prepare_accepted_entry_continuation(request, path, loaded, settings, campaigns, monkeypatch, runner, *, selected_checkpoint=False):
    from pipeline.research import guide_corrections as service

    with monkeypatch.context() as patch:
        def stopped(*args, **kwargs):
            raise ValueError("Injected stop after accepted owner, before selector dispatch")
        if not selected_checkpoint:
            patch.setattr(service, "selection_phase", stopped)
        first = service.execute_guide_correction(path, loaded.parent_root, path.parent.parent / "accepted-first-seed",
            settings=settings, campaign_root=campaigns, lineage_roots={"authorization": path.parent})
    assert not first.complete
    child = Path(request.execution.output_path)
    if not selected_checkpoint:
        assert not (child / f"editorial/{request.page_id}/correction-entry-owner-check.json").exists()
    historical = {p: p.read_bytes() for p in child.rglob("*") if p.is_file()}
    campaign = campaigns / (request.execution.campaign_id + ".json")
    ledger_before = json.loads(campaign.read_bytes())
    calls_before = list(runner.calls)
    root = path.parent / "accepted-continuation"
    root.mkdir()
    manifest = json.loads((child / "run-manifest.json").read_bytes())
    state = parse_owner_input_state(json.loads((child / manifest["guide_owner_input_states"][request.page_id]).read_bytes()))
    # The exact already-manifested owner state declares the existing cold bundle.
    parent_raw = (child / "run-manifest.json").read_bytes()
    parent_ref = GuideArtifactBinding(root_id="parent",path="run-manifest.json",raw_sha256=sha256(parent_raw).hexdigest(),
        canonical_payload_sha256=digest(manifest))
    bundle = owner_bundle_from_state(state, parent_ref)
    bundle_path = root / "owner-input-bundle.json"
    bundle_path.write_bytes(canonical_bytes(bundle.model_dump(mode="json")))
    lineage = {**{key:Path(value) for key,value in state.artifact_roots.items()},
        "authorization":root,"original-root":loaded.parent_root}
    current = load_parent_inputs(child,request.page_id,seed_root=path.parent.parent / "accepted-execution-seed",
        owner_input_bundle=bundle_path,lineage_roots=lineage)
    checkpoint = qualify_accepted_entry_checkpoint(current)
    assert checkpoint.next_stage == "selection"
    if not selected_checkpoint:
        assert checkpoint.owner_check.path == "correction/checks/owner_validation.json"
    else:
        assert checkpoint.selection_reconciliation is not None
        assert len(checkpoint.public_selection_history) == 4
        runner.open_selector = False
    accounting = implementation_retest_accounting(campaign,request.execution.child_run_id)
    config = dict(request.execution.configuration)
    actions_path = child / "sources/action-state.json"
    actions = json.loads(actions_path.read_bytes()).get("attempts",0) if actions_path.exists() else 0
    attempts = max((json.loads(p.read_bytes()).get("attempts",0) for p in (
        child/"sources/http-budget/state.json",child/"sources/acquisitions/state.json") if p.exists()),default=0)
    for key,count in (("codex_run_max_calls",accounting["used_calls"]),("codex_run_max_tokens",accounting["used_tokens"]),
            ("source_max_actions",actions),("source_max_attempts",attempts)):
        config[key]-=count
    snapshot=current.correction_snapshot("entries",campaign_id=request.execution.campaign_id,
        campaign_max_calls=request.execution.campaign_max_calls,campaign_max_tokens=request.execution.campaign_max_tokens)
    raw=request.model_dump(mode="json")
    raw.update(parent_run_id=current.parent_run_id,parent_manifest=current.parent_manifest.model_dump(mode="json"),
        root_manifest=request.root_manifest.model_copy(update={"root_id":"original-root"}).model_dump(mode="json"),
        sources=current.source_bindings.model_dump(mode="json"),inputs=[row.model_dump(mode="json") for row in current.artifact_roles],
        decision_context=snapshot.decision_context.model_dump(mode="json"),question_revisions=dict(snapshot.question_revisions))
    originals=next(row.artifacts for row in current.artifact_roles if row.role=="original_evidence")
    raw["justification"]["original_artifacts"]=[row.model_dump(mode="json") for row in originals]
    raw["adjudication"].update(justification_sha256=digest(raw["justification"]),parent_manifest_raw_sha256=current.parent_manifest.raw_sha256,
        source_bindings_sha256=digest(raw["sources"]))
    roots={**current.artifact_roots,"authorization":root,"authorized-continuation":root,
        "continuation-original-admission":_claim_directory(campaign,request),
        "continuation-predecessor-admission":_claim_directory(campaign,request),
        "continuation-predecessor-attempt":child,"original-root":loaded.parent_root}
    def binding(root_id,relative):
        data=(roots[root_id]/relative).read_bytes()
        return GuideArtifactBinding(root_id=root_id,path=relative,raw_sha256=sha256(data).hexdigest(),canonical_payload_sha256=digest(json.loads(data)))
    def save(name,value):
        (root/name).write_bytes(canonical_bytes(value))
        return binding("authorized-continuation",name)
    raw["justification_artifact"]=save("justification.json",raw["justification"]).model_copy(update={"root_id":"authorization"}).model_dump(mode="json")
    raw["adjudication_artifact"]=save("adjudication.json",raw["adjudication"]).model_copy(update={"root_id":"authorization"}).model_dump(mode="json")
    new_id=request.execution.child_run_id+"-continuation"
    raw["execution"].update(child_run_id=new_id,output_path=str(child.parent/new_id),configuration=config)
    new=parse_correction_request_json(canonical_bytes(raw))
    # Rebinding current inputs must never authorize a fresh mutation scope.
    import pytest

    from pipeline.research.guide_correction_cycle import validate_checkpoint_advance_scope
    field = "requalification_scope" if request.kind == "entry_requalification" else "roster_relevance"
    original_scope = getattr(new,field)
    digest_field = next(name for name,value in original_scope.model_dump().items() if name.endswith("sha256"))
    changed_scope = original_scope.model_copy(update={digest_field:"0"*64})
    with pytest.raises(ValueError,match="typed_mutation_scope_changed"):
        validate_checkpoint_advance_scope(request,new.model_copy(update={field:changed_scope}),checkpoint)
    policy=save("policy.json",{"scope":"Fixture advance accepted owner only, same finite allocation and deadline."})
    handoff={"authority":"Fixture coordinator under current owner standing authorization","semantic_scope":"No repeated source-owner mutation."}
    if selected_checkpoint:
        handoff.update(selector_question_reconciliation=checkpoint.selection_reconciliation.model_dump(mode="json"),
            selection_predecessor={key:ref.model_dump(mode="json") for key,ref in checkpoint.selection_predecessor_bindings.items()},
            prior_public_history=[ref.model_dump(mode="json") for ref in checkpoint.public_selection_history],
            prior_public_assignment_sha256=checkpoint.prior_public_assignment_sha256,max_public_pairs=1)
    approval=save("current-authorization.json",handoff)
    bundle_ref=binding("authorized-continuation",bundle_path.name)
    review=AuthorizedContinuationReviewV3(implementer_id="fixture-implementer",reviewer_id="fixture-independent-reviewer",
        disposition="accepted",policy_raw_sha256=policy.raw_sha256,authorization_raw_sha256=approval.raw_sha256,
        new_request_sha256=digest(new.model_dump(mode="json")),owner_input_bundle_raw_sha256=bundle_ref.raw_sha256,
        reviewed_code_sha256=new.execution.profile.code_sha256,reason="Advance the exact qualified owner; retain original scope and charges.",
        prior_history_sha256=digest([]),max_attempts=2,accepted_entry_checkpoint_raw_sha256=checkpoint.state.raw_sha256,
        handoff_authorization_raw_sha256=approval.raw_sha256)
    native=tuple(binding("continuation-predecessor-attempt",p.relative_to(child).as_posix()) for p in (child/"model-operations").glob("*/*.json"))
    sources={p.relative_to(child).as_posix() for p in (child/"sources/results").glob("*.json")}
    sources.update(name for name in ("sources/action-state.json","sources/http-budget/state.json","sources/acquisitions/state.json") if (child/name).exists())
    authority=AuthorizedContinuationAuthorityV3(predecessor="original",policy=policy,authorization=approval,
        review=save("independent-review.json",review.model_dump(mode="json")),
        original_claim=binding("continuation-original-admission","claim.json"),original_request=binding("continuation-original-admission","request.json"),
        predecessor_claim=binding("continuation-predecessor-admission","claim.json"),predecessor_request=binding("continuation-predecessor-admission","request.json"),
        terminal_manifest=binding("continuation-predecessor-attempt","run-manifest.json"),terminal_runtime=binding("continuation-predecessor-attempt","runtime-state.json"),
        terminal_report=binding("continuation-predecessor-attempt","guide-report.json"),terminal_successor=binding("continuation-predecessor-attempt","correction/successor.json"),
        owner_input_bundle=bundle_ref,native_artifacts=native,source_artifacts=tuple(binding("continuation-predecessor-attempt",name) for name in sorted(sources)),
        accounting_sha256=digest(accounting),new_request_sha256=digest(new.model_dump(mode="json")),max_calls=config["codex_run_max_calls"],
        max_tokens=config["codex_run_max_tokens"],duration_seconds=config["deadline_seconds"],prior_continuation_claims=(),prior_history_sha256=digest([]),
        max_attempts=2,accepted_entry_checkpoint=checkpoint.state,handoff_authorization=approval)
    qualify_authorized_continuation(authority,request=new,campaign_path=campaign,roots=roots,work_checkpoint=checkpoint)
    if selected_checkpoint:
        approval_path=root/"current-authorization.json"
        approved_bytes=approval_path.read_bytes()
        approval_path.write_bytes(canonical_bytes({**handoff,"max_public_pairs":2}))
        try:
            with pytest.raises(ValueError,match="raw_hash_mismatch"):
                qualify_authorized_continuation(authority,request=new,campaign_path=campaign,roots=roots,work_checkpoint=checkpoint)
        finally:
            approval_path.write_bytes(approved_bytes)
    allocation_path=child/"correction/shared-original-allocation.json"
    allocation_bytes=allocation_path.read_bytes()
    for defect in ("stamp-drift", "role-inflation"):
        altered=json.loads(allocation_bytes)
        if defect=="stamp-drift":
            altered["parent_manifest_sha256"]="0"*64
        else:
            role=next(iter(altered["remaining_role_limits"]))
            altered["remaining_role_limits"][role]+=1
        allocation_path.write_bytes(canonical_bytes(altered))
        try:
            with pytest.raises(ValueError,match="raw_hash_mismatch|Saved artifact changed"):
                qualify_authorized_continuation(authority,request=new,campaign_path=campaign,roots=roots,work_checkpoint=checkpoint)
        finally:
            allocation_path.write_bytes(allocation_bytes)
    save("authority.json",authority.model_dump(mode="json"))
    new_path=root/"request.json"
    new_path.write_bytes(canonical_bytes(new.model_dump(mode="json")))
    def unchanged():
        assert all(p.read_bytes()==data for p,data in historical.items())
        ledger=json.loads(campaign.read_bytes())
        assert all(ledger["operations"][key]==value for key,value in ledger_before["operations"].items())
        owner_actions={"submit_cast_public_link_intent","submit_owner_question_assessment","submit_independent_question_assessment","submit_entry_sources"}
        assert not owner_actions.intersection(runner.calls[len(calls_before):])
    return new,new_path,child,dict(authorized_continuation=root/"authority.json",owner_input_bundle=bundle_path,lineage_roots=lineage),unchanged

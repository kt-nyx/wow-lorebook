"""One real failed retest and existing V1 continuation; no actual inference."""

import json
import subprocess
import time
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import pytest

from pipeline.research.codex_runtime import CodexCampaignLedger, verify_schema_reconciliation
from pipeline.research.guide_correction_contracts import (
    GuideArtifactBinding,
    parse_correction_request_json,
)
from pipeline.research.guide_correction_cycle import (
    AuthorizedContinuationAuthority,
    AuthorizedContinuationReview,
    qualify_authorized_continuation,
)
from pipeline.research.guide_correction_inputs import load_parent_inputs
from pipeline.research.guide_correction_runtime import (
    _claim_directory,
    implementation_retest_accounting,
    shared_original_correction_allocation,
)
from pipeline.research.guide_owner_inputs import parse_owner_input_bundle
from pipeline.research.runtime import OutcomeUnknown, ResearchRuntimeError, canonical_bytes, digest


def prepare_schema_rejection_continuation(
    request, path, loaded, settings, campaigns, monkeypatch, runner, retry_options
):
    from pipeline.ai import codex_research_client
    from pipeline.research import guide_corrections as service

    def schema_rejected(arguments, **kwargs):
        if "exec" not in arguments:
            return runner(arguments, **kwargs)
        error = json.dumps(
            {
                "type": "error",
                "error": {
                    "message": "Injected fixture structured-output schema rejection.",
                    "type": "invalid_request_error",
                    "param": "text.format.schema",
                    "code": "invalid_json_schema",
                },
                "status": 400,
            }
        )
        events = [
            {"type": "thread.started", "thread_id": "fixture-schema-rejection"},
            {"type": "turn.started"},
            {"type": "error", "message": error},
            {"type": "turn.failed", "error": {"message": error}},
        ]
        return subprocess.CompletedProcess(
            arguments,
            1,
            stdout=("\n".join(json.dumps(e) for e in events) + "\n").encode("utf-8"),
            stderr=b"",
        )

    with monkeypatch.context() as patch:
        patch.setattr(codex_research_client.subprocess, "run", schema_rejected)
        try:
            failed = service.execute_guide_correction(
                path,
                loaded.parent_root,
                path.parent.parent.parent / "execution-seed",
                settings=settings,
                campaign_root=campaigns,
                **retry_options,
            )
            assert not failed.complete
        except OutcomeUnknown:
            # The uncertain native operation correctly prevents ordinary close;
            # only the exact saved receipt below permits its reconciliation.
            pass
    child = Path(request.execution.output_path)
    campaign = campaigns / (request.execution.campaign_id + ".json")
    ledger_raw = json.loads(campaign.read_bytes())
    operation = next(
        row
        for row in ledger_raw["operations"].values()
        if row["run"] == request.execution.child_run_id
    )
    ledger = CodexCampaignLedger(
        campaign,
        request.execution.campaign_id,
        max_calls=ledger_raw["max_calls"],
        max_tokens=ledger_raw["max_tokens"],
        require_existing=True,
    )
    before_totals = ledger._totals(ledger_raw, request.execution.child_run_id)
    ledger.reconcile_schema_rejection(request.execution.child_run_id, operation["id"], child)
    ledger.close_run(request.execution.child_run_id, "incomplete")
    ledger_raw = json.loads(campaign.read_bytes())
    proof = verify_schema_reconciliation(
        ledger_raw, request.execution.child_run_id, operation["id"], child
    )
    assert (
        before_totals
        == ledger._totals(ledger_raw, request.execution.child_run_id)
        == (1, operation["reserved_tokens"])
    )
    historical = {p: p.read_bytes() for p in child.rglob("*") if p.is_file()}
    operations_before = deepcopy(ledger_raw["operations"])
    root = path.parent / "schema-continuation"
    root.mkdir()
    manifest = json.loads((child / "run-manifest.json").read_bytes())
    source_seed = Path(manifest["frozen"]["source_run"])
    historical_owner = load_parent_inputs(
        loaded.parent_root, request.page_id, seed_root=source_seed
    ).owner_inputs
    assert (
        historical_owner.snapshot_sha256
        == manifest["frozen"]["guide_implementation_retest"]["original_accepted_owner_only"][
            "accepted_owner_snapshot_sha256"
        ]
    )
    parent_ref = GuideArtifactBinding(
        root_id="parent",
        path="run-manifest.json",
        raw_sha256=sha256((child / "run-manifest.json").read_bytes()).hexdigest(),
        canonical_payload_sha256=digest(manifest),
    )
    bundle = parse_owner_input_bundle(
        {
            **historical_owner.provenance.model_dump(mode="json"),
            "parent_manifest": parent_ref.model_dump(mode="json"),
        }
    )
    bundle_path = root / "owner-input-bundle.json"
    bundle_path.write_bytes(canonical_bytes(bundle.model_dump(mode="json")))
    lineage = {
        **historical_owner.artifact_roots,
        "authorization": root,
        "original-root": loaded.parent_root,
        "implementation-retest": path.parent,
    }
    current = load_parent_inputs(
        child,
        request.page_id,
        seed_root=path.parent.parent / "continuation-seed",
        lineage_roots=lineage,
        owner_input_bundle=bundle_path,
    )
    assert current.entries == historical_owner.entries
    snapshot = current.correction_snapshot(
        "entries",
        campaign_id=request.execution.campaign_id,
        campaign_max_calls=request.execution.campaign_max_calls,
        campaign_max_tokens=request.execution.campaign_max_tokens,
        include_entry_coverage=True,
    )
    new_id = request.execution.child_run_id + "-continuation"
    shell = request.model_copy(
        update={
            "parent_run_id": request.execution.child_run_id,
            "execution": request.execution.model_copy(update={"child_run_id": new_id}),
        }
    )
    allocation = shared_original_correction_allocation(historical_owner, shell, campaign)
    accounting = implementation_retest_accounting(campaign, request.execution.child_run_id)
    config = dict(request.execution.configuration)
    for key, value in allocation["remaining"].items():
        spent = (
            accounting["used_calls"]
            if key == "codex_run_max_calls"
            else accounting["used_tokens"]
            if key == "codex_run_max_tokens"
            else 0
        )
        config[key] = min(value, config[key] - spent)
    raw = request.model_dump(mode="json")
    raw.update(
        parent_run_id=request.execution.child_run_id,
        parent_manifest=parent_ref.model_dump(mode="json"),
        root_manifest=request.root_manifest.model_copy(
            update={"root_id": "original-root"}
        ).model_dump(mode="json"),
        sources=current.source_bindings.model_dump(mode="json"),
        inputs=[role.model_dump(mode="json") for role in current.artifact_roles],
        decision_context=snapshot.decision_context.model_dump(mode="json"),
        question_revisions=dict(snapshot.question_revisions),
    )
    originals = next(
        role.artifacts for role in current.artifact_roles if role.role == "original_evidence"
    )
    raw["justification"]["original_artifacts"] = [ref.model_dump(mode="json") for ref in originals]
    raw["adjudication"].update(
        justification_sha256=digest(raw["justification"]),
        parent_manifest_raw_sha256=parent_ref.raw_sha256,
        source_bindings_sha256=digest(raw["sources"]),
    )
    roots = {
        **current.artifact_roots,
        "authorization": root,
        "authorized-continuation": root,
        "original-root": loaded.parent_root,
        "continuation-original-admission": _claim_directory(campaign, request),
        "continuation-predecessor-admission": _claim_directory(campaign, request)
        / "implementation-retest",
        "continuation-predecessor-attempt": child,
        "implementation-retest": path.parent,
    }

    def binding(root_id, relative):
        data = (roots[root_id] / relative).read_bytes()
        return GuideArtifactBinding(
            root_id=root_id,
            path=relative,
            raw_sha256=sha256(data).hexdigest(),
            canonical_payload_sha256=digest(json.loads(data)),
        )

    def save(name, value):
        (root / name).write_bytes(canonical_bytes(value))
        return binding("authorization", name)

    raw["justification_artifact"] = save("justification.json", raw["justification"]).model_dump(
        mode="json"
    )
    raw["adjudication_artifact"] = save("adjudication.json", raw["adjudication"]).model_dump(
        mode="json"
    )
    raw["execution"].update(
        child_run_id=new_id,
        output_path=str(child.parent / new_id),
        configuration=config,
        absolute_deadline_unix=time.time() + 600,
    )
    new = parse_correction_request_json(canonical_bytes(raw))
    policy = save(
        "policy.json",
        {
            "scope": "One fixture known schema-rejection continuation; same source rights and finite pool."
        },
    )
    approval = save(
        "approval.json",
        {"authority": "Fixture current standing owner permission", "publication_approval": False},
    )
    bundle_ref = binding("authorization", bundle_path.name)
    review = AuthorizedContinuationReview(
        implementer_id="fixture-implementer",
        reviewer_id="fixture-independent-reviewer",
        disposition="accepted",
        policy_raw_sha256=policy.raw_sha256,
        authorization_raw_sha256=approval.raw_sha256,
        new_request_sha256=digest(new.model_dump(mode="json")),
        owner_input_bundle_raw_sha256=bundle_ref.raw_sha256,
        reviewed_code_sha256=new.execution.profile.code_sha256,
        reason="Exact settled provider rejection, charged reservation and independently qualified original owner.",
    )
    native = tuple(
        binding("continuation-predecessor-attempt", p.relative_to(child).as_posix())
        for p in (child / "model-operations").glob("*/*.json")
    )
    sources = {p.relative_to(child).as_posix() for p in (child / "sources/results").glob("*.json")}
    sources.update(
        name
        for name in (
            "sources/action-state.json",
            "sources/http-budget/state.json",
            "sources/acquisitions/state.json",
        )
        if (child / name).exists()
    )
    authority = AuthorizedContinuationAuthority(
        predecessor="implementation_retest",
        policy=policy,
        authorization=approval,
        review=save("review.json", review.model_dump(mode="json")),
        original_claim=binding("continuation-original-admission", "claim.json"),
        original_request=binding("continuation-original-admission", "request.json"),
        predecessor_claim=binding("continuation-predecessor-admission", "claim.json"),
        predecessor_request=binding("continuation-predecessor-admission", "request.json"),
        predecessor_execution_authority=binding(
            "continuation-predecessor-attempt", "correction/implementation-retest-authority.json"
        ),
        terminal_manifest=binding("continuation-predecessor-attempt", "run-manifest.json"),
        terminal_runtime=binding("continuation-predecessor-attempt", "runtime-state.json"),
        terminal_report=binding("continuation-predecessor-attempt", "guide-report.json"),
        terminal_successor=binding("continuation-predecessor-attempt", "correction/successor.json"),
        owner_input_bundle=bundle_ref,
        native_artifacts=native,
        source_artifacts=tuple(
            binding("continuation-predecessor-attempt", name) for name in sorted(sources)
        ),
        accounting_sha256=digest(accounting),
        new_request_sha256=digest(new.model_dump(mode="json")),
        max_calls=config["codex_run_max_calls"],
        max_tokens=config["codex_run_max_tokens"],
        duration_seconds=config["deadline_seconds"],
    )
    token = qualify_authorized_continuation(
        authority, request=new, campaign_path=campaign, roots=roots
    )
    assert token.metadata["schema_reconciliations"][operation["id"]] == proof
    assert (
        token.metadata["used_tokens"] == operation["reserved_tokens"]
        and token.metadata["used_calls"] == 1
    )
    save("authority.json", authority.model_dump(mode="json"))
    new_path = root / "request.json"
    new_path.write_bytes(canonical_bytes(new.model_dump(mode="json")))
    for defect in ("missing-record", "released-charge", "unknown-status"):
        altered = deepcopy(ledger_raw)
        key = request.execution.child_run_id + "/" + operation["id"]
        if defect == "missing-record":
            altered["schema_reconciliations"].pop(key)
        elif defect == "released-charge":
            altered["operations"][key]["reserved_tokens"] = 0
        else:
            altered["operations"][key]["status"] = "outcome_unknown"
        with pytest.raises(ResearchRuntimeError):
            verify_schema_reconciliation(
                altered, request.execution.child_run_id, operation["id"], child
            )

    def unchanged():
        assert all(p.read_bytes() == data for p, data in historical.items())
        ledger_after = json.loads(campaign.read_bytes())
        assert all(
            ledger_after["operations"][key] == value for key, value in operations_before.items()
        )
        assert (
            ledger_after["operations"][request.execution.child_run_id + "/" + operation["id"]][
                "status"
            ]
            == "schema_rejected"
        )

    return (
        new,
        new_path,
        child,
        dict(
            authorized_continuation=root / "authority.json",
            owner_input_bundle=bundle_path,
            lineage_roots=lineage,
        ),
        unchanged,
    )
